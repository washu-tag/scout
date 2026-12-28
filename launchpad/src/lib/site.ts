export function productName(): string {
  return process.env.PRODUCT_NAME?.trim() || 'XNAT';
}

// The name users know the site by: its own, else the product's.
export function siteName(): string {
  return process.env.SCOUT_ENV?.trim() || productName();
}

export function showDeveloperCredit(): boolean {
  return process.env.SHOW_DEVELOPER_CREDIT !== 'false';
}
