import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { WORKSTATION_FOCUS_MS, openWorkstation, workstationHref } from './explorer';
import type { Scan, Session } from './types';

describe('opening XNAT Workstation', () => {
  const session = { id: 'XNAT_E10161', project: 'Dan_Sample_1' } as Session;
  const ctx = (mode: string) =>
    ({ api: { mode, xnatUrl: () => 'https://xnat.demo.tag.rcif.io' } }) as unknown as Ctx;

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  function clickedTargets() {
    const targets: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      targets.push(this.target);
    });
    return targets;
  }

  it('opens the link in the top window and skips the instructions when the app takes focus', () => {
    vi.useFakeTimers();
    const targets = clickedTargets();
    const show = vi.fn();
    openWorkstation(ctx('live'), session, undefined, show);
    window.dispatchEvent(new Event('blur'));
    vi.advanceTimersByTime(WORKSTATION_FOCUS_MS);
    expect(targets).toEqual(['_top']);
    expect(show).not.toHaveBeenCalled();
  });

  it('shows the instructions when nothing takes focus', () => {
    vi.useFakeTimers();
    clickedTargets();
    const show = vi.fn();
    openWorkstation(ctx('live'), session, undefined, show);
    vi.advanceTimersByTime(WORKSTATION_FOCUS_MS - 1);
    expect(show).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(show).toHaveBeenCalledOnce();
  });

  it('shows the instructions straight away in sample mode', () => {
    const targets = clickedTargets();
    const show = vi.fn();
    openWorkstation(ctx('sample'), session, undefined, show);
    expect(targets).toEqual([]);
    expect(show).toHaveBeenCalledOnce();
  });
});

describe('the XNAT Workstation link', () => {
  it('names the XNAT, project, session and scan', () => {
    const ctx = { api: { xnatUrl: () => 'https://xnat.demo.tag.rcif.io' } } as unknown as Ctx;
    const session = { id: 'XNAT_E10161', project: 'Dan_Sample_1' } as Session;
    const url = new URL(workstationHref(ctx, session, { id: '2' } as Scan));
    expect(url.protocol).toBe('xnat-workstation:');
    expect(url.hostname).toBe('open');
    expect(Object.fromEntries(url.searchParams)).toEqual({
      server: 'https://xnat.demo.tag.rcif.io',
      project: 'Dan_Sample_1',
      session: 'XNAT_E10161',
      scan: '2',
    });
    expect(new URL(workstationHref(ctx, session)).searchParams.has('scan')).toBe(false);
  });
});
