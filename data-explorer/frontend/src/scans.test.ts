import { describe, expect, it } from 'vitest';
import { isMr, isRoutine, modalities } from './scans';

const scan = (name: string, modality = 'CT') => ({ type: name, desc: name, modality });

describe('routine scans', () => {
  it.each([
    'Topogram 0.6 T20f',
    'Surview',
    'Scanogram',
    'Survey',
    'SURVEY_MST',
    '3-Plane Loc',
    '3Pl Loc SSFSE',
    'Tri-Pilot',
    'AAHead_Scout_64ch-head-coil',
    'Localizer',
    'Localiser',
    'Dose Report',
    'Patient Protocol',
    'Screen Save',
  ])('include %s', (name) => expect(isRoutine(scan(name))).toBe(true));

  it.each([
    'CT CHEST LOW DOSE',
    'CTAC LOW DOSE',
    'Blocked AX',
    'Local field map',
    'T1 MPRAGE SAG 1MM',
    'AXIAL CHEST 1.25MM',
  ])('leave out %s', (name) => expect(isRoutine(scan(name))).toBe(false));

  it('include any scan without images, whatever its name', () => {
    expect(isRoutine(scan('Key Images', 'KO'))).toBe(true);
    expect(isRoutine(scan('PhoenixZIPReport', 'SR'))).toBe(true);
  });
});

describe('MR sessions', () => {
  it('go by their XNAT type, PET/MR included', () => {
    expect(isMr({ xsiType: 'xnat:mrSessionData', modality: '' })).toBe(true);
    expect(isMr({ xsiType: 'xnat:petmrSessionData', modality: 'PT' })).toBe(true);
    expect(isMr({ xsiType: 'xnat:ctSessionData', modality: 'MR' })).toBe(false);
  });

  it('go by modality only when XNAT gave no type', () => {
    expect(isMr({ xsiType: '', modality: 'PT\\MR' })).toBe(true);
    expect(isMr({ xsiType: '', modality: 'MRA' })).toBe(false);
  });

  it('split a list of modalities', () => expect(modalities('PT\\CT')).toEqual(['PT', 'CT']));
});
