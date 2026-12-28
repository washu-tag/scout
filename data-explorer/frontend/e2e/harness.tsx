import { createRoot } from 'react-dom/client';
import type { Ctx } from '../src/ctx';
import type { Scan, Session } from '../src/types';
import { ImageViewer } from '../src/viewer';
import '../ui/base.css';
import '../src/style.css';

const name = new URLSearchParams(location.search).get('fixture') ?? '';
const ctx = {
  api: { images: async () => ({ urls: [`/${name}.dcm`] }), snapshot: () => null },
} as unknown as Ctx;
const session = { id: 'E1', label: 'Synthetic', modality: 'OT' } as Session;
const scan = { id: name, desc: name, type: name, modality: 'OT' } as Scan;

createRoot(document.getElementById('root')!).render(
  <div className="stage-col">
    <ImageViewer ctx={ctx} session={session} scan={scan} />
  </div>,
);
