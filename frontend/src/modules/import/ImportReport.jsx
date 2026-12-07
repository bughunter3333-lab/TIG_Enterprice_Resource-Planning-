import KpiTile from '../../ui/KpiTile';
import { T } from '../../ui/tokens';
import { reportFigures, reportHeadline } from './importOutcome';

const TONE = { ok: T.ok, warn: T.warn, danger: T.danger };

function Listed({ title, items, render, tone = T.text }) {
  if (!items?.length) return null;
  return (
    <div style={{ display: 'grid', gap: 4 }}>
      <p style={{ margin: 0, fontSize: T.fsSmall, fontWeight: 600, color: T.textMuted }}>
        {title} ({items.length})
      </p>
      <ul
        aria-label={title}
        style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 2, maxHeight: 180, overflowY: 'auto' }}
      >
        {items.map((item, i) => (
          <li key={i} style={{ fontSize: T.fsSmall, color: tone }}>{render(item)}</li>
        ))}
      </ul>
    </div>
  );
}

/**
 * What an import did, or what a check of the file says it would do — one
 * report either way (docs/superpowers/specs/2026-11-27-import-check.md): the
 * counts, then every problem by its row, then the columns the import does not
 * read and the ones it needs that the file does not have.
 */
export default function ImportReport({ report }) {
  const headline = reportHeadline(report);
  return (
    <div
      aria-label={report.check ? 'Check report' : 'Import report'}
      role="group"
      style={{
        display: 'grid', gap: 12, padding: 12, fontFamily: T.font,
        background: T.panelAlt, border: `1px solid ${T.hairline}`, borderRadius: T.radius,
      }}
    >
      <p style={{ margin: 0, fontSize: T.fsBase, fontWeight: 600, color: TONE[headline.tone] }}>{headline.text}</p>
      {report.save_error && (
        <p
          role="alert"
          style={{
            margin: 0, padding: '6px 8px', fontSize: T.fsSmall, color: T.danger,
            background: T.dangerTint, border: `1px solid ${T.danger}`, borderRadius: T.radiusSm,
          }}
        >
          {report.save_error}
        </p>
      )}
      <div style={{ display: 'flex', flexWrap: 'wrap', border: `1px solid ${T.hairline}`, borderRadius: T.radiusSm, overflow: 'hidden' }}>
        {reportFigures(report).map((f) => <KpiTile key={f.label} label={f.label} value={f.value} tone={f.tone} />)}
      </div>
      <Listed
        title="Problems by row"
        items={report.errors}
        tone={T.danger}
        render={(e) => `Row ${e.row}: ${e.error}`}
      />
      <Listed
        title="Columns not recognised — the import ignores them"
        items={report.unrecognised_columns}
        render={(column) => column}
      />
      <Listed
        title="Columns not read — another column is read instead"
        items={report.unread_columns}
        render={(u) => `${u.column} (${u.read_instead} is read for ${u.field.replaceAll('_', ' ')})`}
      />
      <Listed
        title="Columns missing that the import needs"
        items={report.missing_columns}
        tone={T.warn}
        render={(m) => `${m.column}: ${m.why}`}
      />
    </div>
  );
}
