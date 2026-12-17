"""Local FastAPI backend for the Privacy Filter redaction workbench."""

from __future__ import annotations

import csv
import io
import os
import threading
import uuid
import zipfile
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from opf._api import OPF

from processor import process_files

app = FastAPI(title="Privacy Filter Workbench")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:9000",
        "http://127.0.0.1:9000",
    ],
    allow_methods=["*"],
    allow_headers=["*"],
)

MAX_FILES = 25
MAX_FILE_SIZE = 50 * 1024 * 1024
MAX_TOTAL_SIZE = 150 * 1024 * 1024
MAX_JOBS = 10
WORKERS = max(1, int(os.environ.get("OPF_WORKERS", "4")))

_jobs: "OrderedDict[str, dict]" = OrderedDict()
_jobs_lock = threading.Lock()


@lru_cache(maxsize=1)
def get_redactor() -> OPF:
    return OPF(device="cpu", output_mode="typed", decode_mode="viterbi")


class TextRequest(BaseModel):
    text: str


@app.get("/api/health")
def health():
    return {"status": "ok", "model_loaded": get_redactor()._runtime is not None}


@app.post("/api/redact")
def redact_text(req: TextRequest):
    try:
        result = get_redactor().redact(req.text)
    except Exception as exc:  # pragma: no cover - surfaced to the UI
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return result.to_dict()


@app.post("/api/process")
async def process_upload(files: list[UploadFile] = File(...)):
    if not files:
        raise HTTPException(status_code=400, detail="No files provided")
    if len(files) > MAX_FILES:
        raise HTTPException(status_code=400, detail=f"Maximum {MAX_FILES} files per request")

    payload: list[tuple[str, bytes]] = []
    total = 0
    for upload in files:
        name = Path(upload.filename or "file").name
        data = await upload.read()
        if not data:
            raise HTTPException(status_code=400, detail=f"Empty file: {name}")
        if len(data) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail=f"{name} is larger than 50 MB")
        total += len(data)
        if total > MAX_TOTAL_SIZE:
            raise HTTPException(status_code=413, detail="Total upload exceeds 150 MB")
        payload.append((name, data))

    try:
        manifest, outputs = process_files(payload, get_redactor(), max_workers=WORKERS)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    job_id = uuid.uuid4().hex
    with _jobs_lock:
        _jobs[job_id] = {"outputs": outputs, "manifest": manifest}
        while len(_jobs) > MAX_JOBS:
            _jobs.popitem(last=False)

    return {
        "job_id": job_id,
        "manifest": manifest,
        "outputs": [
            {
                "index": idx,
                "name": out["name"],
                "mime": out["mime"],
                "size": out["size"],
                "source": out["source"],
            }
            for idx, out in enumerate(outputs)
        ],
        "zip_url": f"/api/jobs/{job_id}/zip",
        "manifest_url": f"/api/jobs/{job_id}/manifest",
        "manifest_csv_url": f"/api/jobs/{job_id}/manifest.csv",
    }


def _get_job(job_id: str) -> dict:
    with _jobs_lock:
        job = _jobs.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found or expired")
    return job


@app.get("/api/jobs/{job_id}/manifest")
def job_manifest(job_id: str):
    job = _get_job(job_id)
    return JSONResponse(job["manifest"])


@app.get("/api/jobs/{job_id}/manifest.csv")
def job_manifest_csv(job_id: str):
    job = _get_job(job_id)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "input",
            "type",
            "status",
            "spans_total",
            "categories",
            "ocr_used",
            "metadata_removed",
            "warnings",
            "error",
            "size_before",
            "size_after",
            "sha256_before",
            "sha256_after",
        ]
    )
    for item in job["manifest"]["items"]:
        writer.writerow(
            [
                item.get("input", ""),
                item.get("type", ""),
                item.get("status", ""),
                sum((item.get("span_counts") or {}).values()),
                "; ".join(f"{k}:{v}" for k, v in (item.get("span_counts") or {}).items()),
                "yes" if item.get("ocr_used") else "no",
                " | ".join(item.get("metadata_removed") or []),
                " | ".join(item.get("warnings") or []),
                item.get("error") or "",
                item.get("size_before", ""),
                item.get("size_after") if item.get("size_after") is not None else "",
                item.get("sha256_before", ""),
                item.get("sha256_after") or "",
            ]
        )
    headers = {"Content-Disposition": 'attachment; filename="manifest.csv"'}
    return Response(content=buf.getvalue().encode("utf-8"), media_type="text/csv", headers=headers)


@app.get("/api/jobs/{job_id}/zip")
def job_zip(job_id: str):
    job = _get_job(job_id)
    if not job["outputs"]:
        raise HTTPException(status_code=404, detail="No redacted outputs for this job")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for out in job["outputs"]:
            zf.writestr(out["name"], out["bytes"])
    buf.seek(0)
    headers = {"Content-Disposition": 'attachment; filename="redacted-output.zip"'}
    return StreamingResponse(buf, media_type="application/zip", headers=headers)


@app.get("/api/jobs/{job_id}/files/{index}")
def job_file(job_id: str, index: int):
    job = _get_job(job_id)
    outputs = job["outputs"]
    if index < 0 or index >= len(outputs):
        raise HTTPException(status_code=404, detail="Output file not found")
    out = outputs[index]
    filename = quote(out["name"])
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"}
    return Response(content=out["bytes"], media_type=out["mime"], headers=headers)


# Serve the built Quasar frontend when present, so one process runs everything.
_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist" / "spa"
if _DIST.is_dir():
    app.mount("/", StaticFiles(directory=str(_DIST), html=True), name="frontend")
