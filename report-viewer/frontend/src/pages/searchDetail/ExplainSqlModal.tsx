import { useMemo, useState, type CSSProperties, type ReactNode } from 'react';
import type { HLJSApi } from 'highlight.js';
import sqlLang from 'highlight.js/lib/languages/sql';
import { createLowlight } from 'lowlight';
import type { FilterState } from '../../api/client';
import { Modal } from '../../Modal';
import { CheckIcon, CopyIcon } from './icons';
import { MatchStats } from './MatchStats';
import { hasEvidence } from './evidenceStats';
import './sqlTheme.css';

const TRINO_FUNCTIONS = [
  'regexp_like',
  'regexp_extract',
  'array_join',
  'any_match',
  'all_match',
  'none_match',
  'transform',
  'filter',
  'reduce',
  'element_at',
  'cardinality',
  'contains',
  'split',
  'strpos',
  'date_trunc',
  'date_diff',
  'count_if',
  'flatten',
];

function trinoSql(hljs: HLJSApi) {
  const lang = sqlLang(hljs);
  lang.contains.unshift({
    match: hljs.regex.concat(/\b/, hljs.regex.either(...TRINO_FUNCTIONS), /\s*\(/),
    keywords: { built_in: TRINO_FUNCTIONS },
    relevance: 0,
  });
  return lang;
}

const lowlight = createLowlight({ sql: trinoSql });

type HighlightNode = ReturnType<typeof lowlight.highlight>['children'][number];

function renderHighlight(nodes: HighlightNode[]): ReactNode[] {
  return nodes.map((node, i) => {
    if (node.type === 'text') return node.value;
    if (node.type !== 'element') return null;
    const className = node.properties.className;
    return (
      <span key={i} className={Array.isArray(className) ? className.join(' ') : undefined}>
        {renderHighlight(node.children)}
      </span>
    );
  });
}

const NOTE_STYLE: CSSProperties = {
  margin: '0 0 1rem',
  padding: '0.5rem 0.7rem',
  background: 'var(--rv-accent-soft)',
  borderLeft: '3px solid var(--rv-accent)',
  borderRadius: 3,
  color: 'var(--rv-fg)',
  fontSize: '0.78rem',
  lineHeight: 1.45,
};

export function ExplainSqlModal(props: {
  explanation: string;
  sql: string;
  executedSql?: string;
  rows: Record<string, unknown>[];
  /** Set when the search was cut off at the row cap and sets no order. */
  keptRows?: number;
  onFilter?: (patch: Partial<FilterState>) => void;
  onClose: () => void;
}) {
  const showStats = hasEvidence(props.rows);
  // Gate on the SQL: match_terms is a model-supplied hint it can omit.
  const matchesText = /REGEXP_LIKE/i.test(props.sql);
  const [copied, setCopied] = useState('');
  const copy = (label: string, text: string) => () => {
    if (!text) return;
    // execCommand is deprecated but unavoidable: navigator.clipboard is
    // blocked by OWUI's artifact-iframe Permissions-Policy.
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand('copy');
      setCopied(label);
      setTimeout(() => setCopied(''), 1500);
    } finally {
      document.body.removeChild(ta);
    }
  };
  return (
    <Modal onClose={props.onClose} minWidth={480} maxWidth={760} maxHeight="80vh" showClose>
      <div style={{ fontSize: '0.9rem' }}>
        <h3 style={{ margin: '0 2rem 0.75rem 0', fontSize: '1rem' }}>What this search matches</h3>
        {props.explanation ? (
          <p style={{ margin: '0 0 1rem', lineHeight: 1.5 }}>{props.explanation}</p>
        ) : (
          <p style={{ margin: '0 0 1rem', color: 'var(--rv-muted)', fontStyle: 'italic' }}>
            No plain-language explanation was attached to this search.
          </p>
        )}
        {props.keptRows !== undefined && (
          <p style={NOTE_STYLE}>
            <strong>
              Only {props.keptRows.toLocaleString()} of the matching reports are shown.
            </strong>{' '}
            Your search matches more than {props.keptRows.toLocaleString()} reports, and because
            results are not sorted, repeating the search may show a different{' '}
            {props.keptRows.toLocaleString()}. Refine your search to ensure complete and consistent
            results.
          </p>
        )}
        {matchesText && (
          <p style={NOTE_STYLE}>
            <strong>Text matching is approximate.</strong> Reports were picked by matching words in
            the report text, so unusual phrasing can be missed and a mention meant to be ruled out
            can slip through. A language model writes these patterns, so be specific about what you
            want, and expect results to shift a little if you ask again.
          </p>
        )}
        {showStats && <MatchStats rows={props.rows} onFilter={props.onFilter} />}
        <SqlSection
          label="LLM generated SQL"
          sql={props.sql || '(no SQL recorded)'}
          copied={copied === 'assistant'}
          onCopy={copy('assistant', props.sql)}
        />
        {/* Recomputed per request, so it is only what ran when the rows came
            back scored; a rewrite Trino rejected falls back to the SQL above. */}
        {showStats && props.executedSql && (
          <SqlSection
            label="Evaluated SQL"
            note="The LLM generated query with added Matched on evidence columns."
            sql={props.executedSql}
            copied={copied === 'executed'}
            onCopy={copy('executed', props.executedSql)}
          />
        )}
      </div>
    </Modal>
  );
}

function SqlSection(props: {
  label: string;
  note?: string;
  sql: string;
  copied: boolean;
  onCopy: () => void;
}) {
  const highlighted = useMemo(() => {
    try {
      return renderHighlight(lowlight.highlight('sql', props.sql).children);
    } catch {
      return props.sql;
    }
  }, [props.sql]);
  return (
    <details style={{ marginTop: '0.75rem' }}>
      <summary
        style={{
          cursor: 'pointer',
          fontWeight: 600,
          fontSize: '0.85rem',
          marginBottom: '0.35rem',
        }}
      >
        {props.label}
      </summary>
      {props.note && (
        <p style={{ margin: '0 0 0.4rem', color: 'var(--rv-muted)', fontSize: '0.75rem' }}>
          {props.note}
        </p>
      )}
      <div style={{ position: 'relative' }}>
        <pre
          style={{
            background: 'var(--rv-surface-2)',
            border: '1px solid var(--rv-border)',
            borderRadius: 3,
            padding: '0.6rem 0.75rem',
            paddingRight: '2.25rem',
            fontSize: '0.74rem',
            fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
            // Keep the model's line layout; only a single-line statement is worth wrapping.
            whiteSpace: props.sql.includes('\n') ? 'pre' : 'pre-wrap',
            overflowWrap: 'break-word',
            overflowX: 'auto',
            maxHeight: '24rem',
            overflowY: 'auto',
            margin: 0,
            lineHeight: 1.45,
            tabSize: 2,
          }}
        >
          {highlighted}
        </pre>
        <button
          type="button"
          onClick={props.onCopy}
          title="Copy SQL to clipboard"
          aria-label={props.copied ? 'SQL copied' : 'Copy SQL'}
          style={{
            position: 'absolute',
            top: 5,
            right: 5,
            width: 26,
            height: 26,
            display: 'inline-flex',
            alignItems: 'center',
            justifyContent: 'center',
            padding: 0,
            border: '1px solid transparent',
            background: 'transparent',
            borderRadius: 3,
            cursor: 'pointer',
            color: props.copied ? 'var(--rv-success)' : 'var(--rv-muted)',
          }}
          onMouseEnter={(e) => {
            e.currentTarget.style.background = 'var(--rv-surface)';
            e.currentTarget.style.borderColor = 'var(--rv-border)';
          }}
          onMouseLeave={(e) => {
            e.currentTarget.style.background = 'transparent';
            e.currentTarget.style.borderColor = 'transparent';
          }}
        >
          {props.copied ? <CheckIcon /> : <CopyIcon />}
        </button>
      </div>
    </details>
  );
}
