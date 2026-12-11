"""The synthetic XNAT the tests run against, made through XNAT's REST API with generated DICOM.

Projects   PUB (public), PROT (protected), PRIVA, PRIVB, PRIVC (empty) and PRIVD, all private.
Subjects   S01..S10, each with an MR session (three scans) and a CT session (two scans) imported as
           DICOM. Scan 1 holds two files, the others one.
Cases      S05_NOUID, made without DICOM, has no Study Instance UID. S08_CT is a copy of S06_CT's study,
           so two sessions share every UID.
Shares     S05 with S05_MR into PRIVB, S06 with S06_MR into PRIVC, and S09 with both its sessions into
           PRIVA, where mronly's group may read only the MR one.
Users      owner (owner of PRIVA), member (member of PRIVA and PROT), collab (collaborator in PRIVB),
           mronly (a PRIVA group that reads subjects and MR sessions only), nobody (no project),
           siteadmin (the site administrator role), and XNAT's own admin and guest.
"""

import hashlib
import io
import os
import zipfile

import requests
from pydicom.dataset import FileDataset, FileMetaDataset
from pydicom.uid import UID, CTImageStorage, ExplicitVRLittleEndian, MRImageStorage

XNAT = os.environ["XNAT_URL"]
PASSWORD = "integration-pass-1"
PROJECTS = {
    "PUB": ["S01", "S02"],
    "PROT": ["S03", "S04"],
    "PRIVA": ["S05", "S06", "S07"],
    "PRIVB": ["S08", "S09"],
    "PRIVC": [],
    "PRIVD": ["S10"],
}
SCANS = {"MR": 3, "CT": 2}
USERS = ["owner", "member", "collab", "mronly", "nobody", "siteadmin"]
MEMBERSHIPS = [
    ("PRIVA", "owner", "owner"),
    ("PRIVA", "member", "member"),
    ("PROT", "member", "member"),
    ("PRIVB", "collaborator", "collab"),
    ("PRIVA", "PRIVA_mronly", "mronly"),
]


def client(user: str | None = None) -> requests.Session:
    """A session signed in as the user; with no user, XNAT's guest."""
    s = requests.Session()
    if user:
        s.auth = (user, "admin" if user == "admin" else PASSWORD)
    return s


admin = client("admin")


def call(method: str, path: str, **kw) -> requests.Response:
    r = admin.request(method, XNAT + path, timeout=300, **kw)
    ok = r.status_code in (200, 201)
    assert ok, f"{method} {path}: {r.status_code} {r.text[:300]}"
    return r


def uid(name: str) -> UID:
    return UID("2.25." + str(int(hashlib.md5(name.encode()).hexdigest(), 16)))


def dicom(study: str, modality: str, series: int, instance: int) -> bytes:
    """One 8x8 image. UIDs are derived from the study name, so a study made twice is the same study."""
    sop_class = MRImageStorage if modality == "MR" else CTImageStorage
    meta = FileMetaDataset()
    meta.MediaStorageSOPClassUID = sop_class
    meta.MediaStorageSOPInstanceUID = uid(f"{study}/{series}/{instance}")
    meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds = FileDataset(None, {}, file_meta=meta, preamble=b"\0" * 128)
    ds.SOPClassUID, ds.SOPInstanceUID = sop_class, meta.MediaStorageSOPInstanceUID
    ds.StudyInstanceUID, ds.SeriesInstanceUID = uid(study), uid(f"{study}/{series}")
    ds.PatientName, ds.PatientID = "SYNTHETIC^PATIENT", "SYNTHETIC"
    ds.StudyDate = ds.SeriesDate = "20260115"
    ds.StudyTime = ds.SeriesTime = "120000"
    ds.Modality, ds.Manufacturer = modality, "SYNTHETIC"
    ds.SeriesDescription = f"{modality} series {series}"
    ds.StudyID, ds.SeriesNumber, ds.InstanceNumber = "1", series, instance
    ds.AccessionNumber = "SYN-" + study
    ds.SamplesPerPixel, ds.PhotometricInterpretation = 1, "MONOCHROME2"
    ds.Rows = ds.Columns = 8
    ds.BitsAllocated, ds.BitsStored, ds.HighBit, ds.PixelRepresentation = 16, 12, 11, 0
    ds.PixelData = bytes(128)
    out = io.BytesIO()
    ds.save_as(out, enforce_file_format=True)
    return out.getvalue()


def import_session(
    project: str, subject: str, label: str, modality: str, study: str | None = None
):
    """Send a study to XNAT's DICOM importer, which builds the session and its scans from the files."""
    study = study or label
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        for series in range(1, SCANS[modality] + 1):
            for instance in range(1, 3 if series == 1 else 2):
                z.writestr(
                    f"{series}-{instance}.dcm", dicom(study, modality, series, instance)
                )
    call(
        "POST",
        "/data/services/import",
        params={
            "import-handler": "DICOM-zip",
            "inbody": "true",
            "dest": f"/archive/projects/{project}/subjects/{subject}/experiments/{label}",
        },
        data=archive.getvalue(),
        headers={"Content-Type": "application/zip"},
    )


def share(project: str, subject: str, into: str, *sessions: str):
    """Share a subject and some of its sessions into another project, under labels of their own."""
    base = f"/data/projects/{project}/subjects/{subject}"
    call("PUT", f"{base}/projects/{into}", params={"label": f"{subject}_{into}"})
    for session in sessions:
        call(
            "PUT",
            f"{base}/experiments/{session}/projects/{into}",
            params={"label": f"{session}_{into}"},
        )


def build():
    call(
        "POST",
        "/xapi/siteConfig",
        json={
            "siteId": "INTEGRATION",
            "siteUrl": XNAT,
            "adminEmail": "admin@example.org",
            "archivePath": "/data/xnat/archive",
            "prearchivePath": "/data/xnat/prearchive",
            "cachePath": "/data/xnat/cache",
            "buildPath": "/data/xnat/build",
            "ftpPath": "/data/xnat/ftp",
            "pipelinePath": "/data/xnat/pipeline",
            "requireLogin": False,
            "initialized": True,
        },
    )
    for user in USERS:
        call(
            "POST",
            "/xapi/users",
            json={
                "username": user,
                "password": PASSWORD,
                "firstName": "Synthetic",
                "lastName": user,
                "email": f"{user}@example.org",
                "enabled": True,
                "verified": True,
            },
        )
    call("PUT", "/xapi/users/siteadmin/roles/Administrator")

    for project in PROJECTS:
        call(
            "PUT",
            f"/data/projects/{project}",
            params={"name": f"Synthetic {project}", "secondary_ID": project},
        )
        access = {"PUB": "public", "PROT": "protected"}.get(project, "private")
        call("PUT", f"/data/projects/{project}/accessibility/{access}")
    call(
        "PUT",
        "/data/projects/PRIVA/groups/PRIVA_mronly",
        params={
            "xdat:userGroup/displayName": "mronly",
            "xnat:projectData_xnat:projectData/ID_PRIVA_R": "1",
            "xnat:subjectData_xnat:subjectData/project_PRIVA_R": "1",
            "xnat:mrSessionData_xnat:mrSessionData/project_PRIVA_R": "1",
        },
    )
    for project, role, user in MEMBERSHIPS:
        call(
            "PUT",
            f"/data/projects/{project}/users/{role}/{user}",
            params={"sendemail": "false"},
        )

    for project, subjects in PROJECTS.items():
        for subject in subjects:
            for modality in SCANS:
                label = f"{subject}_{modality}"
                import_session(
                    project,
                    subject,
                    label,
                    modality,
                    "S06_CT" if label == "S08_CT" else None,
                )

    nouid = "/data/projects/PRIVA/subjects/S05/experiments/S05_NOUID"
    call(
        "PUT",
        nouid,
        params={
            "xsiType": "xnat:mrSessionData",
            "date": "2026-01-15",
            "modality": "MR",
        },
    )
    call(
        "PUT",
        nouid + "/scans/1",
        params={"xsiType": "xnat:mrScanData", "type": "T1", "modality": "MR"},
    )

    share("PRIVA", "S05", "PRIVB", "S05_MR")
    share("PRIVA", "S06", "PRIVC", "S06_MR")
    share("PRIVB", "S09", "PRIVA", "S09_MR", "S09_CT")
