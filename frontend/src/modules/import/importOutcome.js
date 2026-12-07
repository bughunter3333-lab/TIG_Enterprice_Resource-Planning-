/**
 * The import report, read for the screen
 * (docs/superpowers/specs/2026-11-27-import-check.md).
 *
 * The server answers one report for an import and for a check of the file
 * (`?check=true`, which runs the import row by row and saves nothing): rows
 * read, inserted, updated, skipped, every error by its row, and the file's
 * columns. `check` says which it was, so the words say "would".
 */

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** The counts, labelled for what happened — "Would insert" on a check. */
export function reportFigures(report) {
  const would = !!report.check;
  const skipped = report.skipped ?? 0;
  return [
    { label: 'Rows read', value: report.rows_read ?? 0, tone: 'default' },
    { label: would ? 'Would insert' : 'Inserted', value: report.inserted ?? 0, tone: 'ok' },
    { label: would ? 'Would update' : 'Updated', value: report.updated ?? 0, tone: 'accent' },
    { label: 'Skipped', value: skipped, tone: skipped ? 'danger' : 'default' },
  ];
}

/**
 * One line saying what the report comes to: `{ tone: 'ok' | 'warn' | 'danger', text }`.
 * A file with no rows to import is a warning, never "every row would import";
 * a report without a rows count (an older server) is not taken for one.
 */
export function reportHeadline(report) {
  const skipped = report.skipped ?? 0;
  const empty = report.rows_read === 0;
  if (!report.check) {
    if (empty) return { tone: 'warn', text: 'Import complete: the file had no rows to import.' };
    return skipped
      ? { tone: 'danger', text: `Import complete: ${plural(skipped, 'row', 'rows')} skipped` }
      : { tone: 'ok', text: 'Import complete' };
  }
  if (report.save_error) {
    return {
      tone: 'danger',
      text: 'Checked, nothing saved: the database would refuse this file, so importing it would save nothing.',
    };
  }
  if (empty) {
    return {
      tone: 'warn',
      text: 'Checked, nothing saved: the file has no rows to import (blank rows and # rows are not read).',
    };
  }
  if (skipped) {
    return {
      tone: 'danger',
      text: `Checked, nothing saved: ${plural(skipped, 'row would', 'rows would')} be skipped. Fix them in the file and check again.`,
    };
  }
  const lacking = report.missing_columns?.length
    ? ', but the file lacks columns the import needs (below)'
    : '';
  return { tone: 'ok', text: `Checked, nothing saved: every row would import${lacking}.` };
}
