export function productName(): string {
  return process.env.PRODUCT_NAME?.trim() || 'XNAT';
}

export function showDeveloperCredit(): boolean {
  return process.env.SHOW_DEVELOPER_CREDIT !== 'false';
}
