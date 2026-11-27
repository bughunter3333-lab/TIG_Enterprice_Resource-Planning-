import { useState } from 'react';
import { accounting } from '../../api';
import Button from '../../ui/Button';
import Field from '../../ui/Field';
import { T } from '../../ui/tokens';
import { formatDay } from '../../lib/dates';
import { lastMonth } from './accountingFormat';

/**
 * Export to Xero: a period's invoices and credit notes as the CSV Xero's
 * invoice import reads (GET /accounting/xero/sales.csv; spec
 * docs/superpowers/specs/2026-11-27-xero-sales-export.md).
 *
 * Xero keeps the books — bank reconciliation, BAS — and the shop invoices
 * here, so each month's sales go across as a file. The file's figures are the
 * server's, to the cent of each invoice and its GST. This screen picks the
 * range and the account, saves the file, and says how to import it.
 */

// As the server takes it: Xero's codes are up to ten letters and digits.
const ACCOUNT_CODE = /^[A-Za-z0-9.-]{1,10}$/;

/** Why the export cannot be asked for as it stands, or null. */
export function exportProblem({ from, to, accountCode }) {
  if (!from || !to) return 'Choose both dates.';
  if (to < from) return 'The range ends before it starts.';
  if (!ACCOUNT_CODE.test(accountCode)) {
    return 'An account code is up to 10 letters or digits, as in Xero’s chart of accounts.';
  }
  return null;
}

function save(text, name) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

const TONES = {
  ok: { color: T.ok, background: T.okTint },
  none: { color: T.textMuted, background: T.panelAlt },
  error: { color: T.danger, background: T.dangerTint },
};

function Outcome({ tone, text }) {
  return (
    <div
      role={tone === 'error' ? 'alert' : 'status'}
      style={{ ...TONES[tone], padding: '6px 10px', borderRadius: T.radius, fontSize: T.fsGrid, fontWeight: 600 }}
    >
      {text}
    </div>
  );
}

export default function XeroTab() {
  const [range] = useState(() => lastMonth());
  const [from, setFrom] = useState(range.from);
  const [to, setTo] = useState(range.to);
  const [accountCode, setAccountCode] = useState('200');
  const [busy, setBusy] = useState(false);
  const [outcome, setOutcome] = useState(null);
  const problem = exportProblem({ from, to, accountCode });

  async function download() {
    setBusy(true);
    setOutcome(null);
    try {
      const { csv, rows } = await accounting.xeroSales({ from, to, accountCode });
      if (!rows) {
        setOutcome({ tone: 'none', text: `No invoices or credit notes are dated ${formatDay(from)} to ${formatDay(to)}.` });
        return;
      }
      const name = `xero-sales-${from}-to-${to}.csv`;
      save(csv, name);
      setOutcome({ tone: 'ok', text: `Saved ${name} — ${rows} ${rows === 1 ? 'row' : 'rows'}.` });
    } catch (e) {
      setOutcome({ tone: 'error', text: e.message || 'The file could not be made.' });
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="xero-export-heading" style={{ maxWidth: 620, fontFamily: T.font, fontSize: T.fsGrid, color: T.text }}>
      <h2 id="xero-export-heading" style={{ fontSize: 14, fontWeight: 700, margin: '0 0 4px' }}>Export sales to Xero</h2>
      <p style={{ margin: '0 0 14px', color: T.textMuted }}>
        Every invoice and credit note dated in the range, as Xero’s invoice import file.
      </p>

      <div style={{ display: 'flex', alignItems: 'flex-end', gap: 12, flexWrap: 'wrap' }}>
        <Field label="From" type="date" value={from} onChange={(e) => setFrom(e.target.value)} style={{ width: 150 }} />
        <Field label="To" type="date" value={to} onChange={(e) => setTo(e.target.value)} style={{ width: 150 }} />
        <Field
          label="Account code"
          value={accountCode}
          onChange={(e) => setAccountCode(e.target.value.trim())}
          maxLength={10}
          inputStyle={{ fontFamily: T.fontMono }}
          style={{ width: 110 }}
        />
        <Button variant="primary" onClick={download} disabled={!!problem || busy}>
          {busy ? 'Preparing file…' : 'Download for Xero'}
        </Button>
      </div>
      {problem && <div style={{ marginTop: 8, color: T.danger }}>{problem}</div>}
      {outcome && <div style={{ marginTop: 12 }}><Outcome {...outcome} /></div>}

      <div style={{ marginTop: 16, paddingTop: 12, borderTop: `1px solid ${T.hairline}`, color: T.textMuted, lineHeight: 1.6 }}>
        <p style={{ margin: 0 }}>
          In Xero, go to Sales › Invoices › Import, choose this file, pick “Tax exclusive”, then approve the drafts.
        </p>
        <p style={{ margin: 0 }}>
          Customer payments are not in the file: match them in Xero from the bank feed.
        </p>
      </div>
    </section>
  );
}
