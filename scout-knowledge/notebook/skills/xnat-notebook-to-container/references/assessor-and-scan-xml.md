# Assessor and scan XML outputs

An `Assessor` or `Scan` output handler creates an XNAT object from an XML file the
container writes, with no REST call. The behavior below is from the Container Service and
XNAT source (`ContainerFinalizeServiceImpl`, `DefaultCatalogService.insertXmlObject`,
`DataTypesApi`) and was confirmed on a local XNAT 1.11 build, through both XNAT's XML
import and Container Service launches.

## When to use which

| Result | Output |
|---|---|
| Files (features, masks, reports, figures) | `Resource` handler on the session, scan, or subject |
| Values to search or show per session (counts, scores, model version) | `Assessor` handler; values in the type's custom form |
| Values and files that belong together | `Assessor` handler, plus a `Resource` handler `as-a-child-of` the assessor handler |
| A new image series derived from a scan | `Scan` handler, plus a `Resource` handler `as-a-child-of` the scan handler |

## How Container Service handles them

- The output's `path` must name exactly one `.xml` file (for example
  `"path": "assessor/assessor.xml"`). Anything else fails the output.
- XNAT validates the file against the data type's schema, then with its own validator.
  Element order follows the schema's sequence; required elements must be present and
  non-empty.
- The XML must name only the session and project the container was launched on. Take
  both from derived inputs, never from free-text inputs.
- Give every `Assessor` handler `"xsi-type"` (the type's `prefix:complexType`, as in
  `trident:tridentResultData`). Container Service then checks at launch that the user
  can create that type in the project, and hides the wrapper from users who can't.
  Without it, a missing permission shows up only when the upload fails after the run.
- A `Resource` handler can use an `Assessor` or `Scan` handler's name in `as-a-child-of`;
  its files land on the object that handler created.
- Outputs upload one by one. If one fails, the others may already be in XNAT, and the
  container ends `Failed (Upload)`.

## The data type must exist first

The assessor's data type has to be installed on the site before any container can create
one. Neither the agent nor the container creates it; an XNAT administrator does.

- **Dynamic data type (XNAT 1.10+, recommended).** An XNAT administrator creates it under
  Administer > Data Types ("Image Assessor", extending `imageAssessorData`), or with
  `POST /xapi/datatypes/create?name=...&singular=...&plural=...&extends=imageAssessorData`.
  No plugin or restart. XNAT names the element after `name` (`TridentResult`), the
  complex type `tridentResultData`, and gives it the namespace `http://xnat.org/<prefix>`.
  The prefix is auto-generated per site (`x0`, `x1`, ...) unless the admin sets it under
  Advanced Settings. Ask for an explicit prefix (for example `trident`), so the same XML
  works on every site.
- **Custom form for its values.** An XNAT administrator or Custom Form Manager adds a custom form
  to the type (Tools > Custom Forms). Form values are stored in the assessor's
  `custom_fields` JSON, keyed by the form's UUID, then by each field's property name, and
  are searchable. The builder needs the form UUID and the property names.
- **Plugin data type.** Still works: use its element, namespace, and required elements
  from its schema.
- **Core QC types.** `xnat:QCManualAssessment` (requires a non-empty `pass`) and
  `xnat:QCAssessment` (requires per-scan QC elements) exist everywhere, but only fit QC
  results.

Give the builder the admin steps as a request; don't create data types or forms yourself.

## Assessors

- **ID: let XNAT assign it.** Write `ID=""`. The schema requires the attribute, and XNAT
  replaces an empty value with the site's next accession ID (`XNAT_E00042`). Never make
  up IDs in the container. Without the attribute at all, the schema check rejects the
  file. NRG's older examples in NrgXnat/docker-images build IDs in the container
  (`{session}_qc_{datestamp}`, a UUID, or a bare datestamp because other formats failed);
  don't copy that.
- **Label:** unique within the project, derived from the session label
  (`f"{session_label}_TRIDENT"`). A second assessor with the same label and `ID=""` is
  rejected (`Duplicate experiment label`), and the output fails.
- **Reruns.** Pick one with the builder:
  - Update in place: add an optional derived `Assessor` input that finds the session's
    existing assessor of the type, and pass its `id` to the container. The first run gets
    nothing and writes `ID=""`; later runs write the existing ID and XNAT updates that
    assessor (custom fields replaced; files on its resource are added or replaced as
    for any resource).
  - One assessor per run: put a run timestamp in the label, and keep `ID=""`.
- **Unresolved optional inputs.** When an optional input resolves to nothing, Container
  Service leaves its replacement key in place, so the container sees the literal
  `#prior_id#` (a blank `default-value` doesn't change that). Treat a value of the form
  `#...#` as unset.
- Inherited elements (`date`, `custom_fields`, `imageSession_ID`) are in the `xnat`
  namespace; the root element is in the type's namespace.

## Scans

Required: an `ID` attribute and an `image_session_ID` element. `type` and
`series_description` are optional. Use the scan element that matches the session
(`SMScan` in a slide microscopy session, `MRScan`, `CTScan`, `OtherDicomScan`, ...);
XNAT sets the project from the session.

- A scan ID belongs to the session, and XNAT doesn't assign one: the container chooses
  it. XNAT replaces an existing scan with the same ID, deleting that scan's files, and
  Container Service always allows that. A derived scan's ID must come from a scheme that
  can't collide with acquired scans (for example `9000 + n`, agreed with the builder),
  and then a rerun replaces only the derived scan.
- Put the files in a `Resource` handler `as-a-child-of` the scan handler.

## Writing the XML

Use `templates/xnat_xml.py` (standard library only; copy it into `app/`):

```python
from xnat_xml import write_assessor, write_scan

def setting(name):
    value = os.environ.get(name, "")
    return "" if value.startswith("#") and value.endswith("#") else value

write_assessor("/output/assessor/assessor.xml",
               assessor_id=setting("PRIOR_ID"),          # "" on the first run
               session_id=setting("SESSION_ID"), project=setting("PROJECT"),
               label=f"{setting('SESSION_LABEL')}_TRIDENT",
               element="TridentResult", prefix="trident", namespace="http://xnat.org/trident",
               custom_fields={FORM_UUID: {"slides": n_slides, "encoder": encoder}})

write_scan("/output/scan/scan.xml", session_id=setting("SESSION_ID"), scan_id="9001",
           scan_type="TRIDENT features", series_description=f"{encoder} patch features",
           element="SMScan")
```

## command.json pieces

```json
"environment-variables": {"SESSION_ID": "#session_id#", "SESSION_LABEL": "#session_label#",
                          "PROJECT": "#project#", "PRIOR_ID": "#prior_id#"},
"inputs": [
  {"name": "session_id", "type": "string", "required": true},
  {"name": "session_label", "type": "string", "required": true},
  {"name": "project", "type": "string", "required": true},
  {"name": "prior_id", "type": "string", "required": false}
],
"outputs": [
  {"name": "assessor-xml", "mount": "output", "path": "assessor/assessor.xml", "required": true},
  {"name": "assessor-files", "mount": "output", "path": "assessor_files", "required": true}
],
```

In the wrapper:

```json
"derived-inputs": [
  {"name": "sid", "type": "string", "derived-from-wrapper-input": "session",
   "derived-from-xnat-object-property": "id", "provides-value-for-command-input": "session_id"},
  {"name": "slabel", "type": "string", "derived-from-wrapper-input": "session",
   "derived-from-xnat-object-property": "label", "provides-value-for-command-input": "session_label"},
  {"name": "proj", "type": "string", "derived-from-wrapper-input": "session",
   "derived-from-xnat-object-property": "project-id", "provides-value-for-command-input": "project"},
  {"name": "prior", "type": "Assessor", "required": false, "derived-from-wrapper-input": "session",
   "matcher": "@.xsiType == 'trident:tridentResultData'"},
  {"name": "prior-id", "type": "string", "required": false, "derived-from-wrapper-input": "prior",
   "derived-from-xnat-object-property": "id", "provides-value-for-command-input": "prior_id"}
],
"output-handlers": [
  {"name": "assessor", "accepts-command-output": "assessor-xml", "as-a-child-of": "session", "type": "Assessor",
   "xsi-type": "trident:tridentResultData"},
  {"name": "assessor-resource", "accepts-command-output": "assessor-files", "as-a-child-of": "assessor",
   "type": "Resource", "label": "TRIDENT"}
]
```

If a session can hold more than one assessor of the type, the `prior` matcher finds
several and the user must pick one at launch; keep to one per session, or narrow the
matcher.
