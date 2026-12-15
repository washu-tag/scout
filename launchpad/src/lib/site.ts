export function productName(): string {
  return process.env.PRODUCT_NAME?.trim() || 'XNAT';
}
