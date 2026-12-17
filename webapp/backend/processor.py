"""Batch document redaction pipeline for Privacy Filter.

Handles PDF, DOCX, XLSX, PPTX, images, plain text, and ZIP archives.
The design mirrors the production requirements: extract text, detect spans,
rewrite files in place, OCR scanned content, strip metadata and hidden
content, flag media/unreadable files, and process files in parallel.
"""

from __future__ import annotations

import hashlib
import io
import mimetypes
import posixpath
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Callable

import numpy as np
import pymupdf as fitz
from lxml import etree
from openpyxl import load_workbook
from PIL import Image, ImageDraw

OCR_DPI = 200
MIN_TEXT_CHARS = 10
MAX_DEPTH = 4
MAX_ARCHIVE_ENTRY = 100 * 1024 * 1024
MAX_SPANS_PER_ITEM = 500

MEDIA_EXTS = {
    ".mp3", ".wav", ".m4a", ".flac", ".ogg", ".opus", ".aac", ".wma",
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mpg", ".mpeg",
    ".wmv", ".flv",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"}
TEXT_EXTS = {".txt", ".md", ".csv", ".json", ".log", ".xml", ".html", ".htm", ".yaml", ".yml"}

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
W = f"{{{W_NS}}}"
A = f"{{{A_NS}}}"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"

_thread_local = threading.local()
_infer_lock = threading.Lock()


def _get_ocr_engine():
    engine = getattr(_thread_local, "ocr", None)
    if engine is None:
        from rapidocr_onnxruntime import RapidOCR

        engine = RapidOCR()
        _thread_local.ocr = engine
    return engine


_REGEX_PATTERNS = [
    (
        "private_email",
        re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"),
    ),
    (
        "private_phone",
        re.compile(
            r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(\d{3}\)|\d{3})[\s.-]\d{3}[\s.-]\d{4}(?!\w)"
        ),
    ),
    (
        "private_url",
        re.compile(r"(?:https?://|www\.)[^\s<>\"')]+", re.IGNORECASE),
    ),
]


def _regex_spans(text: str, existing: list):
    """High-confidence regex spans for obvious emails, phones, and URLs."""
    found = []
    for label, pattern in _REGEX_PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.start(), match.end()
            chunk = match.group(0).rstrip(".,;:")
            if len(chunk) < 6:
                continue
            end = start + len(chunk)
            if any(s.start < end and start < s.end for s in existing):
                continue
            if any(s["start"] < end and start < s["end"] for s in found):
                continue
            found.append({"label": label, "start": start, "end": end})
    return found


def _redact(redactor, text: str):
    with _infer_lock:
        result = redactor.redact(text)

    model_spans = list(result.detected_spans)
    extra = _regex_spans(text, model_spans)
    if not extra:
        return result

    spans = [
        SimpleNamespace(
            label=s.label,
            start=s.start,
            end=s.end,
            text=s.text,
            placeholder=s.placeholder,
        )
        for s in model_spans
    ]
    for item in extra:
        label = item["label"]
        spans.append(
            SimpleNamespace(
                label=label,
                start=item["start"],
                end=item["end"],
                text=text[item["start"] : item["end"]],
                placeholder=f"<{label.upper()}>",
            )
        )
    spans.sort(key=lambda s: s.start)

    pieces = []
    cursor = 0
    for span in spans:
        if span.start < cursor:
            continue
        pieces.append(text[cursor : span.start])
        pieces.append(span.placeholder)
        cursor = span.end
    pieces.append(text[cursor:])
    return SimpleNamespace(
        detected_spans=spans,
        redacted_text="".join(pieces),
        summary=getattr(result, "summary", None),
        warning=getattr(result, "warning", None),
    )


def _ext(name: str) -> str:
    return posixpath.splitext(name.lower())[1]


def _new_item(source: str, data: bytes, kind: str) -> dict:
    return {
        "input": source,
        "type": kind,
        "status": "clean",
        "spans": [],
        "span_counts": {},
        "metadata_removed": [],
        "warnings": [],
        "error": None,
        "size_before": len(data),
        "sha256_before": hashlib.sha256(data).hexdigest(),
        "sha256_after": None,
        "ocr_used": False,
    }


def _record_spans(
    item: dict,
    result,
    location_field: str,
    location_value,
    ocr: bool = False,
    confidence_lookup=None,
):
    for span in result.detected_spans:
        item["span_counts"][span.label] = item["span_counts"].get(span.label, 0) + 1
        if len(item["spans"]) < MAX_SPANS_PER_ITEM:
            entry = {
                "label": span.label,
                "text": span.text,
                "placeholder": span.placeholder,
                "start": int(span.start),
                "end": int(span.end),
                location_field: location_value,
                "ocr": bool(ocr),
            }
            if confidence_lookup is not None:
                conf = confidence_lookup(span)
                if conf is not None:
                    entry["ocr_confidence"] = round(float(conf), 4)
            item["spans"].append(entry)
    if len(item["spans"]) >= MAX_SPANS_PER_ITEM:
        if "Span list truncated in manifest" not in item["warnings"]:
            item["warnings"].append("Span list truncated in manifest")


def _finalize_status(item: dict):
    if item["spans"]:
        item["status"] = "redacted"
    elif item["status"] == "clean":
        item["status"] = "clean"


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def _pdf_text_map(page: fitz.Page):
    raw = page.get_text("rawdict")
    pieces: list[str] = []
    entries: list[object] = []
    line_id = 0
    first_line = True
    for block in raw.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            if not first_line:
                pieces.append("\n")
                entries.append(None)
            first_line = False
            line_id += 1
            for span in line.get("spans", []):
                for ch in span.get("chars", []):
                    c = ch.get("c", "")
                    if not c:
                        continue
                    pieces.append(c)
                    entries.append((fitz.Rect(ch["bbox"]), line_id))
    return "".join(pieces), entries


def _split_word_boxes(img, points, text: str):
    """Split an OCR line box into per-word boxes using vertical ink projection."""
    words = text.split()
    if not words:
        return []
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(ys), max(ys)
    width = max(1.0, x1 - x0)
    height = max(1.0, y1 - y0)

    if img is not None and len(words) > 1:
        ih, iw = img.shape[:2]
        ix0, ix1 = max(0, int(x0)), min(iw, int(np.ceil(x1)))
        iy0, iy1 = max(0, int(y0)), min(ih, int(np.ceil(y1)))
        if ix1 > ix0 and iy1 > iy0:
            crop = img[iy0:iy1, ix0:ix1]
            gray = crop.mean(axis=2) if crop.ndim == 3 else crop.astype(float)
            if gray.size:
                if gray.mean() > 127:
                    ink = gray < 200
                else:
                    ink = gray > 80
                col = ink.sum(axis=0) > 0
                min_gap = max(2, int(round((iy1 - iy0) * 0.14)))
                runs = []
                start = None
                last_ink = -10
                for i, has_ink in enumerate(col):
                    if has_ink:
                        if start is None:
                            start = i
                        last_ink = i
                    elif start is not None and i - last_ink >= min_gap:
                        runs.append((start, last_ink + 1))
                        start = None
                        last_ink = -10
                if start is not None:
                    runs.append((start, last_ink + 1))
                if len(runs) == len(words):
                    return [
                        (ix0 + a, iy0, ix0 + b, iy1) for a, b in runs
                    ]

    # Fallback: distribute the line width proportionally across words.
    boxes = []
    total = max(1, len(text))
    for m in re.finditer(r"\S+", text):
        wx0 = x0 + width * (m.start() / total)
        wx1 = x0 + width * (m.end() / total)
        boxes.append((wx0, y0, wx1, y1))
    return boxes[: len(words)]


def _ocr_result_to_map(result, img, scale: float = 1.0):
    """Convert RapidOCR result to text + character map + confidence lookup.

    Each character maps to its word bounding box, so only PII words are
    redacted rather than the whole OCR line.
    """
    pieces: list[str] = []
    entries: list[object] = []
    word_conf: dict[int, float] = {}
    word_id = 0
    first_line = True

    if not result:
        return "", entries, word_conf

    for entry in result:
        points, raw_text, score = entry[0], str(entry[1] or ""), float(entry[2] or 0.0)
        text = " ".join(raw_text.split())
        if not text:
            continue
        words = text.split(" ")
        boxes = _split_word_boxes(img, points, raw_text)
        if len(boxes) != len(words):
            # Proportional fallback if projection box count did not match.
            xs = [float(p[0]) for p in points]
            ys = [float(p[1]) for p in points]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            total = max(1, len(text))
            boxes = []
            offset = 0
            for word in words:
                start = text.find(word, offset)
                end = start + len(word)
                offset = end
                boxes.append(
                    (
                        x0 + (x1 - x0) * start / total,
                        y0,
                        x0 + (x1 - x0) * end / total,
                        y1,
                    )
                )

        if not first_line:
            pieces.append("\n")
            entries.append(None)
        first_line = False

        for wi, word in enumerate(words):
            if wi > 0:
                pieces.append(" ")
                entries.append(None)
            box = boxes[wi] if wi < len(boxes) else boxes[-1]
            scaled = tuple(float(v) * scale for v in box)
            for ch in word:
                pieces.append(ch)
                entries.append((scaled, word_id))
            word_conf[word_id] = score
            word_id += 1

    return "".join(pieces), entries, word_conf


def _make_confidence_lookup(entries, word_conf):
    def lookup(span):
        ids = set()
        for i in range(max(0, span.start), min(len(entries), span.end)):
            entry = entries[i]
            if entry is not None and entry[1] in word_conf:
                ids.add(entry[1])
        if not ids:
            return None
        return min(word_conf[i] for i in ids)

    return lookup


def _pdf_ocr_page(page: fitz.Page):
    zoom = OCR_DPI / 72.0
    pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
    if pix.n == 1:
        img = np.repeat(img[:, :, :1], 3, axis=2)
    elif pix.n > 3:
        img = img[:, :, :3]
    img = np.ascontiguousarray(img)

    result, _ = _get_ocr_engine()(img)
    text, entries, word_conf = _ocr_result_to_map(result, img, 72.0 / OCR_DPI)
    return text, entries, word_conf


def _rects_for_span(entries, start: int, end: int):
    rects: list[fitz.Rect] = []
    current_line = None
    current_rect = None
    for i in range(max(0, start), min(len(entries), end)):
        entry = entries[i]
        if entry is None:
            continue
        bbox, line = entry
        if line != current_line or current_rect is None:
            if current_rect is not None:
                rects.append(current_rect)
            current_line = line
            current_rect = fitz.Rect(bbox)
        else:
            current_rect |= bbox
    if current_rect is not None:
        rects.append(current_rect)
    return rects


def _process_pdf(data: bytes, redactor, item: dict, depth: int, source: str):
    doc = fitz.open(stream=data, filetype="pdf")
    nested: list[dict] = []

    # Strip PDF metadata and XMP.
    meta = doc.metadata or {}
    if any((meta.get(k) or "").strip() for k in ("author", "title", "subject", "keywords", "creator", "producer")):
        item["metadata_removed"].append("PDF info metadata")
    doc.set_metadata({})
    try:
        if (doc.get_xml_metadata() or "").strip():
            item["metadata_removed"].append("XMP metadata")
        doc.del_xml_metadata()
    except Exception:
        pass

    # Remove annotations / comments.
    annot_count = 0
    for page in doc:
        try:
            annots = list(page.annots() or [])
        except Exception:
            annots = []
        for annot in annots:
            try:
                page.delete_annot(annot)
                annot_count += 1
            except Exception:
                pass
    if annot_count:
        item["metadata_removed"].append(f"PDF annotations/comments ({annot_count})")

    # Embedded attachments: recurse and rewrite.
    try:
        attachment_names = list(doc.embfile_names())
    except Exception:
        attachment_names = []
    for att_name in attachment_names:
        try:
            att_data = doc.embfile_get(att_name)
        except Exception as exc:
            item["warnings"].append(f"Could not read attachment {att_name}: {exc}")
            continue
        att_out, att_items = _process_bytes(
            att_data, redactor, depth + 1, f"{source} :: attachment {att_name}", att_name
        )
        nested.extend(att_items)
        if att_out is not None:
            try:
                doc.embfile_del(att_name)
                doc.embfile_add(att_name, att_out, filename=att_name, ufilename=att_name)
            except Exception as exc:
                item["warnings"].append(f"Could not rewrite attachment {att_name}: {exc}")
        else:
            item["warnings"].append(f"Embedded attachment kept as-is (flagged): {att_name}")
    if attachment_names:
        item["metadata_removed"].append(f"Embedded attachment(s) inspected ({len(attachment_names)})")

    pages_ocr = 0
    pages_with_text = 0
    ocr_page_indexes: set[int] = set()
    for page_index, page in enumerate(doc):
        text, entries = _pdf_text_map(page)
        used_ocr = False
        confidence_lookup = None
        if len("".join(text.split())) < MIN_TEXT_CHARS:
            ocr_text, ocr_entries, ocr_conf = _pdf_ocr_page(page)
            if len("".join(ocr_text.split())) > len("".join(text.split())):
                text, entries = ocr_text, ocr_entries
                confidence_lookup = _make_confidence_lookup(entries, ocr_conf)
                used_ocr = True
        if not text.strip():
            continue
        pages_with_text += 1
        if used_ocr:
            pages_ocr += 1
            ocr_page_indexes.add(page_index)
            item["ocr_used"] = True

        result = _redact(redactor, text)
        _record_spans(
            item,
            result,
            "page",
            page_index + 1,
            ocr=used_ocr,
            confidence_lookup=confidence_lookup,
        )

        rects: list[fitz.Rect] = []
        for span in result.detected_spans:
            if span.start < 0 or span.end > len(text) or span.end <= span.start:
                continue
            rects.extend(_rects_for_span(entries, span.start, span.end))
        for rect in rects:
            page.add_redact_annot(rect, fill=(0, 0, 0))
        if rects:
            page.apply_redactions()

    # Embedded images on text pages (scanned pages were already pixel-redacted).
    embedded_images_processed = 0
    embedded_images_changed = 0
    embedded_image_text_found = False
    processed_xrefs: set[int] = set()
    for page_index, page in enumerate(doc):
        if page_index in ocr_page_indexes:
            continue
        try:
            images = list(page.get_images(full=True))
        except Exception:
            images = []
        for img_info in images:
            xref = img_info[0]
            if xref in processed_xrefs:
                continue
            processed_xrefs.add(xref)
            try:
                extracted = doc.extract_image(xref)
                img_bytes = extracted.get("image")
                img_ext = "." + str(extracted.get("ext", "")).lower()
            except Exception:
                continue
            if not img_bytes or img_ext not in IMAGE_EXTS:
                continue
            embedded_images_processed += 1
            new_bytes, info = _redact_embedded_image_bytes(
                img_bytes, redactor, item, f"page {page_index + 1} image"
            )
            if info["text_found"]:
                embedded_image_text_found = True
            if info["changed"]:
                try:
                    page.replace_image(xref, stream=new_bytes)
                    embedded_images_changed += 1
                except Exception as exc:
                    item["warnings"].append(
                        f"Could not rewrite embedded image on page {page_index + 1}: {exc}"
                    )

    if embedded_images_processed:
        item["metadata_removed"].append(
            f"Embedded images processed ({embedded_images_changed} redacted of {embedded_images_processed})"
        )
    if pages_ocr:
        item["metadata_removed"].append(f"OCR applied to {pages_ocr} scanned page(s)")
    if pages_with_text == 0 and not embedded_image_text_found:
        item["warnings"].append("No readable text found, even after OCR")

    out = doc.tobytes(garbage=3, deflate=True)
    doc.close()
    _finalize_status(item)
    return out, nested


# ---------------------------------------------------------------------------
# OOXML helpers (DOCX / PPTX)
# ---------------------------------------------------------------------------


def _local_name(tag) -> str:
    return tag.split("}", 1)[-1] if isinstance(tag, str) else ""


def _nearest_paragraph(node, para_tag):
    parent = node.getparent()
    while parent is not None:
        if parent.tag == para_tag:
            return parent
        parent = parent.getparent()
    return None


def _redact_text_nodes(nodes, spans):
    """Apply redaction spans to a list of XML text nodes, preserving runs."""
    node_texts = [n.text or "" for n in nodes]
    bounds = []
    pos = 0
    for text in node_texts:
        bounds.append((pos, pos + len(text), text))
        pos += len(text)

    spans = sorted(spans, key=lambda s: s.start)
    changed = False
    for node, (ns, ne, text) in zip(nodes, bounds):
        if ne <= ns:
            continue
        pieces: list[str] = []
        cursor = ns
        touched = False
        for span in spans:
            if span.end <= cursor or span.start >= ne:
                continue
            s = max(span.start, cursor, ns)
            e = min(span.end, ne)
            if e <= s:
                continue
            if s > cursor:
                pieces.append(text[cursor - ns : s - ns])
            if ns <= span.start < ne and span.start >= cursor:
                pieces.append(span.placeholder)
            cursor = e
            touched = True
        if not touched:
            continue
        if cursor < ne:
            pieces.append(text[cursor - ns : ne - ns])
        new_text = "".join(pieces)
        if new_text != text:
            node.text = new_text
            if new_text[:1].isspace() or new_text[-1:].isspace():
                node.set(XML_SPACE, "preserve")
            changed = True
    return changed


def _redact_ooxml_paragraphs(root, text_tag, para_tag, redactor, item, location):
    processed = 0
    for para in root.iter(para_tag):
        nodes = [n for n in para.iter(text_tag) if _nearest_paragraph(n, para_tag) is para]
        if not nodes:
            continue
        full = "".join(n.text or "" for n in nodes)
        if not full.strip():
            continue
        result = _redact(redactor, full)
        if not result.detected_spans:
            continue
        _record_spans(item, result, "location", location)
        _redact_text_nodes(nodes, result.detected_spans)
        processed += 1
    return processed


_FRIENDLY_META = {
    "creator": "author",
    "lastModifiedBy": "last modified by",
    "title": "title",
    "subject": "subject",
    "description": "description",
    "keywords": "keywords",
    "category": "category",
    "company": "company",
    "manager": "manager",
    "Template": "template",
    "Application": "application",
}


def _strip_props_xml(xml_bytes: bytes, kind: str = "core"):
    """Clear all document property values and report meaningful ones."""
    try:
        root = etree.fromstring(xml_bytes)
    except Exception:
        return xml_bytes, []
    found: list[str] = []
    for elem in root.iter():
        if elem.text and elem.text.strip():
            local = _local_name(elem.tag)
            if local in _FRIENDLY_META:
                label = _FRIENDLY_META[local]
                if label not in found:
                    found.append(label)
            elif kind == "custom" and "custom properties" not in found:
                found.append("custom properties")
            elem.text = ""
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True), found


def _clean_rels(xml_bytes: bytes, removed_parts: set[str]):
    try:
        root = etree.fromstring(xml_bytes)
    except Exception:
        return xml_bytes
    changed = False
    for rel in list(root):
        if _local_name(rel.tag) != "Relationship":
            continue
        target = rel.get("Target") or ""
        target_mode = rel.get("TargetMode") or ""
        if target_mode == "External":
            continue
        norm = posixpath.normpath(target.lstrip("/"))
        # Relationship targets are relative to the source part's folder.
        candidates = {norm, posixpath.basename(norm)}
        if any(
            norm == part
            or posixpath.basename(part) in candidates
            and posixpath.dirname(part).split("/")[-1] in {"word", "ppt", "xl", "comments"}
            for part in removed_parts
        ):
            root.remove(rel)
            changed = True
    if changed:
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return xml_bytes


def _clean_content_types(xml_bytes: bytes, removed_parts: set[str]):
    try:
        root = etree.fromstring(xml_bytes)
    except Exception:
        return xml_bytes
    changed = False
    for elem in list(root):
        if _local_name(elem.tag) == "Override":
            part = (elem.get("PartName") or "").lstrip("/")
            if part in removed_parts:
                root.remove(elem)
                changed = True
    if changed:
        return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
    return xml_bytes


def _zip_rewrite(data: bytes, transform: Callable[[str, bytes], tuple[str, bytes | None]]):
    zin = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            new_name = info.filename
            new_bytes = tin = zin.read(info) if not info.is_dir() else b""
            result = transform(info.filename, tin)
            if result is None:
                continue
            new_name, new_bytes = result
            zout.writestr(new_name, new_bytes)
    return out.getvalue()


def _process_docx(data: bytes, redactor, item: dict):
    zin = zipfile.ZipFile(io.BytesIO(data))
    names = zin.namelist()

    removed_parts = {
        n for n in names
        if n == "word/people.xml" or n.startswith("word/comments")
    }
    comment_count = 0
    if "word/comments.xml" in names:
        try:
            root = etree.fromstring(zin.read("word/comments.xml"))
            comment_count = sum(1 for el in root.iter(f"{W}comment"))
        except Exception:
            comment_count = 1

    tracked_changes = 0
    hidden_runs = 0
    metadata_found: list[str] = []
    images_found = 0
    images_changed = 0

    def transform(name: str, raw: bytes):
        nonlocal tracked_changes, hidden_runs, images_found, images_changed
        if name in removed_parts:
            return None
        if name.startswith("word/media/") and _ext(name) in IMAGE_EXTS:
            images_found += 1
            new_img, info = _redact_embedded_image_bytes(
                raw, redactor, item, f"embedded image {posixpath.basename(name)}"
            )
            if info["changed"]:
                images_changed += 1
                return name, new_img
            return name, raw
        if name in ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml"):
            kind = "custom" if name.endswith("custom.xml") else "core"
            new_bytes, found = _strip_props_xml(raw, kind)
            for f in found:
                if f not in metadata_found:
                    metadata_found.append(f)
            return name, new_bytes
        if name == "[Content_Types].xml":
            return name, _clean_content_types(raw, removed_parts)
        if name.endswith(".rels"):
            return name, _clean_rels(raw, removed_parts)
        if name == "word/document.xml" or re.match(r"^word/(header\d*|footer\d*|footnotes|endnotes)\.xml$", name):
            try:
                root = etree.fromstring(raw)
            except Exception:
                return name, raw
            # Resolve tracked changes: keep inserted content, drop deleted content.
            for el in list(root.iter(f"{W}ins")):
                parent = el.getparent()
                if parent is None:
                    continue
                idx = parent.index(el)
                for child in list(el):
                    parent.insert(idx, child)
                    idx += 1
                parent.remove(el)
                tracked_changes += 1
            for el in list(root.iter(f"{W}del")):
                parent = el.getparent()
                if parent is None:
                    continue
                parent.remove(el)
                tracked_changes += 1
            hidden_runs += sum(1 for _ in root.iter(f"{W}vanish"))
            # Remove comment anchors.
            for tag in (f"{W}commentReference", f"{W}commentRangeStart", f"{W}commentRangeEnd"):
                for el in list(root.iter(tag)):
                    parent = el.getparent()
                    if parent is not None:
                        parent.remove(el)
            location = "body" if name == "word/document.xml" else name.replace("word/", "").rsplit(".", 1)[0]
            _redact_ooxml_paragraphs(root, f"{W}t", f"{W}p", redactor, item, location)
            return name, etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        return name, raw

    out = _zip_rewrite(data, transform)

    if metadata_found:
        item["metadata_removed"].append("DOCX properties: " + ", ".join(metadata_found))
    if comment_count:
        item["metadata_removed"].append(f"Comments removed ({comment_count})")
    if tracked_changes:
        item["metadata_removed"].append(f"Tracked changes resolved ({tracked_changes})")
    if hidden_runs:
        item["metadata_removed"].append(f"Hidden text processed ({hidden_runs} run(s))")
    if images_found:
        item["metadata_removed"].append(
            f"Embedded images processed ({images_changed} redacted of {images_found})"
        )
    _finalize_status(item)
    return out


def _process_pptx(data: bytes, redactor, item: dict):
    zin = zipfile.ZipFile(io.BytesIO(data))
    names = zin.namelist()

    removed_parts = {n for n in names if "comment" in n.lower() and n.startswith("ppt/")}
    comment_count = 0
    for part in removed_parts:
        if "comment" in part and part.endswith(".xml"):
            try:
                root = etree.fromstring(zin.read(part))
                comment_count += sum(1 for el in root.iter() if _local_name(el.tag) == "cm")
            except Exception:
                comment_count += 1
    metadata_found: list[str] = []
    notes_redacted = 0
    images_found = 0
    images_changed = 0

    def transform(name: str, raw: bytes):
        nonlocal notes_redacted, images_found, images_changed
        if name in removed_parts:
            return None
        if name.startswith("ppt/media/") and _ext(name) in IMAGE_EXTS:
            images_found += 1
            new_img, info = _redact_embedded_image_bytes(
                raw, redactor, item, f"embedded image {posixpath.basename(name)}"
            )
            if info["changed"]:
                images_changed += 1
                return name, new_img
            return name, raw
        if name in ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml"):
            kind = "custom" if name.endswith("custom.xml") else "core"
            new_bytes, found = _strip_props_xml(raw, kind)
            for f in found:
                if f not in metadata_found:
                    metadata_found.append(f)
            return name, new_bytes
        if name == "[Content_Types].xml":
            return name, _clean_content_types(raw, removed_parts)
        if name.endswith(".rels"):
            return name, _clean_rels(raw, removed_parts)
        if re.match(
            r"^ppt/(slides/slide|notesSlides/notesSlide|charts/chart|diagrams/data|diagrams/drawing)\d*\.xml$",
            name,
        ):
            try:
                root = etree.fromstring(raw)
            except Exception:
                return name, raw
            location = name.replace("ppt/", "")
            before = len(item["spans"])
            _redact_ooxml_paragraphs(root, f"{A}t", f"{A}p", redactor, item, location)
            if "notesSlide" in name and len(item["spans"]) > before:
                notes_redacted += 1
            return name, etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
        return name, raw

    out = _zip_rewrite(data, transform)
    if metadata_found:
        item["metadata_removed"].append("PPTX properties: " + ", ".join(metadata_found))
    if comment_count:
        item["metadata_removed"].append(f"Comments removed ({comment_count})")
    if notes_redacted:
        item["metadata_removed"].append(f"Speaker notes redacted ({notes_redacted} slide(s))")
    if images_found:
        item["metadata_removed"].append(
            f"Embedded images processed ({images_changed} redacted of {images_found})"
        )
    _finalize_status(item)
    return out


# ---------------------------------------------------------------------------
# XLSX
# ---------------------------------------------------------------------------


def _process_xlsx(data: bytes, redactor, item: dict):
    wb = load_workbook(io.BytesIO(data), data_only=False)
    props = wb.properties
    meta_labels = []
    for attr in (
        "creator", "lastModifiedBy", "title", "subject", "description",
        "keywords", "category", "contentStatus", "identifier", "language", "version",
    ):
        value = getattr(props, attr, None)
        if value:
            meta_labels.append(_FRIENDLY_META.get(attr, attr))
            try:
                setattr(props, attr, None)
            except Exception:
                pass
    if meta_labels:
        item["metadata_removed"].append("Workbook properties: " + ", ".join(meta_labels))

    hidden_sheets = [ws.title for ws in wb.worksheets if ws.sheet_state != "visible"]
    if hidden_sheets:
        item["metadata_removed"].append(f"Hidden sheets processed ({', '.join(hidden_sheets)})")

    comments = 0
    hidden_rows_cols = 0
    for ws in wb.worksheets:
        try:
            hidden_rows_cols += sum(1 for rd in ws.row_dimensions.values() if rd.hidden)
            hidden_rows_cols += sum(1 for cd in ws.column_dimensions.values() if cd.hidden)
        except Exception:
            pass
        for row in ws.iter_rows():
            for cell in row:
                if getattr(cell, "comment", None) is not None:
                    comments += 1
                    cell.comment = None
                value = cell.value
                if isinstance(value, str) and cell.data_type != "f":
                    result = _redact(redactor, value)
                    if result.detected_spans:
                        _record_spans(item, result, "cell", f"{ws.title}!{cell.coordinate}")
                        cell.value = result.redacted_text
    if hidden_rows_cols:
        item["metadata_removed"].append(f"Hidden rows/columns processed ({hidden_rows_cols})")
    if comments:
        item["metadata_removed"].append(f"Cell comments removed ({comments})")

    out_buf = io.BytesIO()
    wb.save(out_buf)

    # openpyxl may re-populate some default properties on save; strip again
    # at the package level so no author/company metadata survives.
    images_found = 0
    images_changed = 0

    def strip_transform(name: str, raw: bytes):
        nonlocal images_found, images_changed
        if name in ("docProps/core.xml", "docProps/app.xml", "docProps/custom.xml"):
            kind = "custom" if name.endswith("custom.xml") else "core"
            new_bytes, _found = _strip_props_xml(raw, kind)
            return name, new_bytes
        if name.startswith("xl/media/") and _ext(name) in IMAGE_EXTS:
            images_found += 1
            new_img, info = _redact_embedded_image_bytes(
                raw, redactor, item, f"embedded image {posixpath.basename(name)}"
            )
            if info["changed"]:
                images_changed += 1
                return name, new_img
            return name, raw
        return name, raw

    out = _zip_rewrite(out_buf.getvalue(), strip_transform)
    if images_found:
        item["metadata_removed"].append(
            f"Embedded images processed ({images_changed} redacted of {images_found})"
        )
    _finalize_status(item)
    return out


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------


def _process_image(data: bytes, redactor, item: dict, ext: str):
    img = Image.open(io.BytesIO(data))
    fmt = img.format or "PNG"
    exif = None
    try:
        exif = img.getexif()
    except Exception:
        exif = None
    if exif:
        item["metadata_removed"].append("EXIF metadata")
    info_keys = [k for k in img.info.keys() if k.lower() not in ("exif",)]
    if any(k.lower() in ("xmp", "icc_profile") or k.lower().startswith("text") or k.lower().startswith("png") for k in img.info):
        item["metadata_removed"].append("Embedded image metadata")

    rgb = img.convert("RGB")
    arr = np.ascontiguousarray(np.array(rgb))
    try:
        ocr_result, _ = _get_ocr_engine()(arr)
    except Exception:
        ocr_result = None

    draw = ImageDraw.Draw(rgb)
    changed = False
    if ocr_result:
        item["ocr_used"] = True
        text, entries, word_conf = _ocr_result_to_map(ocr_result, arr, 1.0)
        if text.strip():
            result = _redact(redactor, text)
            _record_spans(
                item,
                result,
                "location",
                "image",
                ocr=True,
                confidence_lookup=_make_confidence_lookup(entries, word_conf),
            )
            word_boxes = {}
            for e in entries:
                if e is not None:
                    word_boxes[e[1]] = e[0]
            hit_words = set()
            for span in result.detected_spans:
                for i in range(max(0, span.start), min(len(entries), span.end)):
                    e = entries[i]
                    if e is not None:
                        hit_words.add(e[1])
            for wid in hit_words:
                box = word_boxes.get(wid)
                if box:
                    draw.rectangle(tuple(int(round(v)) for v in box), fill=(0, 0, 0))
                    changed = True

    needs_rewrite = changed or bool(item["metadata_removed"])
    if not needs_rewrite and not item["spans"]:
        # Still strip metadata when present; if none, keep original bytes.
        out = data
    else:
        out_buf = io.BytesIO()
        save_kwargs = {}
        if fmt.upper() == "JPEG":
            save_kwargs.update({"quality": 95, "optimize": True})
        try:
            rgb.save(out_buf, format=fmt, **save_kwargs)
            out = out_buf.getvalue()
        except Exception:
            # Fall back to PNG if the original format cannot be written.
            fallback = io.BytesIO()
            rgb.save(fallback, format="PNG")
            out = fallback.getvalue()
    if not ocr_result:
        item["warnings"].append("No text detected in image by OCR")
    _finalize_status(item)
    return out


def _redact_embedded_image_bytes(data: bytes, redactor, parent_item: dict, prefix: str):
    """OCR + redact an image embedded in an Office/PDF container."""
    tmp = _new_item(prefix, data, "image")
    try:
        out = _process_image(data, redactor, tmp, "")
    except Exception as exc:
        parent_item["warnings"].append(f"Embedded image failed ({prefix}): {exc}")
        return data, {"changed": False, "text_found": False}

    text_found = bool(tmp.get("ocr_used"))
    if tmp.get("ocr_used"):
        parent_item["ocr_used"] = True
    for span in tmp["spans"]:
        label = span["label"]
        parent_item["span_counts"][label] = parent_item["span_counts"].get(label, 0) + 1
        if len(parent_item["spans"]) < MAX_SPANS_PER_ITEM:
            entry = dict(span)
            entry["location"] = prefix
            parent_item["spans"].append(entry)
    return out, {"changed": out != data, "text_found": text_found}


# ---------------------------------------------------------------------------
# Plain text
# ---------------------------------------------------------------------------


def _process_text(data: bytes, redactor, item: dict):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="replace")
    result = _redact(redactor, text)
    _record_spans(item, result, "offset", 0)
    item["warnings"].append("Plain text output is UTF-8")
    _finalize_status(item)
    return result.redacted_text.encode("utf-8")


# ---------------------------------------------------------------------------
# Archives
# ---------------------------------------------------------------------------


def _process_zip(data: bytes, redactor, item: dict, depth: int, source: str):
    zin = zipfile.ZipFile(io.BytesIO(data))
    nested: list[dict] = []
    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.is_dir():
                continue
            raw = zin.read(info)
            if info.file_size > MAX_ARCHIVE_ENTRY or len(raw) > MAX_ARCHIVE_ENTRY:
                child = _new_item(f"{source} › {info.filename}", raw, _ext(info.filename).lstrip(".") or "file")
                child["status"] = "unreadable"
                child["error"] = "Archive entry exceeds 100 MB limit"
                nested.append(child)
                zout.writestr(info.filename, raw)
                continue
            child_out, child_items = _process_bytes(
                raw, redactor, depth + 1, f"{source} › {info.filename}", info.filename
            )
            nested.extend(child_items)
            zout.writestr(info.filename, child_out if child_out is not None else raw)

    if any(child["spans"] for child in nested):
        item["status"] = "redacted"
    if any(child["status"] == "skipped_media" for child in nested):
        item["warnings"].append("Archive contains audio/video entries; flagged in manifest")
    if any(child["status"] == "unreadable" for child in nested):
        item["warnings"].append("Archive contains unreadable entries; flagged in manifest")
    _finalize_status(item)
    return out_buf.getvalue(), nested


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def _process_bytes(data: bytes, redactor, depth: int, source: str, name_hint: str):
    ext = _ext(name_hint)
    kind = ext.lstrip(".") or "file"
    item = _new_item(source, data, kind)

    if ext in MEDIA_EXTS:
        item["status"] = "skipped_media"
        item["warnings"].append("Audio/video is out of scope for v1; flagged in manifest")
        return None, [item]
    if depth > MAX_DEPTH:
        item["status"] = "unreadable"
        item["error"] = "Nested archive depth limit reached"
        return None, [item]

    try:
        nested: list[dict] = []
        if ext == ".pdf":
            out, nested = _process_pdf(data, redactor, item, depth, source)
        elif ext == ".docx":
            out = _process_docx(data, redactor, item)
        elif ext == ".xlsx":
            out = _process_xlsx(data, redactor, item)
        elif ext == ".pptx":
            out = _process_pptx(data, redactor, item)
        elif ext in IMAGE_EXTS:
            out = _process_image(data, redactor, item, ext)
        elif ext in TEXT_EXTS:
            out = _process_text(data, redactor, item)
        elif ext == ".zip":
            out, nested = _process_zip(data, redactor, item, depth, source)
        else:
            item["status"] = "unsupported"
            item["warnings"].append(f"Unsupported file type: {ext or 'no extension'}")
            return None, [item]
        item["size_after"] = len(out) if out is not None else None
        item["sha256_after"] = hashlib.sha256(out).hexdigest() if out is not None else None
        return out, [item, *nested]
    except Exception as exc:
        item["status"] = "unreadable"
        item["error"] = f"{type(exc).__name__}: {exc}"
        item["warnings"].append("File could not be processed; flagged in manifest")
        return None, [item]


def process_files(files: list[tuple[str, bytes]], redactor, max_workers: int = 4):
    """Process uploaded files in parallel and return manifest + output files."""
    started = datetime.now(timezone.utc).isoformat()
    workers = max(1, min(max_workers, len(files) or 1))

    results: dict[int, tuple[bytes | None, list[dict]]] = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_process_bytes, data, redactor, 0, name, name): idx
            for idx, (name, data) in enumerate(files)
        }
        for fut in as_completed(futures):
            idx = futures[fut]
            name, _ = files[idx]
            try:
                results[idx] = fut.result()
            except Exception as exc:  # pragma: no cover - defensive
                item = _new_item(name, b"", _ext(name).lstrip(".") or "file")
                item["status"] = "unreadable"
                item["error"] = f"{type(exc).__name__}: {exc}"
                results[idx] = (None, [item])

    manifest_items: list[dict] = []
    outputs: list[dict] = []
    used_names: set[str] = set()

    for idx, (name, data) in enumerate(files):
        out_bytes, items = results.get(idx, (None, []))
        manifest_items.extend(items)
        if out_bytes is not None:
            stem, ext = posixpath.splitext(name)
            out_name = f"{stem}.redacted{ext}"
            counter = 1
            while out_name in used_names:
                out_name = f"{stem}.redacted-{counter}{ext}"
                counter += 1
            used_names.add(out_name)
            mime = mimetypes.guess_type(out_name)[0] or "application/octet-stream"
            if out_name.lower().endswith(".pdf"):
                mime = "application/pdf"
            outputs.append(
                {
                    "name": out_name,
                    "bytes": out_bytes,
                    "mime": mime,
                    "size": len(out_bytes),
                    "source": name,
                }
            )

    flat_items = manifest_items
    by_status: dict[str, int] = {}
    by_category: dict[str, int] = {}
    total_spans = 0
    for item in flat_items:
        by_status[item["status"]] = by_status.get(item["status"], 0) + 1
        for label, count in item.get("span_counts", {}).items():
            by_category[label] = by_category.get(label, 0) + count
            total_spans += count

    manifest = {
        "generated_at": started,
        "summary": {
            "files_total": len(files),
            "items_total": len(flat_items),
            "redacted": by_status.get("redacted", 0),
            "clean": by_status.get("clean", 0),
            "skipped_media": by_status.get("skipped_media", 0),
            "unreadable": by_status.get("unreadable", 0),
            "unsupported": by_status.get("unsupported", 0),
            "spans_total": total_spans,
            "by_category": by_category,
        },
        "items": flat_items,
    }
    return manifest, outputs
