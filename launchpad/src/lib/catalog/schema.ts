import { parseAllDocuments } from 'yaml';
import { SIGN_OUT_VALUES } from '@/lib/signout/recipes';
import { z } from 'zod';
import { DEFAULT_GROUP_ICON, DEFAULT_ICON, ICON_NAMES } from './icons';
import { DEFAULT_TONE, TONE_NAMES } from './tones';
import type { Catalog, Chip, Diagnostic, Group, GroupLayout } from './types';

// The document envelope, shaped like a Kubernetes object: the API group names
// the launchpad specifically, so this schema versions independently of
// anything else Scout publishes, and `kind` carries the type identity. New
// optional fields are additive and stay in their version, except one that
// narrows who sees a chip: an older launchpad ignores an unknown field and
// would show the chip to everyone, but skips a document of an unknown version.
// v1alpha2 adds `users`; v1alpha3 adds `roles`.
export const CATALOG_API_VERSION = 'launchpad.scout.xnat.org/v1alpha1';
export const CATALOG_API_VERSION_V1ALPHA2 = 'launchpad.scout.xnat.org/v1alpha2';
export const CATALOG_API_VERSION_V1ALPHA3 = 'launchpad.scout.xnat.org/v1alpha3';
const CATALOG_API_VERSIONS = [
  CATALOG_API_VERSION,
  CATALOG_API_VERSION_V1ALPHA2,
  CATALOG_API_VERSION_V1ALPHA3,
];
// The oldest version that knows each field narrowing who sees a chip.
const VISIBILITY_FIELDS: [string, string][] = [
  ['users', CATALOG_API_VERSION_V1ALPHA2],
  ['roles', CATALOG_API_VERSION_V1ALPHA3],
];
export const CATALOG_KIND = 'Catalog';

export const TITLE_MAX = 60;
export const DESCRIPTION_MAX = 200;
export const BADGE_MAX = 24;
// How far along an app is, shown as a pill on its chip's top edge. Not a status: that's `badge`.
export const STAGES = ['early-access', 'beta'] as const;
export const ICON_DATA_MAX_CHARS = 16 * 1024;

// Where a chip lands when it names no group. The core catalog defines the
// section; the schema supplies the reference.
const DEFAULT_GROUP = 'more';

// DNS-label shape, shared by ids, group refs, and link subdomains.
export const ID_RE = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const ICON_DATA_RE = /^data:image\/(?:png|jpeg|svg\+xml);base64,[A-Za-z0-9+/]+={0,2}$/;
// Exactly one leading slash: '//host' (and '/\host', which browsers treat
// the same) is protocol-relative — an off-site destination disguised as a
// same-origin path.
const ROOTED_PATH_RE = /^\/(?![/\\])/;

// The structural shape shared by ZodError and the error object zod v4 hands
// to .catch() callbacks.
interface IssueBearer {
  issues: Array<{ message: string }>;
}

type FieldDiag = (field: string, error: IssueBearer) => void;

function firstMessage(error: IssueBearer): string {
  return error.issues[0]?.message ?? 'invalid value';
}

// ---------------------------------------------------------------------------
// Base field schemas: the authoring contract, strict, with no fallbacks.
// The lenient parsing schemas (below) derive from these, the known-key lists
// come from the same tables, and the fallback values are single-sourced — so
// each field and each default is stated exactly once.
// ---------------------------------------------------------------------------

const idSchema = z.string().regex(ID_RE, 'must be a lowercase dns-label-style slug');
const titleSchema = z.string().trim().min(1, 'title is required and must be a non-empty string');
const audienceSchema = z.enum(['user', 'admin']);
const httpUrlSchema = z.url({ protocol: /^https?$/, error: 'must be an absolute http(s) URL' });
const rootedPathSchema = z
  .string()
  .regex(ROOTED_PATH_RE, 'must be a rooted path with a single leading /');

const linkShape = {
  subdomain: idSchema.optional(),
  path: rootedPathSchema.optional(),
  url: httpUrlSchema.optional(),
};

const linkSchema = z
  .object(linkShape)
  .refine(
    (link) => (link.url ? !link.subdomain && !link.path : Boolean(link.subdomain || link.path)),
    'link must be exactly one destination: subdomain (with optional path suffix), path, or url',
  );

const badgeShape = {
  text: z.string().trim().min(1).max(BADGE_MAX),
  tone: z.enum(TONE_NAMES),
};

const chipBase = {
  id: idSchema,
  title: titleSchema,
  description: z.string().trim(),
  icon: z.enum(ICON_NAMES as [string, ...string[]], { error: 'unknown icon name' }),
  iconData: z
    .string()
    .regex(ICON_DATA_RE, 'iconData must be a base64 png/jpeg/svg+xml data URI')
    .max(ICON_DATA_MAX_CHARS, `iconData must be at most ${ICON_DATA_MAX_CHARS} characters`),
  tone: z.enum(TONE_NAMES),
  badge: z.object(badgeShape),
  stage: z.enum(STAGES),
  link: linkSchema,
  newTab: z.boolean(),
  sandbox: z.boolean(),
  crossOriginClipboard: z.boolean(),
  group: idSchema,
  weight: z.number(),
  audience: audienceSchema,
  enabled: z.boolean(),
  users: z.array(z.string().trim().min(1, 'usernames must be non-empty strings').toLowerCase()),
  roles: z.array(z.string().trim().min(1, 'role names must be non-empty strings')),
  signOut: z.enum(SIGN_OUT_VALUES),
};

const groupBase = {
  id: idSchema,
  title: titleSchema,
  description: z.string().trim(),
  icon: z.enum(ICON_NAMES as [string, ...string[]], { error: 'unknown icon name' }),
  weight: z.number(),
  layout: z.enum(['cards', 'carousel', 'rows', 'tiles']),
  maxColumns: z.number().int().min(1).max(4),
  width: z.enum(['full', 'half']),
  audience: audienceSchema,
  railMenu: idSchema,
  railTitle: z.string().trim().min(1).max(BADGE_MAX),
  footerLink: z
    .object({
      text: z.string().trim().min(1).max(TITLE_MAX),
      url: z
        .string()
        .refine(
          (v) => ROOTED_PATH_RE.test(v) || httpUrlSchema.safeParse(v).success,
          'must be an http(s) URL or a rooted path',
        )
        .optional(),
      link: linkSchema.optional(),
    })
    .refine(
      (footer) => !footer.url !== !footer.link,
      'footerLink needs exactly one of url or link',
    ),
};

// Known-key lists for the forward-compatibility warning, derived from the
// field tables so a new field can never be forgotten here.
const CHIP_KEYS = Object.keys(chipBase);
const GROUP_KEYS = Object.keys(groupBase);
const LINK_KEYS = Object.keys(linkShape);
const BADGE_KEYS = Object.keys(badgeShape);

// Fallback values for the lenient parser, in one table so each default is
// stated exactly once (the authoring guide's field tables document these).
const CHIP_FALLBACKS = {
  description: '',
  icon: DEFAULT_ICON,
  tone: DEFAULT_TONE,
  newTab: true,
  sandbox: false,
  crossOriginClipboard: false,
  group: DEFAULT_GROUP,
  weight: 100,
  audience: 'user',
  enabled: true,
} as const;

const BADGE_FALLBACKS = {
  tone: 'slate',
} as const;

const GROUP_FALLBACKS = {
  description: '',
  icon: DEFAULT_GROUP_ICON,
  weight: 100,
  layout: 'cards',
  width: 'full',
  audience: 'user',
} as const;

// ---------------------------------------------------------------------------
// Lenient parsing schemas: presentation fields degrade per-field — omitted →
// default silently, invalid → default with a diagnostic. Identity and
// destination fields have no fallback, and the visibility fields (audience,
// enabled, users, roles) fail closed: their failure rejects the whole chip/group rather
// than defaulting it into view (the graded budget of ADR 0034).
// ---------------------------------------------------------------------------

// Where field-level diagnostics land during a parse. The schemas are built
// once at module load; validateDocument swaps a collector in around each
// synchronous safeParse instead of rebuilding the schema graph per element.
let fieldDiagSink: FieldDiag = () => {};

function parseWithFieldDiags<T extends z.ZodType>(schema: T, raw: unknown, collect: FieldDiag) {
  fieldDiagSink = collect;
  try {
    return schema.safeParse(raw);
  } finally {
    fieldDiagSink = () => {};
  }
}

// Wrap a base field schema so that an omitted value defaults silently and an
// invalid one falls back with a diagnostic. The `as never` satisfies zod's
// NoUndefined parameter types; the fallback itself is type-checked against
// the base schema's output at the call site.
function caught<T extends z.ZodType>(field: string, base: T, fallback: z.output<T>) {
  const value = fallback as never;
  return base.default(value).catch((ctx) => {
    fieldDiagSink(field, ctx.error);
    return value;
  });
}

// Optional field: omitted → undefined silently, invalid → undefined with a
// diagnostic.
function caughtOptional<T extends z.ZodType>(field: string, base: T) {
  return base.optional().catch((ctx) => {
    fieldDiagSink(field, ctx.error);
    return undefined;
  });
}

const badgeSchema = z.object({
  text: badgeShape.text,
  tone: caught('badge.tone', badgeShape.tone, BADGE_FALLBACKS.tone),
});

const chipSchema = z.object({
  id: chipBase.id,
  title: chipBase.title,
  description: caught('description', chipBase.description, CHIP_FALLBACKS.description),
  icon: caught('icon', chipBase.icon, CHIP_FALLBACKS.icon),
  iconData: caughtOptional('iconData', chipBase.iconData),
  tone: caught('tone', chipBase.tone, CHIP_FALLBACKS.tone),
  badge: caughtOptional('badge', badgeSchema),
  stage: caughtOptional('stage', chipBase.stage),
  link: chipBase.link,
  newTab: caught('newTab', chipBase.newTab, CHIP_FALLBACKS.newTab),
  // Fails closed like audience: an invalid value rejects the chip rather than
  // dropping the sandbox.
  sandbox: chipBase.sandbox.default(CHIP_FALLBACKS.sandbox),
  crossOriginClipboard: caught(
    'crossOriginClipboard',
    chipBase.crossOriginClipboard,
    CHIP_FALLBACKS.crossOriginClipboard,
  ),
  group: caught('group', chipBase.group, CHIP_FALLBACKS.group),
  weight: caught('weight', chipBase.weight, CHIP_FALLBACKS.weight),
  // Visibility fails closed: no .catch() here, so an invalid value rejects
  // the chip instead of widening who sees it.
  audience: chipBase.audience.default(CHIP_FALLBACKS.audience),
  enabled: chipBase.enabled.default(CHIP_FALLBACKS.enabled),
  users: chipBase.users.optional(),
  roles: chipBase.roles.optional(),
  // An unknown value drops the field with a diagnostic: the chip stays, without a sign-out frame.
  signOut: caughtOptional('signOut', chipBase.signOut),
});

const groupSchema = z.object({
  id: groupBase.id,
  title: groupBase.title,
  description: caught('description', groupBase.description, GROUP_FALLBACKS.description),
  icon: caught('icon', groupBase.icon, GROUP_FALLBACKS.icon),
  weight: caught('weight', groupBase.weight, GROUP_FALLBACKS.weight),
  layout: caught('layout', groupBase.layout, GROUP_FALLBACKS.layout),
  maxColumns: caughtOptional('maxColumns', groupBase.maxColumns),
  width: caught('width', groupBase.width, GROUP_FALLBACKS.width),
  // Fail closed, as for chips: a definition that cannot state its audience
  // is dropped (member chips still render via their own audience).
  audience: groupBase.audience.default(GROUP_FALLBACKS.audience),
  railMenu: caughtOptional('railMenu', groupBase.railMenu),
  railTitle: caughtOptional('railTitle', groupBase.railTitle),
  footerLink: caughtOptional('footerLink', groupBase.footerLink),
});

// A present-but-empty key (`chips:` with nothing under it) parses from YAML
// as null; treat it as an empty list rather than rejecting the document.
const documentList = z.preprocess((value) => value ?? [], z.array(z.unknown()));

const envelopeSchema = z.object({
  apiVersion: z.string({ error: 'apiVersion is required' }),
  kind: z.string({ error: 'kind is required' }),
  chips: documentList,
  groups: documentList,
});

const ENVELOPE_KEYS = Object.keys(envelopeSchema.shape);

// ---------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function warnUnknownKeys(
  value: unknown,
  known: string[],
  diagnostics: Diagnostic[],
  source: string,
  subject: string,
): void {
  if (!isRecord(value)) return;
  for (const key of Object.keys(value)) {
    if (!known.includes(key)) {
      diagnostics.push({
        source,
        subject,
        message: `unknown field "${key}" ignored (forward compatibility)`,
      });
    }
  }
}

function truncate(
  value: string,
  max: number,
  field: string,
  diagnostics: Diagnostic[],
  source: string,
  subject: string,
): string {
  if (value.length <= max) return value;
  diagnostics.push({
    source,
    subject,
    message: `${field} longer than ${max} characters; truncated`,
  });
  return value.slice(0, max);
}

// Validate one already-parsed catalog document (the YAML text path and the
// chart-templated core document both land here). Never throws: everything
// that goes wrong becomes a diagnostic, and everything valid comes back.
export function validateDocument(input: unknown, source: string, sourceRank = 0): Catalog {
  const diagnostics: Diagnostic[] = [];
  const chips: Chip[] = [];
  const groups: Group[] = [];
  const signOutOnly: NonNullable<Catalog['signOutOnly']> = [];
  // A skipped chip keeps its sign-out frame: a typo in a visibility field must not leave
  // that app signed in after Sign out.
  const keepSignOut = (raw: unknown) => {
    if (!isRecord(raw) || raw.enabled === false || !isRecord(raw.link)) return;
    const label = raw.link.subdomain;
    const signOut = chipBase.signOut.safeParse(raw.signOut);
    if (typeof label === 'string' && ID_RE.test(label) && !raw.link.url && signOut.success) {
      signOutOnly.push({ label, signOut: signOut.data });
    }
  };

  if (!isRecord(input)) {
    diagnostics.push({ source, message: 'document is not a mapping; skipped' });
    return { chips, groups, diagnostics };
  }

  const envelope = envelopeSchema.safeParse(input);
  if (!envelope.success) {
    diagnostics.push({
      source,
      message: `not a catalog document: ${firstMessage(envelope.error)}`,
    });
    return { chips, groups, diagnostics };
  }
  const { apiVersion, kind } = envelope.data;
  if (!CATALOG_API_VERSIONS.includes(apiVersion) || kind !== CATALOG_KIND) {
    diagnostics.push({
      source,
      message:
        `unknown document type "${apiVersion} ${kind}" ` +
        `(expected apiVersion ${CATALOG_API_VERSIONS.join(' or ')}, kind ${CATALOG_KIND}); ` +
        'document skipped',
    });
    return { chips, groups, diagnostics };
  }
  warnUnknownKeys(input, ENVELOPE_KEYS, diagnostics, source, 'document');

  const seenChipIds = new Set<string>();
  envelope.data.chips.forEach((raw, index) => {
    const fallbackSubject = `chips[${index}]`;
    const subject = isRecord(raw) && typeof raw.id === 'string' ? raw.id : fallbackSubject;
    // An older launchpad shows a chip to everyone when it doesn't know the field narrowing it.
    const early = VISIBILITY_FIELDS.find(
      ([field, since]) =>
        isRecord(raw) &&
        field in raw &&
        CATALOG_API_VERSIONS.indexOf(apiVersion) < CATALOG_API_VERSIONS.indexOf(since),
    );
    if (early) {
      keepSignOut(raw);
      diagnostics.push({
        source,
        subject,
        message: `chip skipped: ${early[0]} needs apiVersion ${early[1]} or later`,
      });
      return;
    }
    const fieldDiags: Diagnostic[] = [];
    const result = parseWithFieldDiags(chipSchema, raw, (field, error) =>
      fieldDiags.push({
        source,
        subject,
        message: `invalid ${field} (${firstMessage(error)}); default used`,
      }),
    );
    if (!result.success) {
      keepSignOut(raw);
      diagnostics.push({
        source,
        subject,
        message: `chip skipped: ${result.error.issues
          .map((issue) => `${issue.path.join('.') || 'chip'}: ${issue.message}`)
          .join('; ')}`,
      });
      return;
    }
    diagnostics.push(...fieldDiags);
    if (result.data.signOut && !result.data.link.subdomain) {
      diagnostics.push({ source, subject, message: 'signOut needs link.subdomain; ignored' });
      result.data.signOut = undefined;
    }
    warnUnknownKeys(raw, CHIP_KEYS, diagnostics, source, subject);
    if (isRecord(raw) && isRecord(raw.link)) {
      warnUnknownKeys(raw.link, LINK_KEYS, diagnostics, source, subject);
    }
    if (isRecord(raw) && isRecord(raw.badge)) {
      warnUnknownKeys(raw.badge, BADGE_KEYS, diagnostics, source, subject);
    }
    if (seenChipIds.has(result.data.id)) {
      keepSignOut(raw);
      diagnostics.push({
        source,
        subject,
        message: `duplicate chip id "${result.data.id}" in this document; later chip skipped`,
      });
      return;
    }
    seenChipIds.add(result.data.id);
    chips.push({
      ...result.data,
      title: truncate(result.data.title, TITLE_MAX, 'title', diagnostics, source, subject),
      description: truncate(
        result.data.description,
        DESCRIPTION_MAX,
        'description',
        diagnostics,
        source,
        subject,
      ),
      source,
    });
  });

  const seenGroupIds = new Set<string>();
  envelope.data.groups.forEach((raw, index) => {
    const fallbackSubject = `groups[${index}]`;
    const subject = isRecord(raw) && typeof raw.id === 'string' ? raw.id : fallbackSubject;
    const fieldDiags: Diagnostic[] = [];
    const result = parseWithFieldDiags(groupSchema, raw, (field, error) =>
      fieldDiags.push({
        source,
        subject,
        message: `invalid ${field} (${firstMessage(error)}); default used`,
      }),
    );
    if (!result.success) {
      diagnostics.push({
        source,
        subject,
        message: `group skipped: ${result.error.issues
          .map((issue) => `${issue.path.join('.') || 'group'}: ${issue.message}`)
          .join('; ')}`,
      });
      return;
    }
    diagnostics.push(...fieldDiags);
    warnUnknownKeys(raw, GROUP_KEYS, diagnostics, source, subject);
    if (seenGroupIds.has(result.data.id)) {
      diagnostics.push({
        source,
        subject,
        message: `duplicate group id "${result.data.id}" in this document; later group skipped`,
      });
      return;
    }
    seenGroupIds.add(result.data.id);
    const { maxColumns, ...rest } = result.data;
    groups.push({
      ...rest,
      title: truncate(result.data.title, TITLE_MAX, 'title', diagnostics, source, subject),
      description: truncate(
        result.data.description,
        DESCRIPTION_MAX,
        'description',
        diagnostics,
        source,
        subject,
      ),
      maxColumns: maxColumns ?? defaultColumns(result.data.layout),
      source,
      sourceRank,
    });
  });

  return { chips, groups, diagnostics, signOutOnly };
}

export function defaultColumns(layout: GroupLayout): number {
  switch (layout) {
    case 'cards':
    case 'carousel':
      return 3;
    case 'tiles':
      return 2;
    case 'rows':
      return 1;
  }
}

// Parse the catalog documents in one YAML text — a ConfigMap data key may
// hold several, separated by `---`. Parse errors cost only the document that
// carries them; the eemeli parser collects every error with line/column
// positions so the diagnostic can say where.
export function parseCatalogText(text: string, source: string, sourceRank = 0): Catalog {
  const documents = parseAllDocuments(text, { prettyErrors: true });
  const catalog: Catalog = { chips: [], groups: [], diagnostics: [] };
  documents.forEach((doc, index) => {
    const docSource = documents.length > 1 ? `${source} (document ${index + 1})` : source;
    if (doc.errors.length > 0) {
      catalog.diagnostics.push(
        ...doc.errors.map((err) => ({
          source: docSource,
          message: `YAML parse error: ${err.message.split('\n')[0]}${
            err.linePos ? ` (line ${err.linePos[0].line}, col ${err.linePos[0].col})` : ''
          }`,
        })),
      );
      return;
    }
    const value = doc.toJS();
    if (value === null || value === undefined) return;
    const parsed = validateDocument(value, docSource, sourceRank);
    catalog.chips.push(...parsed.chips);
    catalog.signOutOnly = [...(catalog.signOutOnly ?? []), ...(parsed.signOutOnly ?? [])];
    catalog.groups.push(...parsed.groups);
    catalog.diagnostics.push(...parsed.diagnostics);
  });
  return catalog;
}
