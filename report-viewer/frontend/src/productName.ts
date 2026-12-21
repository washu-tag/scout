let _productName = 'XNAT';

export function setProductName(name: string): void {
  _productName = name;
}

export function productName(): string {
  return _productName;
}
