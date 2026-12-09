import { describe, expect, it } from 'vitest';
import { endedSession } from './http';

describe('a session that ended', () => {
  it("is the app's own 440 or Scout's 401 at the ingress", () => {
    expect(endedSession(440)).toBe(true);
    expect(endedSession(401)).toBe(true);
    expect(endedSession(403)).toBe(false);
    expect(endedSession(404)).toBe(false);
  });
});
