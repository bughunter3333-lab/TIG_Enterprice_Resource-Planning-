/**
 * The import report read for the screen
 * (docs/superpowers/specs/2026-11-27-import-check.md): the same report for an
 * import and for a check of the file, labelled for which it was.
 */
import { describe, expect, test } from 'vitest';
import { reportFigures, reportHeadline } from '../importOutcome';

const REPORT = {
  check: true, rows_read: 6, inserted: 2, updated: 1, skipped: 3, save_error: null,
  errors: [{ row: 4, error: 'Missing required field: name' }],
  unrecognised_columns: [], unread_columns: [], missing_columns: [],
};

describe('reportFigures', () => {
  test('a check counts what the import would do', () => {
    expect(reportFigures(REPORT).map((f) => [f.label, f.value])).toEqual([
      ['Rows read', 6], ['Would insert', 2], ['Would update', 1], ['Skipped', 3],
    ]);
  });

  test('an import counts what it did', () => {
    expect(reportFigures({ ...REPORT, check: false }).map((f) => f.label)).toEqual([
      'Rows read', 'Inserted', 'Updated', 'Skipped',
    ]);
  });

  test('skipped rows are marked, none are not', () => {
    expect(reportFigures(REPORT)[3].tone).toBe('danger');
    expect(reportFigures({ ...REPORT, skipped: 0 })[3].tone).toBe('default');
  });

  test('an older report without a rows count reads as nought', () => {
    const { rows_read: _, ...older } = REPORT;
    expect(reportFigures(older)[0].value).toBe(0);
  });
});

describe('reportHeadline', () => {
  test('a check always says nothing was saved', () => {
    for (const report of [REPORT, { ...REPORT, skipped: 0 }, { ...REPORT, save_error: 'x' }]) {
      expect(reportHeadline(report).text).toMatch(/^Checked, nothing saved/);
    }
  });

  test('a check with rows to fix counts them', () => {
    expect(reportHeadline(REPORT)).toEqual({
      tone: 'danger',
      text: 'Checked, nothing saved: 3 rows would be skipped. Fix them in the file and check again.',
    });
    expect(reportHeadline({ ...REPORT, skipped: 1 }).text).toContain('1 row would be skipped');
  });

  test('a clean check says every row would import', () => {
    expect(reportHeadline({ ...REPORT, skipped: 0 })).toEqual({
      tone: 'ok', text: 'Checked, nothing saved: every row would import.',
    });
  });

  test('a clean check with columns missing points at them', () => {
    const missing = [{ column: 'Job#', why: 'without it …' }];
    expect(reportHeadline({ ...REPORT, skipped: 0, missing_columns: missing }).text)
      .toBe('Checked, nothing saved: every row would import, but the file lacks columns the import needs (below).');
  });

  test('a file the database would refuse saves nothing at all', () => {
    expect(reportHeadline({ ...REPORT, save_error: 'duplicate key' })).toEqual({
      tone: 'danger',
      text: 'Checked, nothing saved: the database would refuse this file, so importing it would save nothing.',
    });
  });

  test('a file with no rows to import is not called clean', () => {
    const empty = { ...REPORT, rows_read: 0, inserted: 0, updated: 0, skipped: 0, errors: [] };
    expect(reportHeadline(empty)).toEqual({
      tone: 'warn',
      text: 'Checked, nothing saved: the file has no rows to import (blank rows and # rows are not read).',
    });
    expect(reportHeadline({ ...empty, check: false })).toEqual({
      tone: 'warn', text: 'Import complete: the file had no rows to import.',
    });
  });

  test('an older report without a rows count is not taken for an empty file', () => {
    const { rows_read: _, ...older } = REPORT;
    expect(reportHeadline({ ...older, check: false, skipped: 0 })).toEqual({ tone: 'ok', text: 'Import complete' });
  });

  test('an import says it is complete, and what it skipped', () => {
    expect(reportHeadline({ ...REPORT, check: false, skipped: 0 })).toEqual({ tone: 'ok', text: 'Import complete' });
    expect(reportHeadline({ ...REPORT, check: false })).toEqual({ tone: 'danger', text: 'Import complete: 3 rows skipped' });
  });
});
