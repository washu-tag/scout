import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  formatLeft,
  nextPoll,
  openOrder,
  serverView,
  stopsAt,
  UNKNOWN,
  type CodeServer,
} from './status';

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const NOW = new Date(2026, 11, 21, 9, 0).getTime();

function running(leftMs: number, lifetimeMs = 48 * HOUR): CodeServer {
  const stopAt = NOW + leftMs;
  return {
    ...UNKNOWN,
    state: 'running',
    startedAt: new Date(stopAt - lifetimeMs).toISOString(),
    stopAt: new Date(stopAt).toISOString(),
    stopAfter: '48h',
  };
}

describe('serverView', () => {
  it('shows a running server with its time left and no pill', () => {
    const view = serverView(running(31 * HOUR + 12 * MINUTE), NOW);

    assert.equal(view.phase, 'running');
    assert.equal(view.status, 'Running · stops in 31h 12m');
    assert.equal(view.pill, null);
    assert.ok(Math.abs(view.remaining! - 0.65) < 0.001);
  });

  it('shows the pill only once under two hours are left', () => {
    assert.equal(serverView(running(2 * HOUR), NOW).pill, null);

    const view = serverView(running(2 * HOUR - MINUTE), NOW);
    assert.equal(view.phase, 'soon');
    assert.equal(view.pill, '1h 59m');
    assert.equal(view.status, 'Stops in 1h 59m');
  });

  it('shows a server past its stop time as stopping, without asking the service', () => {
    const view = serverView(running(-5 * MINUTE), NOW);

    assert.equal(view.phase, 'stopping');
    assert.equal(view.left, null);
    assert.equal(view.pill, null);
  });

  it('shows a running server without a stop time as plainly running', () => {
    const view = serverView({ ...UNKNOWN, state: 'running' }, NOW);

    assert.equal(view.phase, 'running');
    assert.equal(view.status, 'Running');
    assert.equal(view.left, null);
    assert.equal(view.pill, null);
  });

  it('shows no time for a server that is not running, even with a stop time', () => {
    for (const state of ['stopped', 'starting', 'stopping'] as const) {
      const view = serverView({ ...running(30 * MINUTE), state }, NOW);
      assert.equal(view.phase, state);
      assert.equal(view.left, null);
      assert.equal(view.pill, null);
    }
  });

  it('shows an unknown state as unknown', () => {
    assert.equal(serverView(UNKNOWN, NOW).phase, 'unknown');
  });
});

describe('formatLeft', () => {
  it('rounds up to the minute and switches to days past three', () => {
    assert.equal(formatLeft(30_000), '<1m');
    assert.equal(formatLeft(51 * MINUTE + 1), '52m');
    assert.equal(formatLeft(2 * HOUR), '2h');
    assert.equal(formatLeft(71 * HOUR + 59 * MINUTE), '71h 59m');
    assert.equal(formatLeft(6 * 24 * HOUR + 3 * HOUR), '6d 3h');
  });
});

describe('stopsAt', () => {
  const at = (days: number, hour: number) =>
    new Date(new Date(2026, 11, 21 + days, hour, 0).getTime()).toISOString();

  it('names today, tomorrow, the weekday, then the date', () => {
    assert.match(stopsAt(at(0, 15), NOW, 'en-US')!, /^Stops today at 3:00\sPM$/);
    assert.match(stopsAt(at(1, 9), NOW, 'en-US')!, /^Stops tomorrow at 9:00\sAM$/);
    assert.match(stopsAt(at(4, 15), NOW, 'en-US')!, /^Stops Friday at /);
    assert.match(stopsAt(at(9, 15), NOW, 'en-US')!, /^Stops Dec 30 at /);
    assert.equal(stopsAt(null, NOW), null);
  });
});

describe('nextPoll', () => {
  const following = NOW + MINUTE;

  it('polls only while the server starts or stops, soon after the user acted', () => {
    assert.equal(nextPoll({ ...UNKNOWN, state: 'starting' }, NOW, following), 5_000);
    assert.equal(nextPoll({ ...UNKNOWN, state: 'stopping' }, NOW, following), 5_000);
    assert.equal(nextPoll({ ...UNKNOWN, state: 'stopped' }, NOW, following), null);
    assert.equal(nextPoll(running(MINUTE), NOW, following), null);
  });

  it('stops polling once the follow window has passed, even mid-start', () => {
    assert.equal(nextPoll({ ...UNKNOWN, state: 'starting' }, NOW, NOW), null);
    assert.equal(nextPoll({ ...UNKNOWN, state: 'stopping' }, NOW, 0), null);
  });
});

describe('openOrder', () => {
  it('opens the picked interface first and falls back to VS Code', () => {
    assert.deepEqual(openOrder('terminal'), ['terminal', 'vscode', 'jupyterlab']);
    assert.deepEqual(openOrder('jupyterlab'), ['jupyterlab', 'vscode', 'terminal']);
    assert.deepEqual(openOrder(null), ['vscode', 'jupyterlab', 'terminal']);
    assert.deepEqual(openOrder('rstudio'), ['vscode', 'jupyterlab', 'terminal']);
  });
});
