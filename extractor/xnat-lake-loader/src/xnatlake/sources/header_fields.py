"""The series_headers columns every header source fills, read from a header in DICOM's JSON model (PS3.18
F.2), so any source that can produce that JSON shares this one mapping.
"""

import pyarrow as pa
from pydicom.datadict import tag_for_keyword

# (keyword, column, kind): s string, f float, i int, ls list of strings, lf list of floats
FIELDS = [
    ("Modality", "modality", "s"),
    ("SOPClassUID", "sop_class_uid", "s"),
    ("SeriesInstanceUID", "series_instance_uid", "s"),
    ("StudyInstanceUID", "study_instance_uid", "s"),
    ("SeriesNumber", "series_number", "i"),
    ("SeriesDescription", "series_description", "s"),
    ("ProtocolName", "protocol_name", "s"),
    ("BodyPartExamined", "body_part_examined", "s"),
    ("ImageType", "image_type", "ls"),
    ("Manufacturer", "manufacturer", "s"),
    ("ManufacturerModelName", "manufacturer_model", "s"),
    ("SoftwareVersions", "software_versions", "ls"),
    ("StationName", "station_name", "s"),
    ("InstitutionName", "institution_name", "s"),
    ("SeriesDate", "series_date", "s"),
    ("SeriesTime", "series_time", "s"),
    ("Rows", "rows", "i"),
    ("Columns", "columns", "i"),
    ("NumberOfFrames", "number_of_frames", "i"),
    ("PixelSpacing", "pixel_spacing", "lf"),
    ("SliceThickness", "slice_thickness", "f"),
    ("SpacingBetweenSlices", "spacing_between_slices", "f"),
    ("ImageOrientationPatient", "image_orientation_patient", "lf"),
    ("PhotometricInterpretation", "photometric_interpretation", "s"),
    ("BitsStored", "bits_stored", "i"),
    ("KVP", "kvp", "f"),
    ("ConvolutionKernel", "convolution_kernel", "ls"),
    ("CTDIvol", "ctdi_vol", "f"),
    ("ContrastBolusAgent", "contrast_bolus_agent", "s"),
    ("MagneticFieldStrength", "magnetic_field_strength", "f"),
    ("RepetitionTime", "repetition_time", "f"),
    ("EchoTime", "echo_time", "f"),
    ("InversionTime", "inversion_time", "f"),
    ("FlipAngle", "flip_angle", "f"),
    ("ScanningSequence", "scanning_sequence", "ls"),
    ("SequenceName", "sequence_name", "s"),
    ("PatientAge", "patient_age", "s"),
    ("PatientSex", "patient_sex", "s"),
]
TAGS = {kw: f"{tag_for_keyword(kw):08X}" for kw, _, _ in FIELDS}
_ARROW = {
    "s": pa.string(),
    "f": pa.float64(),
    "i": pa.int64(),
    "ls": pa.list_(pa.string()),
    "lf": pa.list_(pa.float64()),
}

# Columns of series_headers, in order. Keys and scope first, then provenance, then typed fields, then the header.
HEADER_SCHEMA = pa.schema(
    [
        ("series_key", pa.string()),
        ("study_key", pa.string()),
        ("header_source", pa.string()),
        ("access_scope", pa.string()),
        ("access_type", pa.string()),
        ("files_revision", pa.string()),
        ("source_modified", pa.string()),
        ("parse_status", pa.string()),
        ("source_file", pa.string()),
        ("transfer_syntax_uid", pa.string()),
    ]
    + [(c, _ARROW[k]) for _, c, k in FIELDS]
    + [
        ("header_elements", pa.int64()),
        ("invalid_elements", pa.int64()),
        ("header_json", pa.string()),
    ]
)


def _conv(values, kind):
    if not values:
        return None
    try:
        if kind in ("s", "f", "i"):
            v = values[0]
            if isinstance(v, dict):  # person name
                v = v.get("Alphabetic")
            return (
                None
                if v in (None, "")
                else (
                    str(v)
                    if kind == "s"
                    else float(v) if kind == "f" else int(float(v))
                )
            )
        return [str(v) for v in values] if kind == "ls" else [float(v) for v in values]
    except (TypeError, ValueError):
        return None


def typed_fields(header: dict) -> dict:
    """Typed columns from a DICOM JSON header. Missing or malformed values become NULL."""
    out = {}
    for kw, col, kind in FIELDS:
        elem = header.get(TAGS[kw]) or {}
        out[col] = _conv(elem.get("Value"), kind)
    return out


def to_table(rows: list[dict]) -> pa.Table:
    return pa.Table.from_pylist(
        [{c: r.get(c) for c in HEADER_SCHEMA.names} for r in rows], schema=HEADER_SCHEMA
    )
