import { describe, expect, it } from 'vitest';
import { ApiError, endedSession, errorText } from './http';

describe('a session that ended', () => {
  it("is the app's own 440 or Scout's 401 at the ingress", () => {
    expect(endedSession(440)).toBe(true);
    expect(endedSession(401)).toBe(true);
    expect(endedSession(403)).toBe(false);
    expect(endedSession(404)).toBe(false);
  });
});

describe('an error message', () => {
  it("is an error's message, or what was thrown", () => {
    expect(errorText(new ApiError(409, 'Taken.'))).toBe('Taken.');
    expect(errorText('Refused')).toBe('Refused');
  });
});
