import { render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Ctx } from './ctx';
import { TextPreview, previewable } from './explorer';
import { ApiError } from './http';
import type { FileText } from './types';

const file = {
  name: 'out.txt',
  size: 120,
  path: '/data/experiments/E1/resources/debug-session/files/out.txt',
};

function show(text: () => Promise<FileText>) {
  const ctx = {
    api: { mode: 'live', text, downloadUrl: (path: string) => '/api/download' + path },
    me: { showDownloads: true },
    toast: () => {},
  } as unknown as Ctx;
  render(<TextPreview ctx={ctx} file={file} onClose={() => {}} />);
  return screen.getByRole('dialog', { name: 'out.txt' });
}

describe('text previews', () => {
  it.each([
    'out.txt',
    'stdout.log',
    'job.OUT',
    'job.err',
    'table.csv',
    'table.tsv',
    'header.json',
    'README.md',
  ])('offer %s', (name) => expect(previewable(name)).toBe(true));

  it.each(['IM1.dcm', 'page.html', 'figure.svg', 'data.xml', 'out.txt.gz', 'brain.nii', 'txt'])(
    'leave out %s',
    (name) => expect(previewable(name)).toBe(false),
  );

  it('show markup in a file as text', async () => {
    const text = '# Heading\n<img src=x onerror="alert(1)"><b>bold</b>\n{"a": 1}\n';
    const dialog = show(async () => ({ text, tooLarge: false }));
    await waitFor(() => expect(dialog.querySelector('pre')).not.toBeNull());
    const pre = dialog.querySelector('pre')!;
    expect(pre.textContent).toBe(text);
    expect(pre.children).toHaveLength(0);
    expect(dialog.querySelector('img, b, h1')).toBeNull();
    expect(within(dialog).getByRole('button', { name: /Copy/ })).toBeEnabled();
    expect(within(dialog).getByRole('link', { name: 'Download out.txt' })).toHaveAttribute(
      'href',
      '/api/download' + file.path,
    );
  });

  it('say a file over the cap is too large, and still offer the download', async () => {
    const dialog = show(async () => ({ text: '', tooLarge: true }));
    expect(await within(dialog).findByText('This file is too large to preview.')).toBeVisible();
    expect(dialog.querySelector('pre')).toBeNull();
    expect(within(dialog).getByRole('button', { name: /Copy/ })).toBeDisabled();
    expect(within(dialog).getByRole('link', { name: 'Download out.txt' })).toBeInTheDocument();
  });

  it("show XNAT's refusal", async () => {
    const dialog = show(async () => {
      throw new ApiError(403, 'XNAT did not allow this request.');
    });
    expect(await within(dialog).findByRole('alert')).toHaveTextContent(
      'XNAT did not allow this request.',
    );
  });
});
