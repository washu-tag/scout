import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Ctx } from './ctx';
import { DicomHeader } from './explorer';
import type { DicomTag, Scan, Session } from './types';

const el = (tag: string, name: string, value: string, vr = 'UI'): DicomTag => ({
  tag,
  vr,
  name,
  value,
});
const sq = (tag: string, name: string, ...items: DicomTag[][]): DicomTag => ({
  ...el(tag, name, '', 'SQ'),
  items,
});

const HEADER: DicomTag[] = [
  el('(0008,0060)', 'Modality', 'CT', 'CS'),
  sq('(0008,1111)', 'ReferencedPerformedProcedureStepSequence'),
  sq(
    '(0008,1140)',
    'ReferencedImageSequence',
    [el('(0008,1155)', 'ReferencedSOPInstanceUID', '1.2.3.1')],
    [el('(0008,1155)', 'ReferencedSOPInstanceUID', '1.2.3.2')],
  ),
  sq('(0040,0275)', 'RequestAttributesSequence', [
    el('(0040,0009)', 'ScheduledProcedureStepID', 'A1', 'SH'),
    sq('(0040,0008)', 'ScheduledProtocolCodeSequence', [
      el('(0008,0100)', 'CodeValue', '71271', 'SH'),
      el('(0008,0104)', 'CodeMeaning', 'Lung screening', 'LO'),
    ]),
  ]),
  sq('(5200,9229)', 'SharedFunctionalGroupsSequence', [
    el('(0028,9110)', 'PixelMeasuresSequence', '', 'SQ'),
  ]),
];

afterEach(() => vi.unstubAllGlobals());

async function show() {
  const ctx = { api: { dicomHeader: async () => HEADER }, toast: () => {} } as unknown as Ctx;
  render(<DicomHeader ctx={ctx} session={{ id: 'E1' } as Session} scan={{ id: '2' } as Scan} />);
  await screen.findByText('Modality');
}

const row = (text: string) => screen.getByText(text).closest('tr')!;
const names = () =>
  [...document.querySelectorAll('tbody tr')].map(
    (tr) => tr.querySelector('td:nth-child(2)')?.textContent || tr.textContent,
  );
const search = (q: string) =>
  fireEvent.change(screen.getByLabelText('Filter the DICOM header'), { target: { value: q } });

describe('the DICOM header', () => {
  it('starts with sequences closed, each showing its item count, and opens one on a click', async () => {
    await show();
    expect(names()).toEqual([
      'Modality',
      'ReferencedPerformedProcedureStepSequence',
      'ReferencedImageSequence',
      'RequestAttributesSequence',
      'SharedFunctionalGroupsSequence',
    ]);
    expect(screen.getByText('5 tags · from one image of this series in XNAT')).toBeVisible();
    expect(row('ReferencedImageSequence')).toHaveTextContent('2 items');
    expect(row('ReferencedPerformedProcedureStepSequence')).toHaveTextContent('Empty');
    expect(
      within(row('ReferencedPerformedProcedureStepSequence')).queryByRole('button'),
    ).toBeNull();

    const open = screen.getByRole('button', { name: 'Show the items in ReferencedImageSequence' });
    expect(open).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(open);
    expect(open).toHaveAttribute('aria-expanded', 'true');
    expect(open).toHaveAccessibleName('Hide the items in ReferencedImageSequence');
    expect(names()).toEqual([
      'Modality',
      'ReferencedPerformedProcedureStepSequence',
      'ReferencedImageSequence',
      'Item 1',
      'ReferencedSOPInstanceUID',
      'Item 2',
      'ReferencedSOPInstanceUID',
      'RequestAttributesSequence',
      'SharedFunctionalGroupsSequence',
    ]);
    expect(screen.getByText('1.2.3.2')).toBeVisible();

    fireEvent.click(row('SharedFunctionalGroupsSequence'));
    expect(row('PixelMeasuresSequence')).toHaveTextContent('Items not listed by XNAT');
    expect(within(row('PixelMeasuresSequence')).queryByRole('button')).toBeNull();

    fireEvent.click(row('ReferencedImageSequence'));
    expect(screen.queryByText('1.2.3.2')).toBeNull();
  });

  it('opens the way to a match two sequences down and hides what does not match', async () => {
    await show();
    search('lung screening');
    expect(names()).toEqual([
      'RequestAttributesSequence',
      'Item 1',
      'ScheduledProtocolCodeSequence',
      'Item 1',
      'CodeMeaning',
    ]);
    expect(screen.getByText('1 of 5 tags · from one image of this series in XNAT')).toBeVisible();
    expect(row('RequestAttributesSequence')).toHaveClass('dh-ctx');
    expect(row('ScheduledProtocolCodeSequence')).toHaveClass('dh-ctx');
    expect(row('Lung screening')).not.toHaveClass('dh-ctx');

    fireEvent.click(screen.getByRole('button', { name: /RequestAttributesSequence/ }));
    expect(names()).toEqual(['RequestAttributesSequence']);

    search('');
    expect(names()).toHaveLength(5);
    expect(screen.getByRole('button', { name: /RequestAttributesSequence/ })).toHaveAttribute(
      'aria-expanded',
      'false',
    );
  });

  it('keeps all of a matching sequence, closed until opened', async () => {
    await show();
    search('referencedimage');
    expect(names()).toEqual(['ReferencedImageSequence']);
    fireEvent.click(row('ReferencedImageSequence'));
    expect(screen.getByText('1.2.3.1')).toBeVisible();
    expect(screen.getByText('1.2.3.2')).toBeVisible();
  });

  it('counts the top-level tags a search shows, not every nested match', async () => {
    await show();
    search('referenced');
    expect(names()).toEqual([
      'ReferencedPerformedProcedureStepSequence',
      'ReferencedImageSequence',
      'Item 1',
      'ReferencedSOPInstanceUID',
      'Item 2',
      'ReferencedSOPInstanceUID',
    ]);
    expect(screen.getByText('2 of 5 tags · from one image of this series in XNAT')).toBeVisible();
  });

  it('copies the matches with their sequences and items, one > per level', async () => {
    const writeText = vi.fn(async () => {});
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    await show();
    search('lung');
    fireEvent.click(screen.getByRole('button', { name: 'Copy the tags shown' }));
    expect(writeText).toHaveBeenCalledWith(
      [
        '(0040,0275)\tRequestAttributesSequence\tSQ\t',
        '>Item 1',
        '>(0040,0008)\tScheduledProtocolCodeSequence\tSQ\t',
        '>>Item 1',
        '>>(0008,0104)\tCodeMeaning\tLO\tLung screening',
      ].join('\n'),
    );
  });
});
