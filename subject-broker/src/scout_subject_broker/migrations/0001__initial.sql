CREATE TABLE subject_label (
    label   TEXT PRIMARY KEY,
    created TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- patient_id is the DICOM PatientID without leading or trailing whitespace. Several
-- PatientIDs may share one label.
CREATE TABLE patient_identifier (
    patient_id    TEXT PRIMARY KEY,
    subject_label TEXT NOT NULL REFERENCES subject_label (label),
    created       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX patient_identifier_subject_label_idx ON patient_identifier (subject_label);
