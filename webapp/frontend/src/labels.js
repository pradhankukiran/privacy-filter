export const LABEL_COLORS = {
  account_number: 'deep-purple',
  private_address: 'indigo',
  private_date: 'teal',
  private_email: 'blue',
  private_person: 'green',
  private_phone: 'cyan',
  private_url: 'purple',
  secret: 'red'
}

export const LABEL_HEX = {
  account_number: '#673ab7',
  private_address: '#3f51b5',
  private_date: '#009688',
  private_email: '#1976d2',
  private_person: '#43a047',
  private_phone: '#00acc1',
  private_url: '#9c27b0',
  secret: '#e53935'
}

export const LABEL_TITLES = {
  account_number: 'Account number',
  private_address: 'Address',
  private_date: 'Date',
  private_email: 'Email',
  private_person: 'Person',
  private_phone: 'Phone',
  private_url: 'URL',
  secret: 'Secret'
}

export function labelColor(label) {
  return LABEL_COLORS[label] || 'grey'
}

export function labelHex(label) {
  return LABEL_HEX[label] || '#757575'
}

export function labelTitle(label) {
  return LABEL_TITLES[label] || label
}
