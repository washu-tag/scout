/* A project's commands, for its owners: what each runs on, when it last ran there, and the
 project's defaults for its inputs, as XNAT keeps them. */
import { useMemo, useState } from 'react';
import type { Ctx } from './ctx';
import { typesInWords } from './format';
import { errorText } from './http';
import {
  ILLEGAL,
  InputField,
  SAMPLED,
  SCAN_ID,
  offeredKey,
  typeCheck,
  useCommands,
  useRecent,
  type Offered,
} from './process';
import { shortTime } from './runview';
import type { InputValues, Project } from './types';
import { Failed, Icon, Loading, Notice, useLoad } from './ui';

/** The commands XNAT offers on a project's latest sessions: what each runs on, when it last ran
 there, and the project's defaults for its inputs. */
export function ProcessingTab({ ctx, project }: { ctx: Ctx; project: Project }) {
  const page = useLoad(
    () =>
      ctx.api.projectSessions(project.id, { sort: 'date', dir: 'desc', page: 1, size: SAMPLED }),
    [project.id],
  );
  const sessions = useMemo(() => page.data?.rows || [], [page.data]);
  const offered = useCommands(ctx, sessions, !!page.data);
  const recent = useRecent(ctx, project.id);
  const [open, setOpen] = useState<string | null>(null);
  const list = offered.data || [];
  const picked = list.find((c) => offeredKey(c) === open) || null;
  const commandIds = [...new Set(list.map((c) => c.commandId).filter((x) => x != null))];
  const wrappers = useLoad(
    () => Promise.all(commandIds.map((id) => ctx.api.commandWrappers(id!).catch(() => []))),
    [commandIds.join()],
    { keep: true },
  );
  const runsOn = (c: Offered) =>
    typesInWords(wrappers.data?.flat().find((w) => w.wrapperId === c.wrapperId)?.contexts || []) ||
    (c.level === 'scan' ? 'Each scan' : 'Each session');
  const error = page.error || offered.error;
  return (
    <div className="wrap" style={{ gap: '16px' }}>
      {error && <Failed error={error} />}
      {!error && !offered.data && <Loading what="commands" />}
      {!error &&
        offered.data &&
        (list.length ? (
          <div className="tbl">
            <table>
              <thead>
                <tr>
                  <th>Command</th>
                  <th>Runs on</th>
                  <th>Last run</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {list.map((c) => (
                  <tr key={offeredKey(c)} className={open === offeredKey(c) ? 'sel' : undefined}>
                    <td>
                      <b>{c.label}</b>
                      {c.description && <span className="row-l2 cmd-about">{c.description}</span>}
                    </td>
                    <td>{runsOn(c)}</td>
                    <td className="num">
                      {recent.get(c.wrapperId) ? shortTime(recent.get(c.wrapperId)!) : '—'}
                    </td>
                    <td style={{ textAlign: 'right' }}>
                      <button
                        className="btn sm"
                        aria-expanded={open === offeredKey(c)}
                        onClick={() => setOpen(open === offeredKey(c) ? null : offeredKey(c))}
                      >
                        Defaults
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="panel empty">
            <Icon name="orchestrator" />
            <span>No commands for this project's sessions.</span>
          </div>
        ))}
      {picked && (
        <Defaults
          key={offeredKey(picked)}
          ctx={ctx}
          project={project}
          command={picked}
          onClose={() => setOpen(null)}
        />
      )}
    </div>
  );
}

/** A project's defaults for one command's inputs, read for one of its sessions. */
function Defaults({
  ctx,
  project,
  command,
  onClose,
}: {
  ctx: Ctx;
  project: Project;
  command: Offered;
  onClose: () => void;
}) {
  const [values, setValues] = useState<InputValues>({});
  const [busy, setBusy] = useState(false);
  const [rev, setRev] = useState(0);
  const fits = useMemo(() => typeCheck(ctx.api, command.wrapperId), [ctx.api, command.wrapperId]);
  const got = useLoad(async () => {
    let scan: string | undefined;
    if (command.level === 'scan') {
      for (const x of (await ctx.api.scans(command.sample)).filter((s) => SCAN_ID.test(s.id)))
        if (await fits(project.id, x)) {
          scan = x.id;
          break;
        }
    }
    return ctx.api.commandInputs(project.id, command.wrapperId, command.root, command.sample, scan);
  }, [project.id, command.wrapperId, command.root, command.sample, rev]);
  const inputs = (got.data || []).filter((i) => i.type !== 'other' && i.type !== 'password');
  const changed = Object.fromEntries(
    inputs
      .filter((i) => values[i.name] !== undefined && values[i.name] !== i.default)
      .map((i) => [i.name, values[i.name]]),
  );
  const unsafe = inputs.filter((i) => ILLEGAL.some((s) => (values[i.name] || '').includes(s)));
  const save = async () => {
    setBusy(true);
    try {
      await ctx.api.saveCommandDefaults(project.id, command.wrapperId, changed);
      ctx.toast('Saved.');
      setValues({});
      setRev((n) => n + 1);
    } catch (e) {
      ctx.toast(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="panel task-panel" aria-label={`${command.label} defaults`}>
      <div className="p-row">
        <h3 style={{ margin: 0 }}>{command.label}</h3>
        <span className="muted" style={{ fontSize: '13px' }}>
          Defaults for this project
        </span>
      </div>
      {got.loading && <Loading what="inputs" />}
      {got.error && <Failed error={got.error} />}
      {got.data && !inputs.length && (
        <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
          No inputs to set.
        </p>
      )}
      {inputs.length > 0 && (
        <div className="inputs">
          {inputs.map((i) => (
            <InputField
              key={i.name}
              input={i}
              value={values[i.name] ?? i.default}
              disabled={busy}
              onChange={(v) => setValues((s) => ({ ...s, [i.name]: v }))}
            />
          ))}
        </div>
      )}
      {unsafe.map((i) => (
        <Notice key={i.name} kind="warning" compact>
          {`${i.label} can't hold ; && || \` or (.`}
        </Notice>
      ))}
      <span className="actions" style={{ justifyContent: 'flex-end' }}>
        <button className="btn" onClick={onClose}>
          Close
        </button>
        <button
          className="btn primary"
          disabled={busy || !Object.keys(changed).length || unsafe.length > 0}
          onClick={save}
        >
          Save
        </button>
      </span>
    </section>
  );
}
