# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow==11.3.0", "pydicom==3.0.1"]
# ///
"""Writes the synthetic DICOM files viewer.test.ts loads into e2e/public/.

uv run data-explorer/frontend/e2e/make-fixtures.py
"""

import io
import math
import struct
from pathlib import Path

from PIL import Image
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import (
    CTImageStorage,
    ExplicitVRLittleEndian,
    JPEGBaseline8Bit,
    MultiFrameGrayscaleByteSecondaryCaptureImageStorage,
    SecondaryCaptureImageStorage,
    generate_uid,
)

SIZE = 64
OUT = Path(__file__).parent / "public"


def uid(*parts: str) -> str:
    return generate_uid(entropy_srcs=["scout data-explorer viewer test", *parts])


def pattern(shift: int) -> list[float]:
    """0 to 1 per pixel: a diagonal ramp with a bright disc, moved by shift."""
    centre = SIZE / 2 + shift
    return [
        (
            1.0
            if math.hypot(x - centre, y - SIZE / 2) < SIZE / 6
            else 0.6 * (x + y) / (2 * (SIZE - 1))
        )
        for y in range(SIZE)
        for x in range(SIZE)
    ]


def dataset(
    name: str, sop_class: str, syntax: str, modality: str, bits: int
) -> Dataset:
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = uid(name, "instance")
    meta.TransferSyntaxUID = syntax
    ds = Dataset()
    ds.file_meta = meta
    ds.SOPClassUID = sop_class
    ds.SOPInstanceUID = meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID = uid("study")
    ds.SeriesInstanceUID = uid(name, "series")
    ds.Modality = modality
    ds.InstanceNumber = 1
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = "MONOCHROME2"
    ds.Rows = SIZE
    ds.Columns = SIZE
    ds.BitsAllocated = bits
    ds.BitsStored = bits
    ds.HighBit = bits - 1
    ds.PixelRepresentation = 0
    return ds


def single() -> Dataset:
    ds = dataset("single", CTImageStorage, ExplicitVRLittleEndian, "CT", 16)
    ds.PixelRepresentation = 1
    ds.RescaleIntercept = 0
    ds.RescaleSlope = 1
    ds.WindowCenter = 0
    ds.WindowWidth = 2000
    values = [round(-1000 + 2000 * p) for p in pattern(0)]
    ds.PixelData = struct.pack(f"<{len(values)}h", *values)
    return ds


def multiframe() -> Dataset:
    ds = dataset(
        "multiframe",
        MultiFrameGrayscaleByteSecondaryCaptureImageStorage,
        ExplicitVRLittleEndian,
        "OT",
        8,
    )
    shifts = (-12, 0, 12)
    ds.NumberOfFrames = len(shifts)
    ds.PixelData = b"".join(
        bytes(round(255 * p) for p in pattern(shift)) for shift in shifts
    )
    return ds


def jpeg_baseline() -> Dataset:
    ds = dataset(
        "jpeg-baseline", SecondaryCaptureImageStorage, JPEGBaseline8Bit, "OT", 8
    )
    ds.LossyImageCompression = "01"
    image = Image.frombytes(
        "L", (SIZE, SIZE), bytes(round(255 * p) for p in pattern(0))
    )
    encoded = io.BytesIO()
    image.save(encoded, "JPEG", quality=90)
    ds.PixelData = encapsulate([encoded.getvalue()])
    ds["PixelData"].VR = "OB"
    ds["PixelData"].is_undefined_length = True
    return ds


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for name, make in [
        ("single", single),
        ("multiframe", multiframe),
        ("jpeg-baseline", jpeg_baseline),
    ]:
        make().save_as(OUT / f"{name}.dcm", enforce_file_format=True)
