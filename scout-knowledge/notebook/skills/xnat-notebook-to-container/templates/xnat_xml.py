"""Write assessor and scan XML for Container Service `Assessor` and `Scan` output handlers.

Container Service passes the file to XNAT's XML import, which validates it against the
data type's schema, so element order matters: the order here follows xnat.xsd.
Standard library only. See references/assessor-and-scan-xml.md in the skill.
"""

import datetime
import json
import xml.etree.ElementTree as ET

XNAT_NS = "http://nrg.wustl.edu/xnat"
ET.register_namespace("xnat", XNAT_NS)


def _x(tag):
    return f"{{{XNAT_NS}}}{tag}"


def _write(root, path):
    ET.ElementTree(root).write(path, encoding="UTF-8", xml_declaration=True)


def _plain(value):
    """For json.dumps: NumPy scalars and arrays as Python values, anything else as text.
    Without it, a value such as (mask > 0).sum() fails the run after all the work."""
    return value.tolist() if hasattr(value, "tolist") else str(value)


def write_assessor(
    path,
    *,
    session_id,
    project,
    label,
    element,
    namespace=XNAT_NS,
    prefix="xnat",
    assessor_id="",
    custom_fields=None,
    fields=None,
    type_elements=(),
    assessed_on=None,
):
    """Write an image assessor of `session_id`.

    element, namespace, prefix: the data type's top-level element. For a dynamic data type
        (XNAT 1.10+, created by an admin) the element is the type's name and the namespace
        is f"http://xnat.org/{prefix}". Core XNAT only has QC types (QCManualAssessment).
    assessor_id: "" makes XNAT assign the next accession ID. Pass an existing assessor's ID
        to update it in place; otherwise a second assessor with the same label in the
        project is rejected.
    custom_fields: values for the type's custom form, as {form_uuid: {property: value}}.
        This is where a dynamic type's searchable fields live.
    fields: legacy name/value custom fields (xnat:fields), for sites without a custom form.
    type_elements: a schema-defined type's own elements as [(name, text)], in schema
        order, in the type's namespace. QCManualAssessment requires [("pass", ...)].
    """
    if namespace != XNAT_NS:
        ET.register_namespace(prefix, namespace)
    root = ET.Element(
        f"{{{namespace}}}{element}", ID=assessor_id, project=project, label=label
    )
    ET.SubElement(root, _x("date")).text = (
        assessed_on or datetime.date.today()
    ).isoformat()
    if fields:
        container = ET.SubElement(root, _x("fields"))
        for name, value in fields.items():
            ET.SubElement(container, _x("field"), name=str(name)).text = str(value)
    if custom_fields:
        ET.SubElement(root, _x("custom_fields")).text = json.dumps(
            custom_fields, default=_plain
        )
    ET.SubElement(root, _x("imageSession_ID")).text = session_id
    for name, text in type_elements:
        ET.SubElement(root, f"{{{namespace}}}{name}").text = str(text)
    _write(root, path)


def write_scan(
    path, *, session_id, scan_id, scan_type, series_description=None, element="MRScan"
):
    """Write a scan for session `session_id`.

    element: the scan data type's top-level element, matching the session's modality
        (MRScan, CTScan, SMScan, OtherDicomScan, ...).
    scan_id: XNAT replaces an existing scan with this ID, deleting its files. Use an ID
        scheme that can't collide with acquired scans.
    """
    root = ET.Element(_x(element), ID=str(scan_id), type=scan_type)
    ET.SubElement(root, _x("image_session_ID")).text = session_id
    if series_description:
        ET.SubElement(root, _x("series_description")).text = series_description
    _write(root, path)
