import { GenIcon, type IconType } from 'react-icons';
import {
  HiChartBar,
  HiClipboardCheck,
  HiCog,
  HiCube,
  HiOutlineAcademicCap,
  HiOutlineArchive,
  HiOutlineBeaker,
  HiOutlineBell,
  HiOutlineBookOpen,
  HiOutlineCalendar,
  HiOutlineChartBar,
  HiOutlineChat,
  HiOutlineClock,
  HiOutlineCloud,
  HiOutlineCollection,
  HiOutlineDatabase,
  HiOutlineDocumentText,
  HiOutlineDownload,
  HiOutlineExternalLink,
  HiOutlineEye,
  HiOutlineFilm,
  HiOutlineFolder,
  HiOutlineGlobe,
  HiOutlineHeart,
  HiOutlineKey,
  HiOutlineLightningBolt,
  HiOutlineLink,
  HiOutlineMail,
  HiOutlinePhotograph,
  HiOutlinePuzzle,
  HiOutlineSearch,
  HiOutlineServer,
  HiOutlineShieldCheck,
  HiOutlineTable,
  HiOutlineTerminal,
  HiOutlineUpload,
  HiOutlineViewGrid,
  HiSparkles,
  HiUserGroup,
} from 'react-icons/hi';
import {
  SiDocker,
  SiGithub,
  SiGrafana,
  SiJupyter,
  SiKubernetes,
  SiMinio,
  SiPostgresql,
  SiPython,
  SiTemporal,
} from 'react-icons/si';

// Data Explorer's own mark, drawn like the Heroicons outlines around it.
const ImagingIcon = GenIcon({
  tag: 'svg',
  attr: { fill: 'none', viewBox: '0 0 24 24', strokeWidth: '2', stroke: 'currentColor' },
  child: [
    {
      tag: 'path',
      attr: {
        strokeLinecap: 'round',
        strokeLinejoin: 'round',
        d: 'M3 5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM8 8a4 6 0 0 0 8 0M7 13c1 4 9 4 10 0M12 7v10',
      },
      child: [],
    },
  ],
});

// The curated icon registry (ADR 0034). Deliberately a hand-written map: a
// dynamic lookup over whole react-icons sets would defeat tree-shaking and put
// megabytes of icon modules in the bundle. Chip authors needing a logo this
// registry lacks embed it as an `iconData` data URI instead.
export const ICONS: Record<string, IconType> = {
  // Generic (Heroicons)
  'academic-cap': HiOutlineAcademicCap,
  app: HiOutlineViewGrid,
  archive: HiOutlineArchive,
  beaker: HiOutlineBeaker,
  bell: HiOutlineBell,
  'book-open': HiOutlineBookOpen,
  calendar: HiOutlineCalendar,
  chart: HiChartBar,
  'chart-bar': HiOutlineChartBar,
  chat: HiOutlineChat,
  'clipboard-check': HiClipboardCheck,
  clock: HiOutlineClock,
  cloud: HiOutlineCloud,
  cog: HiCog,
  collection: HiOutlineCollection,
  cube: HiCube,
  database: HiOutlineDatabase,
  'document-text': HiOutlineDocumentText,
  download: HiOutlineDownload,
  'external-link': HiOutlineExternalLink,
  eye: HiOutlineEye,
  film: HiOutlineFilm,
  folder: HiOutlineFolder,
  globe: HiOutlineGlobe,
  heart: HiOutlineHeart,
  imaging: ImagingIcon,
  key: HiOutlineKey,
  'lightning-bolt': HiOutlineLightningBolt,
  link: HiOutlineLink,
  mail: HiOutlineMail,
  photograph: HiOutlinePhotograph,
  puzzle: HiOutlinePuzzle,
  search: HiOutlineSearch,
  server: HiOutlineServer,
  'shield-check': HiOutlineShieldCheck,
  sparkles: HiSparkles,
  table: HiOutlineTable,
  terminal: HiOutlineTerminal,
  upload: HiOutlineUpload,
  'user-group': HiUserGroup,
  // Brand marks (Simple Icons)
  docker: SiDocker,
  github: SiGithub,
  grafana: SiGrafana,
  jupyter: SiJupyter,
  kubernetes: SiKubernetes,
  minio: SiMinio,
  postgresql: SiPostgresql,
  python: SiPython,
  temporal: SiTemporal,
};

export const ICON_NAMES = Object.keys(ICONS).sort();

export const DEFAULT_ICON = 'app';
export const DEFAULT_GROUP_ICON = 'folder';
