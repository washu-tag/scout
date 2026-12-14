/* A synthetic site, so the design can be shown anywhere. Loaded only when no backend answers. */
import { EMPTY_FILTER, parseAsk, vocabulary } from './filters';
import { iso, sortedBy } from './format';
import { ApiError, uuid } from './http';
import { INACTIVE, foldInactive, xnatProject } from './inactive';
import { localDownload, localLists, readRecent, type StoredWorklist } from './lists';
import { writeDicom } from './dicom';
import { isRoutine } from './scans';
import { mulberry, sampleHasImages, sliceValues } from './slices';
import type {
  AccessRequest,
  WorklistItem,
  Resource,
  Api,
  Assessor,
  Command,
  CommandInput,
  DicomTag,
  Dir,
  InputValues,
  LogFile,
  Extras,
  Facet,
  FileGroup,
  FindRequest,
  Me,
  ModalityCounts,
  Prearchived,
  Project,
  ProjectPerson,
  ProjectRole,
  Recent,
  Report,
  Scan,
  Session,
  SessionPage,
  SessionQuery,
  SessionSort,
} from './types';

/** A subject as the sample site keeps it: its sessions newest first. */
interface SampleSubject {
  id: string;
  label: string;
  sex: string;
  age: number;
  sessions: string[];
}

const CPT: Record<string, string> = {
  'CT CHEST WO CONTRAST': '71250',
  'CT CHEST LOW DOSE': '71271',
  'CT ABDOMEN PELVIS W CONTRAST': '74177',
  'MRI ABDOMEN W WO CONTRAST LIVER': '74183',
  'MRI BRAIN WO CONTRAST': '70551',
};

/** A plausible header for one image of a synthetic series, as XNAT lists it: one sequence deep.
    MR is Siemens XA's enhanced multi-frame image, whose geometry sits in functional groups. */
function sampleHeader(s: Session, scan: Scan, subject: SampleSubject | undefined): DicomTag[] {
  const mr = (scan.modality || s.modality) === 'MR';
  const study = `1.2.826.0.1.3680043.8.498.${s.id.replace(/\D/g, '') || '1'}`;
  const sopClass = mr ? '1.2.840.10008.5.1.4.1.1.4.1' : '1.2.840.10008.5.1.4.1.1.2';
  const [maker, ...model] = (
    s.scanner || (mr ? 'SIEMENS MAGNETOM Vida' : 'SIEMENS SOMATOM Force')
  ).split(' ');
  const t = (tag: string, vr: string, name: string, value: string | number = ''): DicomTag => ({
    tag,
    vr,
    name,
    value: String(value),
  });
  const sq = (tag: string, name: string, ...items: DicomTag[][]): DicomTag => ({
    ...t(tag, 'SQ', name),
    items,
  });
  const code = (value: string, scheme: string, meaning: string) => [
    t('(0008,0100)', 'SH', 'CodeValue', value),
    t('(0008,0102)', 'SH', 'CodingSchemeDesignator', scheme),
    t('(0008,0104)', 'LO', 'CodeMeaning', meaning),
  ];
  const ref = (sopClassUid: string, uid: string) => [
    t('(0008,1150)', 'UI', 'ReferencedSOPClassUID', sopClassUid),
    t('(0008,1155)', 'UI', 'ReferencedSOPInstanceUID', uid),
  ];
  const frame = [
    t('(0018,9114)', 'SQ', 'MREchoSequence'),
    t('(0018,9226)', 'SQ', 'MRImageFrameTypeSequence'),
    t('(0020,9111)', 'SQ', 'FrameContentSequence'),
    t('(0020,9113)', 'SQ', 'PlanePositionSequence'),
    t('(0028,9132)', 'SQ', 'FrameVOILUTSequence'),
  ];
  return [
    t('(0008,0005)', 'CS', 'SpecificCharacterSet', 'ISO_IR 100'),
    t(
      '(0008,0008)',
      'CS',
      'ImageType',
      mr ? 'ORIGINAL\\PRIMARY\\M\\NONE' : 'ORIGINAL\\PRIMARY\\AXIAL',
    ),
    t('(0008,0016)', 'UI', 'SOPClassUID', sopClass),
    t('(0008,0018)', 'UI', 'SOPInstanceUID', `${scan.uid || study}.1`),
    t('(0008,0020)', 'DA', 'StudyDate', s.date.slice(0, 10).replace(/-/g, '')),
    t('(0008,0050)', 'SH', 'AccessionNumber', s.accession),
    t('(0008,0060)', 'CS', 'Modality', scan.modality || s.modality),
    t('(0008,0070)', 'LO', 'Manufacturer', maker),
    t('(0008,1030)', 'LO', 'StudyDescription', s.type),
    sq('(0008,1032)', 'ProcedureCodeSequence', code(CPT[s.type] || '', 'C4', s.type)),
    t('(0008,103E)', 'LO', 'SeriesDescription', scan.desc),
    t('(0008,1090)', 'LO', 'ManufacturerModelName', model.join(' ')),
    sq('(0008,1110)', 'ReferencedStudySequence', ref('1.2.840.10008.3.1.2.3.1', study)),
    sq('(0008,1111)', 'ReferencedPerformedProcedureStepSequence'),
    sq(
      '(0008,1140)',
      'ReferencedImageSequence',
      ...(mr ? [1, 2, 3] : [1, 2]).map((n) => ref(sopClass, `${study}.1.${n}`)),
    ),
    t('(0010,0010)', 'PN', 'PatientName', subject?.label || s.subjectLabel),
    t('(0010,0020)', 'LO', 'PatientID', s.subjectLabel),
    t('(0010,0040)', 'CS', 'PatientSex', subject?.sex || ''),
    t(
      '(0010,1010)',
      'AS',
      'PatientAge',
      subject?.age ? `${String(subject.age).padStart(3, '0')}Y` : '',
    ),
    ...(mr
      ? [t('(0018,0087)', 'DS', 'MagneticFieldStrength', '3')]
      : [t('(0018,0050)', 'DS', 'SliceThickness', '1.25'), t('(0018,0060)', 'DS', 'KVP', '120')]),
    t('(0018,1030)', 'LO', 'ProtocolName', scan.type || scan.desc),
    ...(mr
      ? []
      : [
          sq(
            '(0018,9346)',
            'CTDIPhantomTypeCodeSequence',
            code('113691', 'DCM', 'IEC Body Dosimetry Phantom'),
          ),
        ]),
    t('(0020,000D)', 'UI', 'StudyInstanceUID', study),
    t('(0020,000E)', 'UI', 'SeriesInstanceUID', scan.uid || `${study}.${scan.id}`),
    t('(0020,0011)', 'IS', 'SeriesNumber', scan.id),
    t('(0020,0013)', 'IS', 'InstanceNumber', '1'),
    ...(mr
      ? [t('(0028,0008)', 'IS', 'NumberOfFrames', scan.frames || 1)]
      : [t('(0020,0037)', 'DS', 'ImageOrientationPatient', '1\\0\\0\\0\\1\\0')]),
    t('(0028,0010)', 'US', 'Rows', mr ? 256 : 512),
    t('(0028,0011)', 'US', 'Columns', mr ? 256 : 512),
    ...(mr ? [] : [t('(0028,0030)', 'DS', 'PixelSpacing', '0.683\\0.683')]),
    t('(0028,0100)', 'US', 'BitsAllocated', 16),
    ...(mr
      ? []
      : [t('(0028,1050)', 'DS', 'WindowCenter', 40), t('(0028,1051)', 'DS', 'WindowWidth', 400)]),
    sq('(0040,0275)', 'RequestAttributesSequence', [
      t('(0040,0008)', 'SQ', 'ScheduledProtocolCodeSequence'),
      t('(0040,0009)', 'SH', 'ScheduledProcedureStepID', s.accession),
      t('(0040,1001)', 'SH', 'RequestedProcedureID', s.accession),
    ]),
    ...(mr
      ? [
          sq('(5200,9229)', 'SharedFunctionalGroupsSequence', [
            t('(0018,9006)', 'SQ', 'MRImagingModifierSequence'),
            t('(0018,9042)', 'SQ', 'MRReceiveCoilSequence'),
            t('(0018,9049)', 'SQ', 'MRTransmitCoilSequence'),
            t('(0018,9112)', 'SQ', 'MRTimingAndRelatedParametersSequence'),
            t('(0018,9125)', 'SQ', 'MRFOVGeometrySequence'),
            t('(0020,9071)', 'SQ', 'FrameAnatomySequence'),
            t('(0020,9116)', 'SQ', 'PlaneOrientationSequence'),
            t('(0028,9110)', 'SQ', 'PixelMeasuresSequence'),
          ]),
          sq(
            '(5200,9230)',
            'PerFrameFunctionalGroupsSequence',
            ...Array.from({ length: scan.frames || 1 }, () => frame),
          ),
        ]
      : []),
  ];
}

type ScanTemplate = [id: string, desc: string, type: string, frames: number, kind: string];

const TEMPLATES: Record<string, ScanTemplate[]> = {
  ctChest: [
    ['1', 'Topogram 0.6 T20f', 'Topogram 0.6 T20f', 2, 'loc'],
    ['2', 'AXIAL CHEST 1.25MM', 'AXIAL CHEST 1.25MM', 280, 'ct-chest'],
    ['3', 'AXIAL LUNG 5MM', 'AXIAL LUNG 5MM', 70, 'ct-chest'],
    ['4', 'MIP 8MM AXIAL', 'MIP 8MM AXIAL', 44, 'ct-chest'],
    ['99', 'Dose Report', 'Dose Report', 1, 'dose'],
  ],
  pacs: [['1', 'AXIAL CHEST 1.25MM', 'AXIAL CHEST 1.25MM', 167, 'ct-chest']],
  pacsStub: [['1', 'Scout stub - no image data', 'Scout stub - no image data', 1, 'stub']],
  ctAbd: [
    ['1', 'Topogram 0.6 T20f', 'Topogram 0.6 T20f', 2, 'loc'],
    ['2', 'ARTERIAL 2.5MM', 'ARTERIAL 2.5MM', 150, 'ct-abd-art'],
    ['3', 'PORTAL VENOUS 2.5MM', 'PORTAL VENOUS 2.5MM', 156, 'ct-abd'],
    ['4', 'DELAYED 5MM', 'DELAYED 5MM', 64, 'ct-abd'],
    ['5', 'COR PV 3MM', 'COR PV 3MM', 120, 'ct-abd'],
  ],
  mrLiver: [
    ['1', '3-Plane Loc', '3-Plane Loc', 9, 'loc'],
    ['2', 'T2 HASTE AX', 'T2 HASTE AX', 30, 'mr-abd-t2'],
    ['3', 'DWI b50/400/800', 'DWI', 90, 'mr-abd-dwi'],
    ['4', 'ADC', 'ADC', 30, 'mr-abd-adc'],
    ['5', 'T1 VIBE PRE', 'T1 VIBE', 72, 'mr-abd-t1'],
    ['6', 'T1 VIBE ARTERIAL', 'T1 VIBE', 72, 'mr-abd-t1c'],
    ['7', 'T1 VIBE PORTAL', 'T1 VIBE', 72, 'mr-abd-t1c'],
    ['8', 'T1 VIBE 20MIN HBP', 'T1 VIBE', 72, 'mr-abd-hbp'],
  ],
  mrBrain: [
    ['1', 'AAHead_Scout', 'AAHead_Scout', 3, 'loc-head'],
    ['2', 'T1 MPRAGE SAG 1MM', 'T1 MPRAGE', 176, 'mr-brain-t1'],
    ['3', 'T2 FLAIR AX', 'T2 FLAIR', 40, 'mr-brain-flair'],
    ['4', 'DWI AX', 'DWI', 40, 'mr-brain-dwi'],
    ['5', 'SWI AX', 'SWI', 72, 'mr-brain-swi'],
    ['6', 'T2 TSE AX', 'T2 TSE', 40, 'mr-brain-t2'],
  ],
};
// Sample images are made in the browser, small enough to make a slice as it is shown.
const SAMPLE_PIXELS = 192;

/** A SEG scan as XNAT Workstation saves one: drawn on scan `on`, numbered 30NN, 31NN... */
function segScan(scans: Scan[], on: string): Scan {
  const ids = new Set(scans.map((x) => x.id));
  let prefix = 30;
  while (ids.has(`${prefix}${on.padStart(2, '0')}`)) prefix++;
  return {
    id: `${prefix}${on.padStart(2, '0')}`,
    desc: 'Segmentation',
    type: 'SEG',
    xsiType: 'xnat:segScanData',
    frames: 1,
    quality: '',
    modality: 'SEG',
    kind: 'seg',
    note: '',
    uid: '',
    files: 1,
    size: 2.1e5,
  };
}

const REPORTS = {
  nodule: (size: number, lobe: string) => ({
    findings: `Lungs: ${size} mm solid nodule in the ${lobe} (series 2). No consolidation or pleural effusion. Mild centrilobular emphysema. Airways are patent.\nMediastinum: No lymphadenopathy. Heart size is normal.\nUpper abdomen: Unremarkable.`,
    impression: `${size} mm solid ${lobe} nodule. Recommend follow-up chest CT in ${size >= 8 ? '3 months' : '6 to 12 months'} per Fleischner Society guidelines.`,
    followUp: true,
  }),
  clear: () => ({
    findings:
      'Lungs: No suspicious pulmonary nodule. No consolidation or effusion.\nMediastinum: No lymphadenopathy.\nUpper abdomen: Unremarkable.',
    impression: 'No acute cardiopulmonary abnormality. Previously described nodule is stable.',
    followUp: false,
  }),
  liver: (n: number, seg: string, size: string) => ({
    findings: `Liver: ${n} hypoenhancing lesions, the largest in segment ${seg} measuring ${size} cm, consistent with metastases. Portal veins are patent.\nSpleen, pancreas, adrenals: Unremarkable.\nNo ascites.`,
    impression: `Hepatic metastatic disease, ${n} lesions; largest ${size} cm in segment ${seg}.`,
  }),
  lirads: (cat: string, seg: string, size: string) => ({
    findings: `Liver: Cirrhotic morphology. ${size} cm observation in segment ${seg} with arterial phase hyperenhancement${cat === 'LR-5' ? ', washout and an enhancing capsule' : ' and washout'}.\nNo tumor in vein. Spleen measures 14 cm.`,
    impression: `${cat} observation in segment ${seg}, ${size} cm.`,
  }),
  brain: () => ({
    findings:
      'No acute infarct, hemorrhage or mass effect. Ventricles and sulci are normal for age. Scattered T2/FLAIR white matter hyperintensities, likely chronic small vessel disease.',
    impression: 'No acute intracranial abnormality.',
  }),
};
const PEOPLE: [string, string][] = [
  ['arivera', 'Alex Rivera'],
  ['mlin', 'Mei Lin'],
  ['jokafor', 'Jide Okafor'],
  ['rsalvarez', 'Rosa Alvarez'],
  ['tnguyen', 'Tuan Nguyen'],
  ['dbrooks', 'Dana Brooks'],
  ['spatel', 'Sanjay Patel'],
  ['elindqvist', 'Erik Lindqvist'],
  ['amoreau', 'Anaïs Moreau'],
];

interface SampleProject {
  id: string;
  name: string;
  description: string;
  role: Project['role'];
  access: string;
  pi?: string;
  n: number;
  mk?: string;
  prefix?: string;
  visits?: [number, number];
  rep?: string;
  seg?: boolean;
  qc?: boolean;
  month?: [number, number];
  counts?: [number, number];
}

export interface SampleDb {
  projects: Project[];
  sessions: Session[];
  subjects: Record<string, SampleSubject[]>;
  scans: Record<string, Scan[]>;
  extras: Record<string, Extras>;
  reports: Record<string, Report>;
  people: Record<string, ProjectPerson[]>;
  requests: Record<string, AccessRequest[]>;
  prearchive: Prearchived[];
  me: Me;
  recent: Recent[];
  /** Session counts of projects the user can't open. */
  closed: Record<string, number>;
}

function buildSample(): SampleDb {
  const r = mulberry(20261117);
  const today = new Date(2026, 10, 17);
  const pick = <T>(a: readonly T[]): T => a[Math.floor(r() * a.length)];
  const between = (a: number, b: number) => a + Math.floor(r() * (b - a + 1));
  const daysAgo = (n: number) => {
    const t = new Date(today);
    t.setDate(t.getDate() - n);
    return t;
  };
  const defs: SampleProject[] = [
    {
      id: 'PULM_NODULE',
      name: 'Pulmonary Nodule Cohort',
      description:
        'Chest CTs with a pulmonary nodule, identified from radiology reports, and the follow-up CTs that came after.',
      role: 'owner',
      access: 'private',
      pi: 'M. Lin',
      n: 64,
      mk: 'ctChest',
      prefix: 'PN',
      visits: [1, 4],
      rep: 'nodule',
    },
    {
      id: 'LIVER_METS',
      name: 'Liver Mets Segmentation',
      description: 'Contrast abdomen CTs with liver lesion segmentations stored as DICOM SEG.',
      role: 'member',
      access: 'private',
      pi: 'J. Okafor',
      n: 38,
      mk: 'ctAbd',
      prefix: 'LM',
      visits: [1, 3],
      rep: 'liver',
      seg: true,
    },
    {
      id: 'LIRADS',
      name: 'LI-RADS Progression',
      description:
        'Consecutive liver CT and MRI exams for patients with a LI-RADS category, to study how categories change.',
      role: 'collaborator',
      access: 'protected',
      pi: 'R. Alvarez',
      n: 46,
      mk: 'lirads',
      prefix: 'LR',
      visits: [2, 4],
      rep: 'lirads',
    },
    {
      id: 'NEURO_QA',
      name: 'Brain MR Protocol QA',
      description:
        'Brain MRI exams reviewed for protocol adherence and image quality before research use.',
      role: 'owner',
      access: 'private',
      pi: 'T. Nguyen',
      n: 30,
      mk: 'mrBrain',
      prefix: 'NQ',
      visits: [1, 2],
      rep: 'brain',
      qc: true,
    },
    {
      id: '202609',
      name: '202609',
      description: 'Studies retrieved from PACS in September 2026',
      role: 'owner',
      access: 'private',
      n: 11,
      mk: 'pacs',
      prefix: 'EPIC',
      visits: [1, 1],
      rep: 'nodule',
      month: [2026, 8],
    },
    {
      id: '202610',
      name: '202610',
      description: 'Studies retrieved from PACS in October 2026',
      role: 'owner',
      access: 'private',
      n: 9,
      mk: 'pacs',
      prefix: 'EPIC',
      visits: [1, 1],
      rep: 'nodule',
      month: [2026, 9],
    },
    {
      id: '202611',
      name: '202611',
      description: 'Studies retrieved from PACS in November 2026',
      role: 'owner',
      access: 'private',
      n: 6,
      mk: 'pacs',
      prefix: 'EPIC',
      visits: [1, 1],
      rep: 'nodule',
      month: [2026, 10],
    },
    {
      id: 'LDCT_SCREEN',
      name: 'Lung Screening LDCT',
      description:
        'Low-dose screening chest CTs with Lung-RADS categories. Protected: ask an owner for access.',
      role: 'none',
      access: 'protected',
      pi: 'S. Patel',
      n: 0,
      counts: [412, 655],
    },
  ];
  const db: SampleDb = {
    projects: [],
    sessions: [],
    subjects: {},
    scans: {},
    extras: {},
    reports: {},
    people: {},
    requests: {},
    prearchive: [],
    closed: {},
    me: {
      username: PEOPLE[0][0],
      name: PEOPLE[0][1],
      xnatUrl: 'https://xnat.example.org',
      launchpadUrl: '',
      canLaunch: true,
      showDownloads: true,
      // ?legacy=0 shows the app as a user without the legacy-xnat role sees it.
      legacyXnat: new URLSearchParams(location.search).get('legacy') !== '0',
    },
    recent: [],
  };
  let eNum = 1040,
    sNum = 300,
    acc = 272480000;
  for (const d of defs) {
    db.projects.push({
      id: d.id,
      name: d.name,
      description: d.description,
      role: d.role,
      access: d.access,
      pi: d.pi || '',
      inactive: !!d.month,
    });
    db.subjects[d.id] = [];
    if (!d.n) {
      db.closed[d.id] = d.counts![1];
      continue;
    }
    for (let i = 0; i < d.n; i++) {
      const label =
        d.prefix === 'EPIC'
          ? `EPIC${between(9200000, 9399999)}`
          : `${d.prefix}-${String(i + 1).padStart(4, '0')}`;
      const subj: SampleSubject = {
        id: `XNAT_S${String(++sNum).padStart(5, '0')}`,
        label,
        sex: pick(['F', 'M']),
        age: between(38, 84),
        sessions: [],
      };
      const visits = between(d.visits![0], d.visits![1]);
      let t = d.month
        ? new Date(d.month[0], d.month[1], between(1, 28))
        : daysAgo(between(200, 1400));
      for (let v = 0; v < visits; v++) {
        let mk = d.mk!,
          mod = 'CT',
          desc = 'CT CHEST WO CONTRAST';
        if (mk === 'lirads') {
          mk = r() < 0.5 ? 'mrLiver' : 'ctAbd';
        }
        if (mk === 'ctAbd') desc = 'CT ABDOMEN PELVIS W CONTRAST';
        if (mk === 'mrLiver') {
          mod = 'MR';
          desc = 'MRI ABDOMEN W WO CONTRAST LIVER';
        }
        if (mk === 'mrBrain') {
          mod = 'MR';
          desc = 'MRI BRAIN WO CONTRAST';
        }
        if (mk === 'pacs') {
          desc = 'CT CHEST LOW DOSE';
          if (r() < 0.25) mk = 'pacsStub';
        }
        const date = iso(t);
        const id = `XNAT_E${String(++eNum).padStart(5, '0')}`;
        const ins = new Date(t);
        ins.setDate(ins.getDate() + between(1, 12));
        const inserted = iso(ins > today ? today : ins);
        const s: Session = {
          id,
          label: `${label}_${mod}_${date.replace(/-/g, '')}`,
          project: d.id,
          subjectId: subj.id,
          subjectLabel: label,
          date,
          modality: mod,
          accession: String(++acc + between(1, 900)),
          type: desc,
          inserted,
          scanner:
            mod === 'MR'
              ? 'SIEMENS MAGNETOM Vida'
              : pick(['SIEMENS SOMATOM Force', 'GE Revolution CT']),
          xsiType: mod === 'MR' ? 'xnat:mrSessionData' : 'xnat:ctSessionData',
        };
        db.sessions.push(s);
        subj.sessions.push(id);
        db.scans[id] = TEMPLATES[mk].map(([sid, sdesc, type, frames, kind]) => {
          const f = frames > 9 ? frames + between(-12, 12) : frames;
          const q = r();
          const quality =
            kind === 'stub'
              ? 'unusable'
              : q < 0.06
                ? 'questionable'
                : q < 0.08
                  ? 'unusable'
                  : 'usable';
          return {
            id: sid,
            desc: sdesc,
            type,
            frames: f,
            quality,
            modality: kind === 'dose' ? 'SR' : mod,
            kind,
            seed: Math.floor(r() * 1e6),
            uid: `1.3.12.2.1107.5.1.4.${between(10000, 99999)}.${eNum}${sid}`,
            files: f,
            size: kind === 'stub' ? 983 : f * (mod === 'MR' ? 180e3 : 525e3),
            note: '',
          };
        });
        const assessors: Assessor[] = [],
          resources: Extras['resources'] = [];
        if (d.seg && r() < 0.75) {
          db.scans[id].push(segScan(db.scans[id], '3'));
          // The draws a segmentation assessor made here, so the rest of the sample stays the same.
          ++eNum;
          between(2, 5);
          pick(PEOPLE);
          between(5, 90);
        }
        if (d.qc)
          assessors.push({
            id: `XNAT_E${String(++eNum).padStart(5, '0')}`,
            label: `${s.label}_QC`,
            type: 'QC · Manual review',
            detail: r() < 0.85 ? 'Passed' : 'Failed: motion in T1 MPRAGE',
            by: pick(PEOPLE)[0],
            date: iso(daysAgo(between(5, 200))),
            tone: 'emerald',
          });
        if (mk !== 'pacs' && mk !== 'pacsStub')
          resources.push({
            label: 'SNAPSHOTS',
            format: 'GIF',
            count: db.scans[id].length,
            size: db.scans[id].length * 21e3,
          });
        db.extras[id] = { assessors, resources };
        const lobe = pick([
          'right upper lobe',
          'right lower lobe',
          'left upper lobe',
          'left lower lobe',
          'right middle lobe',
        ]);
        const rep =
          d.rep === 'nodule'
            ? v === 0
              ? REPORTS.nodule(between(4, 11), lobe)
              : REPORTS.clear()
            : d.rep === 'liver'
              ? REPORTS.liver(
                  between(2, 6),
                  pick(['II', 'IVa', 'VI', 'VII', 'VIII']),
                  (between(12, 48) / 10).toFixed(1),
                )
              : d.rep === 'lirads'
                ? REPORTS.lirads(
                    pick(['LR-3', 'LR-4', 'LR-4', 'LR-5']),
                    pick(['V', 'VI', 'VII', 'VIII']),
                    (between(10, 36) / 10).toFixed(1),
                  )
                : REPORTS.brain();
        db.reports[id] = { text: `${rep.findings}\n\nIMPRESSION: ${rep.impression}`, ...rep };
        t = new Date(t);
        t.setDate(t.getDate() + between(80, 400));
        if (t > today) break;
      }
      subj.sessions.sort((a, b) =>
        db.sessions
          .find((x) => x.id === b)!
          .date.localeCompare(db.sessions.find((x) => x.id === a)!.date),
      );
      db.subjects[d.id].push(subj);
    }
    const pp: [string, string, string | null][] = [
      [PEOPLE[0][0], PEOPLE[0][1], d.role === 'none' ? null : d.role],
    ];
    for (let k = 0; k < between(3, 6); k++) {
      const p = PEOPLE[1 + ((k * 3 + d.id.length) % (PEOPLE.length - 1))];
      if (!pp.find((x) => x[0] === p[0]))
        pp.push([p[0], p[1], k === 0 ? 'owner' : pick(['member', 'member', 'collaborator'])]);
    }
    db.people[d.id] = pp
      .filter((p) => p[2])
      .map(([login, name, role]) => ({
        login,
        name,
        email: `${login}@example.org`,
        role: role!,
        since: iso(daysAgo(between(30, 900))),
      }));
    if (d.role === 'owner' && !d.month)
      db.requests[d.id] = [
        {
          login: 'amoreau',
          name: 'Anaïs Moreau',
          email: 'amoreau@example.org',
          asked: 'collaborator',
          when: iso(daysAgo(1)),
          note: 'Validating a nodule detection model on held-out CTs.',
        },
        {
          login: 'elindqvist',
          name: 'Erik Lindqvist',
          email: 'elindqvist@example.org',
          asked: 'member',
          when: iso(daysAgo(4)),
          note: 'Joining the reader study as a second reader.',
        },
      ];
  }
  const pre: [string, string, string, string, number, number][] = [
    ['PULM_NODULE', 'PN-0065_CT_20261116', 'PN-0065', 'READY', 0, 5],
    ['PULM_NODULE', 'PN-0012_CT_20261115', 'PN-0012', 'CONFLICT', 1, 5],
    ['NEURO_QA', 'NQ-0031_MR_20261116', 'NQ-0031', 'READY', 0, 6],
    ['NEURO_QA', 'NQ-0032_MR_20261116', '', 'ERROR', 0, 2],
    ['202611', 'EPIC9318822_20261114', 'EPIC9318822', 'READY', 3, 1],
    ['LIVER_METS', 'LM-0039_CT_20261117', 'LM-0039', 'RECEIVING', 0, 3],
  ];
  db.prearchive = pre.map(([project, name, subject, status, ago, scans], i) => ({
    project,
    name,
    subject,
    status,
    scans,
    uploaded:
      iso(daysAgo(ago)) +
      ` ${String(8 + i).padStart(2, '0')}:${String(10 + i * 7).padStart(2, '0')}`,
    scanDate: iso(daysAgo(ago + 1)),
    timestamp: `20261${String(110 + i)}_0930${i}`,
    message:
      status === 'CONFLICT'
        ? 'A session with this label is already archived. Archiving would merge or overwrite its scans.'
        : status === 'ERROR'
          ? 'The DICOM headers did not name a subject. Choose one before archiving.'
          : status === 'RECEIVING'
            ? 'Images are still arriving from the scanner.'
            : '',
  }));
  db.recent = db.sessions
    .filter((s) => ['PULM_NODULE', 'LIVER_METS', 'NEURO_QA'].includes(s.project))
    .slice(0, 60)
    .filter((_, i) => i % 19 === 3)
    .slice(0, 3)
    .map((s, i) => ({ id: s.id, at: iso(daysAgo(i * 2)) }));
  return db;
}

const SAMPLE_COMMANDS: Command[] = [
  {
    wrapperId: 4,
    name: 'debug-session',
    label: 'debug-session',
    description: 'Run the debug container with a session mounted and create an output resource',
    image: 'busybox:latest',
    root: 'session',
  },
  {
    wrapperId: 5,
    name: 'debug-scan',
    label: 'debug-scan',
    description: 'Run the debug container with a scan mounted and create an output resource',
    image: 'busybox:latest',
    root: 'scan',
  },
  {
    wrapperId: 9,
    name: 'dcm2niix-scan',
    label: 'dcm2niix',
    description: "Convert a scan's DICOM to NIfTI, with a BIDS sidecar",
    image: 'xnat/dcm2niix:1.0',
    root: 'scan',
  },
  {
    wrapperId: 11,
    name: 'dose-report',
    label: 'dose-report',
    description: "Read the radiation dose from a scanner's dose report",
    image: 'xnat/dose-reader:1.0',
    root: 'scan',
  },
];
// The types each wrapper runs on, as its contexts; XNAT also matches their children, and every scan
// type is a child of xnat:imageScanData.
const CONTEXTS: Record<number, string[]> = {
  4: ['xnat:imageSessionData'],
  5: ['xnat:imageScanData'],
  9: ['xnat:mrScanData', 'xnat:ctScanData', 'xnat:petScanData'],
  11: ['xnat:srScanData'],
};
const SCAN_TYPES: Record<string, string> = {
  MR: 'xnat:mrScanData',
  CT: 'xnat:ctScanData',
  PT: 'xnat:petScanData',
  SR: 'xnat:srScanData',
  OT: 'xnat:otherDicomScanData',
};
const KNOWN_SCAN_TYPES = new Set([...Object.values(SCAN_TYPES), 'xnat:scScanData']);
// The XNAT command each wrapper belongs to.
const COMMAND_OF: Record<number, number> = { 4: 1, 5: 1, 9: 2, 11: 3 };
const textInput = (
  name: string,
  value: string,
  more: Partial<CommandInput> = {},
): CommandInput => ({
  name,
  label: name,
  description: '',
  type: 'text',
  required: false,
  advanced: false,
  options: [],
  default: value,
  hasDefault: !!value,
  ...more,
});
const DEBUG_INPUTS = [
  textInput('command', 'echo hello world', {
    required: true,
    description: 'The shell command the container runs.',
  }),
  textInput('output-file', 'out.txt', {
    description: 'The file in /output that takes its output.',
  }),
];
const SAMPLE_INPUTS: Record<number, CommandInput[]> = {
  4: DEBUG_INPUTS,
  5: DEBUG_INPUTS,
  9: [
    textInput('bids', 'true', {
      type: 'boolean',
      label: 'Write a BIDS sidecar',
      description: 'A JSON file of the scan parameters next to each image.',
    }),
    textInput('compression', 'y', {
      type: 'select-one',
      label: 'Compression',
      options: ['y', 'n', 'i'],
      description: 'y compresses with gzip, i uses pigz, n leaves it uncompressed.',
    }),
    textInput('other-options', '', {
      label: 'Other options',
      advanced: true,
      description: 'More dcm2niix flags, as typed on its command line.',
    }),
  ],
};
interface SampleRun {
  id: number;
  session: string;
  scan?: string;
  wrapperId: number;
  at: number;
  inputs: InputValues;
  killed?: number;
  /** The launch that queued it, as Container Service's job ID. */
  job: string;
}
export function sampleApi(): Api {
  const db = buildSample();
  const runs: SampleRun[] = [];
  // Each project's defaults, by "project:wrapper".
  const defaults: Record<string, InputValues> = {};
  const asOwner = (project: string) =>
    db.projects.find((p) => p.id === project)?.role === 'owner'
      ? Promise.resolve()
      : Promise.reject(
          new ApiError(403, "XNAT lets only the project's owners change its commands."),
        );
  // A simulated run: queued a few seconds, running up to 20, then complete (about one in nine fails).
  const runStatus = (r: SampleRun) => {
    if (r.killed) return 'Killed';
    const key = r.session + (r.scan || '');
    const t = (Date.now() - r.at) / 1000;
    return t < 4
      ? 'Created'
      : t < 12 + (key.charCodeAt(key.length - 2) % 10)
        ? 'Running'
        : (key.charCodeAt(key.length - 1) + r.wrapperId + r.id) % 9 === 0
          ? 'Failed'
          : 'Complete';
  };
  const wait = <T>(v: T, ms?: number) => new Promise<T>((ok) => setTimeout(() => ok(v), ms || 120));
  // What a simulated run logs so far: a line a second while it runs, and why it failed on stderr.
  const runLines = (r: SampleRun, file: LogFile) => {
    const status = runStatus(r);
    const cmd = SAMPLE_COMMANDS.find((c) => c.wrapperId === r.wrapperId)!;
    const input = r.scan ? `/input/SCANS/${r.scan}` : '/input';
    const lines =
      file === 'stderr'
        ? status === 'Failed'
          ? [
              'Traceback (most recent call last):',
              '  File "/app/run.py", line 42, in <module>',
              `RuntimeError: no DICOM files under ${input}`,
            ]
          : []
        : [
            'hello logging',
            `${cmd.name}: reading ${input}`,
            ...Array.from({ length: 10 }, (_, i) => `step ${i + 1} of 10 done`),
            ...(status === 'Complete'
              ? [`wrote /output/${r.inputs['output-file'] || 'out.txt'}`]
              : []),
          ];
    const seconds = Math.floor(((r.killed ?? Date.now()) - r.at) / 1000) - 4;
    return status === 'Running' || status === 'Killed'
      ? lines.slice(0, Math.max(0, seconds))
      : status === 'Created'
        ? []
        : lines;
  };
  const folded = foldInactive(db.projects, db.sessions, !!db.me.mergeInactiveSubjects);
  const shown = folded.projects;
  const all = folded.sessions;
  const byId = new Map(all.map((s) => [s.id, s]));
  const sessionsOf = (pid: string) => all.filter((s) => s.project === pid);
  const subjectsOf = (pid: string): SampleSubject[] => {
    if (pid !== INACTIVE) return db.subjects[pid] || [];
    const m = new Map<string, SampleSubject>();
    for (const s of sortedBy(sessionsOf(INACTIVE), (x) => x.date, -1)) {
      if (!m.has(s.subjectId))
        m.set(s.subjectId, {
          id: s.subjectId,
          label: s.subjectLabel,
          sex: '',
          age: 0,
          sessions: [],
        });
      m.get(s.subjectId)!.sessions.push(s.id);
    }
    return [...m.values()];
  };
  const page = (
    list: Session[],
    q: { sort?: SessionSort; dir?: Dir; page?: number; size?: number },
  ): SessionPage => {
    const sorted = ordered(list, q);
    const size = Math.min(100, q.size || 50);
    const at = Math.max(1, q.page || 1);
    return { total: list.length, page: at, size, rows: sorted.slice((at - 1) * size, at * size) };
  };
  const ordered = (list: Session[], q: { sort?: SessionSort; dir?: Dir }) => {
    const key: Record<SessionSort, (s: Session) => string> = {
      date: (s) => s.date,
      label: (s) => s.label,
      subject: (s) => s.subjectLabel,
      modality: (s) => s.modality,
      inserted: (s) => s.inserted,
    };
    const byKey = sortedBy(list, (s) => s.id, 1);
    return sortedBy(byKey, key[q.sort || 'date'], q.dir === 'asc' ? 1 : -1);
  };
  const facet = (list: Session[], key: (s: Session) => string): Facet[] => {
    const n = new Map<string, number>();
    for (const s of list) {
      const k = key(s);
      if (k) n.set(k, (n.get(k) || 0) + 1);
    }
    return [...n].map(([value, count]) => ({ value, count })).sort((a, b) => b.count - a.count);
  };
  const hasRest = (r: FindRequest) =>
    !!(
      r.projects?.length ||
      r.from ||
      r.to ||
      r.q ||
      r.accession ||
      r.scan?.length ||
      r.addedSince
    );
  const facets = (list: Session[]) => ({
    modality: facet(list, (s) => s.modality),
    year: facet(list, (s) => (s.date || '').slice(0, 4)),
    project: facet(list, xnatProject),
  });
  const says = (s: Session, q: string) => {
    const t = q.trim().toLowerCase();
    return (
      !t ||
      s.label.toLowerCase().includes(t) ||
      s.subjectLabel.toLowerCase().includes(t) ||
      (s.accession || '').toLowerCase().includes(t)
    );
  };
  const dated = (s: Session, from?: string, to?: string) =>
    (!from || (s.date || '') >= from) && (!to || (!!s.date && s.date <= to));
  const scanned = (id: string, terms: string[], all?: boolean) => {
    const has = (entry: string) =>
      (db.scans[id] || []).some((x) =>
        entry
          .toLowerCase()
          .split(/\s+/)
          .every((w) => x.type.toLowerCase().includes(w)),
      );
    return all ? terms.every(has) : terms.some(has);
  };
  const matches = (r: FindRequest) => (s: Session) =>
    (!r.projects?.length || r.projects.includes(xnatProject(s))) &&
    (!r.modalities?.length || r.modalities.includes(s.modality)) &&
    dated(s, r.from, r.to) &&
    says(s, r.q || '') &&
    (!r.accession ||
      (r.accession === 'present'
        ? !!s.accession
        : r.accession === 'missing'
          ? !s.accession
          : s.accession.includes(r.accession))) &&
    (!r.addedSince || s.inserted >= r.addedSince) &&
    (!r.scan?.length || scanned(s.id, r.scan, r.scanAll));
  const inProject = (pid: string, q: SessionQuery) =>
    sessionsOf(pid).filter(
      (s) =>
        says(s, q.q || '') &&
        (!q.modality?.length || q.modality.includes(s.modality)) &&
        dated(s, q.from, q.to),
    );
  const searches = new Map<string, Session[]>();
  const search = (token: string) => {
    const list = searches.get(token);
    if (!list) throw new ApiError(410, 'This search has expired. Run it again.');
    return list;
  };
  const lists = localLists(
    db.me,
    PEOPLE.map(([username, name]) => ({ username, name })),
    sampleSeed(db),
  );
  const setMember = (pid: string, login: string, role: ProjectRole) => {
    const list = (db.people[pid] = db.people[pid] || []);
    const found = list.find((p) => p.login === login);
    if (found) found.role = role;
    else {
      const asked = (db.requests[pid] || []).find((r) => r.login === login);
      const name = asked?.name || PEOPLE.find(([u]) => u === login)?.[1] || login;
      list.push({ login, name, email: `${login}@example.org`, role, since: iso(new Date()) });
    }
    return wait(null);
  };
  return {
    ...lists,
    mode: 'sample',
    me: () => wait(db.me, 10),
    projects: () =>
      wait(
        shown.map((p) => ({ ...p })),
        60,
      ),
    projectCounts: () => {
      const out: Record<string, ModalityCounts> = {};
      for (const p of db.projects) {
        const c = { MR: 0, CT: 0, PET: 0, other: 0, total: 0 };
        for (const s of db.sessions)
          if (s.project === p.id) {
            if (s.modality === 'MR') c.MR++;
            else if (s.modality === 'CT') c.CT++;
            else if (s.modality === 'PT') c.PET++;
            else c.other++;
            c.total++;
          }
        if (db.closed[p.id]) Object.assign(c, { CT: db.closed[p.id], total: db.closed[p.id] });
        out[p.id] = c;
      }
      return wait(out, 450);
    },
    projectSessions: (pid, q) => {
      const list = inProject(pid, q);
      return wait({ ...page(list, q), facets: facets(list) }, 160);
    },
    projectSessionIds: (pid, q, limit) =>
      wait(
        ordered(inProject(pid, q), q)
          .slice(0, limit)
          .map((s) => s.id),
        120,
      ),
    projectSubjects: (pid, q) => {
      const t = (q.q || '').trim().toLowerCase();
      const rows = subjectsOf(pid)
        .filter((x) => !t || x.label.toLowerCase().includes(t))
        .map((x) => ({
          id: x.id,
          label: x.label,
          sex: x.sex || undefined,
          age: x.age || undefined,
          sessions: x.sessions.length,
          inserted: x.sessions
            .map((id) => byId.get(id)?.inserted || '')
            .sort()
            .pop(),
        }));
      const sorted = sortedBy(
        rows,
        (x) => (q.sort === 'inserted' ? x.inserted || '' : x.label),
        q.dir === 'desc' ? -1 : 1,
      );
      const size = Math.min(100, q.size || 50);
      const at = Math.max(1, q.page || 1);
      return wait(
        { total: rows.length, page: at, size, rows: sorted.slice((at - 1) * size, at * size) },
        140,
      );
    },
    subjectSessions: (pid, sid) =>
      wait(
        sortedBy(
          sessionsOf(pid).filter((s) => s.subjectId === sid),
          (s) => s.date,
          -1,
        ),
        120,
      ),
    lookup: (ids) =>
      wait(
        ids.map((id) => byId.get(id)).filter((s): s is Session => !!s),
        90,
      ),
    session: (id) => wait(byId.get(id) ?? null, 60),
    find: (r) => {
      const ok = matches(r);
      if (!r.modalities?.length && !hasRest(r))
        return Promise.reject(new ApiError(400, 'Choose at least one filter.'));
      const list = all.filter(ok);
      const token = uuid();
      searches.set(token, list);
      const found = facets(list);
      const { modalities, ...rest } = r;
      // As the server does: the modalities a Find could add, counted without its own.
      if (modalities?.length && hasRest(rest))
        found.modality = facets(all.filter(matches(rest))).modality;
      return wait({ token, ...page(list, { ...r, page: 1 }), facets: found }, 300);
    },
    findPage: async (token, at, sort, dir) => {
      const list = search(token);
      return wait(page(list, { page: at, sort, dir }), 120);
    },
    findIds: async (token, limit) =>
      wait(
        search(token)
          .slice(0, limit)
          .map((s) => s.id),
        120,
      ),
    quick: (q) => {
      const t = q.trim().toLowerCase();
      const subjects = new Map<string, { id: string; label: string; project: string }>();
      for (const s of all)
        if (s.subjectLabel.toLowerCase().includes(t) && subjects.size < 10)
          subjects.set(s.project + s.subjectId, {
            id: s.subjectId,
            label: s.subjectLabel,
            project: s.project,
          });
      return wait(
        {
          projects: shown
            .filter((p) => p.id.toLowerCase().includes(t) || p.name.toLowerCase().includes(t))
            .slice(0, 8)
            .map((p) => ({ id: p.id, name: p.name })),
          subjects: [...subjects.values()],
          sessions: all
            .filter(
              (s) =>
                s.label.toLowerCase().includes(t) || (s.accession || '').toLowerCase().includes(t),
            )
            .slice(0, 10),
        },
        180,
      );
    },
    scans: (eid) =>
      wait(
        (db.scans[eid] || []).map((s) => ({
          ...s,
          xsiType: SCAN_TYPES[s.modality] || 'xnat:otherDicomScanData',
        })),
      ),
    scanResources: (eid, sid) => {
      const s = (db.scans[eid] || []).find((x) => x.id === sid);
      if (!s) return wait([]);
      const size = s.size ?? 0;
      const list: Resource[] = [{ label: 'DICOM', format: 'DICOM', count: s.files ?? null, size }];
      if (s.kind !== 'stub' && s.kind !== 'dose')
        list.push({ label: 'SNAPSHOTS', format: 'GIF', count: 2, size: 42e3 });
      if (s.kind === 'mr-brain-t1' || s.kind === 'ct-abd')
        list.push({ label: 'NIFTI', format: 'NIFTI', count: 1, size: size * 0.4 });
      return wait(list, 80);
    },
    dicomHeader: (s, scan) =>
      wait(
        sampleHeader(
          s,
          scan,
          (db.subjects[xnatProject(s)] || []).find((x) => x.id === (s.xnatSubject || s.subjectId)),
        ),
        150,
      ),
    setScanQuality: () => wait(null, 80),
    images: (eid, scan) => {
      const frames = scan.frames || 0;
      if (!sampleHasImages(scan) || !frames) return wait(null, 60);
      const uid = scan.uid || `2.25.${scan.seed || 7}`;
      return wait(
        {
          count: frames,
          image: (i: number) => {
            const v = sliceValues(scan, frames > 1 ? i / (frames - 1) : 0.5, SAMPLE_PIXELS);
            return writeDicom({
              studyUid: `${uid}.0`,
              seriesUid: uid,
              instanceUid: `${uid}.${i + 1}`,
              modality: v.modality,
              instance: i + 1,
              rows: SAMPLE_PIXELS,
              columns: SAMPLE_PIXELS,
              spacing: 1.5,
              z: -i * 1.5,
              center: v.center,
              width: v.width,
              pixels: v.values,
            });
          },
        },
        120,
      );
    },
    extras: (eid) =>
      wait({
        ...(db.extras[eid] || { assessors: [], resources: [] }),
        assessors: [...(db.extras[eid]?.assessors || [])],
      }),
    people: (pid) => wait(db.people[pid] || []),
    requests: (pid) => wait(db.requests[pid] || []),
    setMember,
    removeMember: (pid, login) => {
      db.people[pid] = (db.people[pid] || []).filter((p) => p.login !== login);
      return wait(null);
    },
    requestAccess: (pid, role, note) => {
      const mine = {
        login: db.me.username,
        name: db.me.name,
        email: '',
        asked: role,
        when: iso(new Date()),
        note,
      };
      db.requests[pid] = [...(db.requests[pid] || []).filter((r) => r.login !== mine.login), mine];
      return wait(null);
    },
    answerRequest: async (pid, login, approve, role) => {
      const asked = (db.requests[pid] || []).find((r) => r.login === login);
      if (approve && asked) await setMember(pid, login, role || (asked.asked as ProjectRole));
      db.requests[pid] = (db.requests[pid] || []).filter((r) => r.login !== login);
      return null;
    },
    prearchive: () => wait(db.prearchive),
    incomingReason: (x) => wait(x.message),
    archiveIncoming: () => wait(null, 400),
    deleteIncoming: () => wait(null),
    report: (eid) => wait(db.reports[eid] || null, 260),
    files: (eid) => {
      const groups: FileGroup[] = [];
      const add = (
        kind: string,
        owner: string,
        label: string,
        base: string,
        n: number,
        size: number,
        name: (i: number) => string,
      ) =>
        groups.push({
          key: base,
          kind,
          owner,
          label,
          base,
          size,
          files: Array.from({ length: n }, (_, i) => ({
            name: name(i),
            size: Math.round(size / n),
            path: `${base}/files/${name(i)}`,
          })),
        });
      for (const s of db.scans[eid] || []) {
        const base = `/data/experiments/${eid}/scans/${s.id}/resources`;
        add(
          'scan',
          s.id,
          'DICOM',
          `${base}/DICOM`,
          s.files ?? 0,
          s.size ?? 0,
          (i) => `${s.uid}-${i + 1}.dcm`,
        );
        if (s.kind !== 'stub' && s.kind !== 'dose')
          add(
            'scan',
            s.id,
            'SNAPSHOTS',
            `${base}/SNAPSHOTS`,
            2,
            42e3,
            (i) => `${s.id}_${i ? 'qc' : 'qc_t'}.gif`,
          );
      }
      for (const r of db.extras[eid]?.resources || [])
        add(
          'session',
          '',
          r.label,
          `/data/experiments/${eid}/resources/${r.label}`,
          r.count ?? 0,
          r.size ?? 0,
          (i) => `scan_${i + 1}_qc.gif`,
        );
      const made = new Set<string>();
      for (const r of runs) {
        const cmd = SAMPLE_COMMANDS.find((c) => c.wrapperId === r.wrapperId)!;
        const key = `${r.scan ?? ''}:${r.wrapperId}`;
        if (r.session !== eid || made.has(key) || runStatus(r) !== 'Complete') continue;
        made.add(key);
        const base = `/data/experiments/${eid}${r.scan ? `/scans/${r.scan}` : ''}/resources`;
        if (r.wrapperId === 9)
          add('scan', r.scan!, 'NIFTI', `${base}/NIFTI`, 2, 6e6, (i) =>
            i ? `${r.scan}.json` : `${r.scan}.nii.gz`,
          );
        else
          add(
            r.scan ? 'scan' : 'session',
            r.scan || '',
            cmd.name,
            `${base}/${cmd.name}`,
            1,
            2048,
            () => 'output.txt',
          );
      }
      return wait(groups, 150);
    },
    downloadUrl: () => null,
    text: (path) => {
      const scans = (db.scans[path.split('/')[3]] || []).map((s) => s.id);
      return wait({ text: `$ ls /input/SCANS\n${scans.join('\n')}\n`, tooLarge: false }, 150);
    },
    prepareArchive: () => wait({ id: 'sample', size: 0 }, 900),
    downloadId: () => 'local-' + uuid(),
    createDownload: (plan) => localDownload.create(plan),
    getDownload: (id) => localDownload.get(id),
    listDownloads: () => localDownload.list(),
    updateDownload: (id, patch) => localDownload.update(id, patch),
    recordsZips: () => true,
    archiveUrl: () => null,
    refresh: () => {},
    commands: (project, xsiType) => {
      const scan = /ScanData$/.test(xsiType);
      if (scan && !KNOWN_SCAN_TYPES.has(xsiType))
        return Promise.reject(new ApiError(502, 'XNAT answered 500.'));
      const parents = scan ? [xsiType, 'xnat:imageScanData'] : [xsiType, 'xnat:imageSessionData'];
      return wait(
        SAMPLE_COMMANDS.filter((c) => CONTEXTS[c.wrapperId].some((t) => parents.includes(t))),
        200,
      );
    },
    commandInputs: (project, wrapperId) => {
      const set = defaults[`${project}:${wrapperId}`] || {};
      return wait(
        (SAMPLE_INPUTS[wrapperId] || []).map((i) =>
          i.name in set ? { ...i, default: set[i.name], hasDefault: !!set[i.name] } : i,
        ),
        250,
      );
    },
    saveCommandDefaults: async (project, wrapperId, inputs) => {
      await asOwner(project);
      const key = `${project}:${wrapperId}`;
      defaults[key] = { ...defaults[key], ...inputs };
      return wait({ ok: true }, 200);
    },
    runs: (project) =>
      wait(
        runs
          .filter((r) => db.sessions.find((x) => x.id === r.session)?.project === project)
          .map((r) => ({
            id: r.id,
            session: r.session,
            scan: r.scan ?? null,
            wrapperId: r.wrapperId,
            at: r.killed ?? r.at + Math.min((Date.now() - r.at) / 1000, 24) * 1000,
            status: runStatus(r),
            user: db.me.username,
            launched: r.at,
            launch: r.job,
            commandId: COMMAND_OF[r.wrapperId],
            root: SAMPLE_COMMANDS.find((c) => c.wrapperId === r.wrapperId)!.root,
            image: SAMPLE_COMMANDS.find((c) => c.wrapperId === r.wrapperId)!.image,
          })),
        150,
      ),
    commandWrappers: (commandId) =>
      wait(
        SAMPLE_COMMANDS.filter((c) => COMMAND_OF[c.wrapperId] === commandId).map((c) => ({
          wrapperId: c.wrapperId,
          name: c.name,
          label: c.label,
        })),
      ),
    runDetail: (id) => {
      const r = runs.find((x) => String(x.id) === String(id));
      if (!r) return Promise.reject(new ApiError(404, 'Not found in XNAT.'));
      const status = runStatus(r);
      const cmd = SAMPLE_COMMANDS.find((c) => c.wrapperId === r.wrapperId)!;
      const key = r.session + (r.scan || '');
      const target = `/archive/experiments/${r.session}${r.scan ? `/scans/${r.scan}` : ''}`;
      const step = (s: string, at: number, message = '', by: string | null = null) => ({
        status: s,
        at,
        message,
        by,
      });
      const history = [step('Created', r.at, '', db.me.username)];
      if (Date.now() - r.at >= 4000 && (!r.killed || r.killed - r.at >= 4000))
        history.push(step('Running', r.at + 4000));
      if (r.killed)
        history.push(step('kill', r.killed, '', db.me.username), step('Killed', r.killed + 800));
      else if (status === 'Complete' || status === 'Failed')
        history.push(
          step(
            status,
            r.at + (12 + (key.charCodeAt(key.length - 2) % 10)) * 1000,
            status === 'Failed' ? 'Container exited with code 1' : '',
          ),
        );
      const defaults = Object.fromEntries(
        (SAMPLE_INPUTS[r.wrapperId] || []).map((i) => [i.name, i.default]),
      );
      const output = r.wrapperId === 9 ? 'NIFTI' : cmd.name;
      return wait(
        {
          id: r.id,
          status,
          at: history[history.length - 1].at,
          user: db.me.username,
          image: cmd.image,
          exitCode:
            ({ Complete: '0', Failed: '1', Killed: '137' } as Record<string, string>)[status] ??
            null,
          redacted: false,
          inputs: [
            { name: cmd.root, value: target },
            ...Object.entries({ ...defaults, ...r.inputs }).map(([name, value]) => ({
              name,
              value,
            })),
          ],
          outputs: [
            {
              name: 'output',
              label: output,
              type: 'Resource',
            },
          ],
          history,
        },
        150,
      );
    },
    runLog: (id, file, since) => {
      const r = runs.find((x) => String(x.id) === String(id));
      if (!r) return Promise.reject(new ApiError(404, 'Not found in XNAT.'));
      const lines = runLines(r, file);
      const done = ['Complete', 'Failed', 'Killed'].includes(runStatus(r));
      const from = since && !done ? Number(since) : 0;
      return wait(
        {
          text: lines
            .slice(from)
            .map((l) => l + '\n')
            .join(''),
          since: done ? null : String(lines.length),
          done,
          whole: !since || done,
          tooLarge: false,
        },
        120,
      );
    },
    kill: (_project, id) => {
      const r = runs.find((x) => String(x.id) === String(id));
      if (!r) return Promise.reject(new ApiError(404, 'Not found in XNAT.'));
      if (['Created', 'Running'].includes(runStatus(r))) r.killed = Date.now();
      return wait({ ok: true }, 200);
    },
    launch: (wrapperId, root, targets, inputs) => {
      const job = `bulk-${db.me.username}${Date.now()}`;
      for (const t of targets)
        runs.push({
          id: runs.length + 1,
          ...t,
          wrapperId,
          at: Date.now(),
          inputs: inputs || {},
          job,
        });
      return wait(
        {
          launched: targets.length,
          failed: 0,
          messages: [],
          sessions: [...new Set(targets.map((t) => t.session))],
        },
        500,
      );
    },
    annotated: (eid) => {
      const scans = db.scans[eid] || [];
      const on = scans.find((x) => sampleHasImages(x) && !isRoutine(x));
      if (on) scans.push(segScan(scans, on.id));
    },
    interpret: (q) =>
      wait(
        {
          filter: parseAsk(q, vocabulary(shown, [...new Set(all.map((s) => s.modality))])),
          model: null,
        },
        450,
      ),
    thumb: () => null,
    recent: () => {
      const r = readRecent();
      return r.length ? r : db.recent;
    },
    xnatUrl: () => db.me.xnatUrl,
  };
}

function sampleSeed(db: SampleDb): StoredWorklist | null {
  const ss = db.sessions.filter((s) => s.project === 'NEURO_QA').slice(0, 12);
  if (ss.length < 6) return null;
  const ago = (h: number) => new Date(Date.now() - h * 3600e3).toISOString();
  const me = db.me.username;
  const items = ss.map(
    (s, i): WorklistItem =>
      i < 3
        ? {
            id: s.id,
            state: 'done',
            assignee: 'tnguyen',
            doneBy: 'tnguyen',
            doneAt: ago(20 - i * 2),
            result: {
              verdict: i === 1 ? 'fail' : 'pass',
              scans: {},
              note: i === 1 ? 'Motion on the FLAIR.' : '',
              at: ago(20 - i * 2),
            },
          }
        : {
            id: s.id,
            state: 'todo',
            assignee: i % 2 ? me : 'tnguyen',
            doneBy: null,
            doneAt: null,
            result: null,
          },
  );
  return {
    id: 'sample-shared-qc',
    name: 'Brain MR protocol QA, November',
    kind: 'qc',
    command: null,
    ask: '',
    filter: { ...EMPTY_FILTER, projects: ['NEURO_QA'] },
    createdBy: 'mlin',
    created: ago(30),
    launchedAt: null,
    members: [
      { username: 'mlin', name: 'Mei Lin', role: 'owner' },
      { username: me, name: db.me.name, role: 'reader' },
      { username: 'tnguyen', name: 'Tuan Nguyen', role: 'reader' },
    ],
    items,
    activity: [
      {
        actor: 'tnguyen',
        action: 'done',
        session: ss[2].id,
        detail: { verdict: 'pass' },
        at: ago(16),
      },
      {
        actor: 'tnguyen',
        action: 'done',
        session: ss[1].id,
        detail: { verdict: 'fail' },
        at: ago(18),
      },
      {
        actor: 'tnguyen',
        action: 'done',
        session: ss[0].id,
        detail: { verdict: 'pass' },
        at: ago(20),
      },
      {
        actor: 'mlin',
        action: 'split',
        session: null,
        detail: { items: ss.length, among: [me, 'tnguyen'] },
        at: ago(29),
      },
      {
        actor: 'mlin',
        action: 'created',
        session: null,
        detail: { items: ss.length },
        at: ago(30),
      },
    ],
  };
}
