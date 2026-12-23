// vtk.js's XML mesh reader and writer import xmlbuilder2, which needs Node's EventEmitter. The
// image viewer never reads or writes VTK XML, so it gets this stand-in instead.
export function create(): never {
  throw new Error('VTK XML is not available here.');
}
