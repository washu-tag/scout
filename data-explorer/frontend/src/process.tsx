/* XNAT Container Service runs: what a status means, the inputs a command takes, and launching it.
 Every call goes to XNAT as the signed-in user, so XNAT decides what they may see and run. */
import { useState } from 'react';
import type { Ctx } from './ctx';
import { fmt } from './format';
import { xnatProject } from './inactive';
import type { CommandInput, InputValues, Launched, Session, Tone, WorklistCommand } from './types';
import { Failed, Icon, Loading, Modal, useLoad } from './ui';

export type RunPhase = 'none' | 'final' | 'live';
// Container Service's statuses. One it doesn't list here shows as XNAT gave it and counts as over,
// so the page never waits on it.
export const RUN = (status: string | null | undefined): [string, Tone, RunPhase] =>
  !status
    ? ['Not run', 'slate', 'none']
    : /^complete/i.test(status)
      ? ['Complete', 'emerald', 'final']
      : /^(?:failed|killed|died|error)/i.test(status)
        ? ['Failed', 'rose', 'final']
        : /^(?:running|finalizing)/i.test(status)
          ? ['Running', 'indigo', 'live']
          : /^(?:created|pending|waiting|queued|staging)/i.test(status)
            ? ['Queued', 'indigo', 'live']
            : [status, 'slate', 'final'];
export const when = (at: number | string | null | undefined) =>
  at == null
    ? ''
    : new Date(typeof at === 'number' ? at : String(at).replace(' ', 'T')).toISOString();
const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

// Container Service refuses a value holding any of these.
const ILLEGAL = [';', '&&', '||', '`', '('];
const settable = (i: CommandInput) => i.type !== 'password' && i.type !== 'other';

/** Why these values can't be launched, in words; none when they can. */
export function blockers(inputs: CommandInput[], value: (i: CommandInput) => string): string[] {
  const out: string[] = [];
  for (const i of inputs) {
    const v = value(i);
    if (i.type === 'other') {
      if (i.required && !i.hasDefault)
        out.push(`Data Explorer can't set ${i.label}. Launch this command from XNAT.`);
    } else if (i.required && !v && !(i.type === 'password' && i.hasDefault))
      out.push(`${i.label} needs a value.`);
    else if (ILLEGAL.some((s) => v.includes(s)))
      out.push(`${i.label} can't hold ; && || \` or (. XNAT refuses them.`);
  }
  return out;
}

function InputField({
  input,
  value,
  disabled,
  onChange,
}: {
  input: CommandInput;
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const id = `inp-${input.name}`;
  const label = (
    <>
      <b>{input.label}</b>
      {input.required && <span className="muted"> · Required</span>}
    </>
  );
  const about = input.description && <span className="inp-about">{input.description}</span>;
  if (input.type === 'boolean')
    return (
      <div className="inp">
        <label className="inp-bool" htmlFor={id}>
          <input
            id={id}
            type="checkbox"
            className="check"
            checked={value === 'true'}
            disabled={disabled}
            onChange={(ev) => onChange(ev.target.checked ? 'true' : 'false')}
          />
          <span>{label}</span>
        </label>
        {about}
      </div>
    );
  if (input.type === 'select-many') {
    let picked: string[] = [];
    try {
      const v: unknown = JSON.parse(value || '[]');
      if (Array.isArray(v)) picked = v.map(String);
    } catch {
      picked = value ? [value] : [];
    }
    return (
      <fieldset className="inp">
        <legend>{label}</legend>
        {input.options.map((o) => (
          <label key={o} className="inp-bool">
            <input
              type="checkbox"
              className="check"
              checked={picked.includes(o)}
              disabled={disabled}
              onChange={(ev) =>
                onChange(
                  JSON.stringify(
                    ev.target.checked ? [...picked, o] : picked.filter((x) => x !== o),
                  ),
                )
              }
            />
            <span>{o}</span>
          </label>
        ))}
        {about}
      </fieldset>
    );
  }
  return (
    <div className="inp">
      <label htmlFor={id}>{label}</label>
      {input.type === 'select-one' ? (
        <select
          id={id}
          className="select"
          value={value}
          disabled={disabled}
          onChange={(ev) => onChange(ev.target.value)}
        >
          {(!input.required || !value) && <option value="">—</option>}
          {[...new Set([...input.options, ...(value ? [value] : [])])].map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </select>
      ) : input.type === 'other' ? (
        <span className="muted" style={{ fontSize: '13px' }}>
          Data Explorer can't set this input. XNAT uses its default.
        </span>
      ) : (
        <div className="field">
          <input
            id={id}
            type={input.type === 'password' ? 'password' : 'text'}
            autoComplete="off"
            value={value}
            disabled={disabled}
            placeholder={input.type === 'password' && input.hasDefault ? 'As set in XNAT' : ''}
            onChange={(ev) => onChange(ev.target.value)}
          />
        </div>
      )}
      {about}
    </div>
  );
}

/** Launches a command on sessions, after showing the inputs it takes for the first of them. The
 values that differ from the defaults are sent with every run; with ``onSave`` they are also kept
 for the next launch. A password is sent once and never kept. */
export function LaunchDialog({
  ctx,
  command,
  sessions,
  what,
  canEdit,
  onSave,
  onLaunched,
  onClose,
}: {
  ctx: Ctx;
  command: WorklistCommand;
  sessions: Session[];
  /** What this launch is, as a sentence. */
  what: string;
  /** May change the inputs; otherwise only a password can be typed. */
  canEdit: boolean;
  onSave?: (inputs: InputValues) => Promise<unknown>;
  onLaunched: (r: Launched) => void;
  onClose: () => void;
}) {
  const sample = sessions[0];
  const project = sample ? xnatProject(sample) : '';
  const got = useLoad(
    () =>
      sample
        ? ctx.api.commandInputs(project, command.wrapperId, command.root, sample.id)
        : Promise.resolve([]),
    [project, command.wrapperId, command.root, sample?.id],
  );
  const [values, setValues] = useState<InputValues>(() => ({ ...command.inputs }));
  const [secrets, setSecrets] = useState<InputValues>({});
  const [busy, setBusy] = useState(false);
  const inputs = got.data || [];
  const shown = (i: CommandInput) =>
    i.type === 'password' ? (secrets[i.name] ?? '') : (values[i.name] ?? i.default);
  const problems = got.data ? blockers(inputs, shown) : [];
  const several = new Set(sessions.map(xnatProject)).size > 1;
  const pname = ctx.projects.find((p) => p.id === project)?.name ?? project;
  const launch = async () => {
    const overrides: InputValues = {};
    for (const i of inputs.filter(settable))
      if (values[i.name] !== undefined && values[i.name] !== i.default)
        overrides[i.name] = values[i.name];
    const typed = Object.fromEntries(Object.entries(secrets).filter(([, v]) => v));
    const kept = command.inputs || {};
    const changed =
      Object.keys(overrides).length !== Object.keys(kept).length ||
      Object.entries(overrides).some(([k, v]) => kept[k] !== v);
    setBusy(true);
    try {
      if (canEdit && onSave && changed && !(await onSave(overrides))) {
        setBusy(false);
        return;
      }
      onLaunched(
        await ctx.api.launch(
          command.wrapperId,
          command.root,
          sessions.map((s) => s.id),
          { ...overrides, ...typed },
        ),
      );
    } catch (e) {
      ctx.toast(errorText(e));
      setBusy(false);
    }
  };
  const field = (i: CommandInput) => (
    <InputField
      key={i.name}
      input={i}
      value={shown(i)}
      disabled={busy || (!canEdit && i.type !== 'password')}
      onChange={(v) =>
        i.type === 'password'
          ? setSecrets((s) => ({ ...s, [i.name]: v }))
          : setValues((s) => ({ ...s, [i.name]: v }))
      }
    />
  );
  const basic = inputs.filter((i) => !i.advanced);
  const advanced = inputs.filter((i) => i.advanced);
  return (
    <Modal
      title={`Run ${command.label}`}
      wide
      onClose={onClose}
      foot={
        <>
          <span className="muted" style={{ fontSize: '13px' }}>
            {!canEdit
              ? "The worklist's owners set its inputs."
              : onSave
                ? 'Inputs you change are kept on the worklist for the next launch. A password never is.'
                : ''}
          </span>
          <span className="actions">
            <button className="btn" onClick={onClose}>
              Cancel
            </button>
            <button
              className="btn primary"
              disabled={busy || !got.data || problems.length > 0 || !sessions.length}
              onClick={launch}
            >
              {busy ? 'Launching…' : `Launch on ${fmt.plural(sessions.length, 'session')}`}
            </button>
          </span>
        </>
      }
    >
      <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
        {what}
        {' Each run creates output in XNAT.'}
        {several &&
          ` Defaults shown are ${pname}'s. Inputs left as they are use each project's own.`}
      </p>
      <div>
        <span className="label">Inputs</span>
        {got.loading && <Loading what="the command's inputs" />}
        {got.error && <Failed error={got.error} />}
        {got.data && !inputs.length && (
          <p className="muted" style={{ margin: 0, fontSize: '13.5px' }}>
            This command has no inputs to set.
          </p>
        )}
        {inputs.length > 0 && (
          <div className="inputs">
            {basic.map(field)}
            {advanced.length > 0 && (
              <details>
                <summary>
                  {'More inputs '}
                  <span className="muted num">{advanced.length}</span>
                </summary>
                <div className="inputs">{advanced.map(field)}</div>
              </details>
            )}
          </div>
        )}
      </div>
      {problems.map((p) => (
        <div key={p} className="note t-amber">
          <Icon name="alert" />
          {p}
        </div>
      ))}
    </Modal>
  );
}
