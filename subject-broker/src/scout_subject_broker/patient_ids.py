import unicodedata

MAX_LENGTH = 64  # DICOM's limit for a PatientID


def normalize(patient_id: str) -> str:
    """The form every PatientID is stored and matched in."""
    return patient_id.strip()


def parse(patient_id: str) -> str:
    """The normalized PatientID. Raises ValueError if it's blank or too long, or holds
    a control character or a lone surrogate."""
    pid = normalize(patient_id)
    if not 0 < len(pid) <= MAX_LENGTH or any(
        unicodedata.category(c) in ("Cc", "Cs") for c in pid
    ):
        raise ValueError("invalid PatientID")
    return pid
