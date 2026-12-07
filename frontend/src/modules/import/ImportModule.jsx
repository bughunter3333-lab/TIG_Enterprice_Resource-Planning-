import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { BookOpen, Download, FileSearch, FileSpreadsheet, FileText, Package, RefreshCw, Truck, Users } from 'lucide-react';
import { notify } from '../../lib/notify';
import { useOffer } from '../../lib/useMyAccess';
import Button from '../../ui/Button';
import { T } from '../../ui/tokens';
import * as api from '../../api';
import ImportReport from './ImportReport';

/**
 * Whether an upload of `file` failed because the file changed on disk since
 * it was chosen. Chrome and Edge will not send such a file: the upload fails
 * as a network failure does ("Failed to fetch"). Reading the file fails then
 * too, which tells the two apart — the API out of reach is not blamed on it.
 */
async function changedSinceChosen(e, file) {
  if (!(e instanceof TypeError)) return false;
  try {
    await file.arrayBuffer();
    return false;
  } catch {
    return true;
  }
}

const chooseAgain = (file) =>
  `Could not read ${file.name}: if you changed it since you chose it, choose it again, then check.`;

/**
 * Data import — the CSV/spreadsheet loader for customers, stock, suppliers and
 * jobs.
 *
 * Lifted out of TotalImageERP.jsx, and its state came with it. All four pieces
 * (files, previews, results, per-file loading) were read by this surface and
 * nowhere else, so threading them back in as eight props would have moved the
 * markup while leaving the coupling exactly where it was. Moved down instead,
 * which is why this takes no props at all.
 *
 * The ribbon above it still lives in the shell; only the body is here.
 */
export default function ImportModule() {
  const queryClient = useQueryClient();
  const offer = useOffer();
  const [importFiles, setImportFiles] = useState({});
  const [importResults, setImportResults] = useState({});
  const [importLoading, setImportLoading] = useState({});
  const [importPreviews, setImportPreviews] = useState({});

  const ENTITIES = [
    {
      key: 'customers',
      label: 'Customers',
      icon: Users,
      color: 'blue',
      fields: 'id / Card Code / Cust#, name, contact, email, phone, mobile, address, abn, account_type, payment_terms, credit_limit, account_manager',
      description: 'Import customer accounts. Jim2: export CardFile list — Card Code, Acc. Mgr are auto-mapped.',
      jim2hint: 'Jim2 → CardFile List → Export Grid',
    },
    {
      key: 'suppliers',
      label: 'Suppliers',
      icon: Truck,
      color: 'green',
      fields: 'id / Vend#, name, contact, email, phone, address, payment_terms, currency',
      description: 'Import supplier/vendor records. Jim2: export Vendor CardFile list.',
      jim2hint: 'Jim2 → Vendor CardFile → Export Grid',
    },
    {
      key: 'inventory',
      label: 'Inventory / Stock',
      icon: Package,
      color: 'purple',
      fields: 'Stock Code / sku, ShortDesc / name, StockGroup1 / category, On Hand / stock, Cost Price / unit_cost, RRPInc / sell_price, location',
      description: 'Import stock items. Jim2: Stock Code, ShortDesc, On Hand, Cost Price, RRPInc are all recognised.',
      jim2hint: 'Jim2 → Stock List → Export Grid',
    },
    {
      key: 'jobs',
      label: 'Jobs / Orders',
      icon: FileText,
      color: 'orange',
      fields: 'Job#, Cust#, Status, Inv#, Date In, Date Due, Ship#, Cust Ref#, OurRef, Item Desc, Name/Contact, Total Ex., Tax, Total Inc., Invoice Paid $, Balance Due $, Acc. Mgr',
      description: 'Paste Jim2 Job List export directly — all Jim2 column names are recognised automatically.',
      jim2hint: 'Jim2 → Job List → Export Grid (any columns)',
    },
    {
      key: 'card-files',
      label: 'Card Files (Ship Addresses)',
      icon: BookOpen,
      color: 'teal',
      fields: 'ship_code / Card Code, customer_code / Cust#, company_name / Name, contact_name, address1, suburb, state, postcode, phone, email',
      description: 'Import ship-to delivery addresses. Jim2: export CardFile list filtered to Ship# cards.',
      jim2hint: 'Jim2 → CardFile List (filter Ship# type) → Export Grid',
    },
  ];

  const colorMap = {
    blue:   { card: 'border-accent bg-accent-tint',     badge: 'bg-accent-tint text-accent-strong',     btn: 'bg-accent-strong hover:bg-accent-strong',     icon: 'text-accent-strong' },
    green:  { card: 'border-ok bg-ok-tint',   badge: 'bg-ok-tint text-ok',   btn: 'bg-ok hover:bg-ok',   icon: 'text-ok' },
    purple: { card: 'border-emphasis bg-emphasis-tint', badge: 'bg-emphasis-tint text-emphasis', btn: 'bg-emphasis hover:bg-emphasis', icon: 'text-emphasis' },
    orange: { card: 'border-accent bg-accent-tint', badge: 'bg-accent-tint text-accent-strong', btn: 'bg-accent-strong hover:bg-accent-strong', icon: 'text-accent-strong' },
    teal:   { card: 'border-accent bg-accent-tint',     badge: 'bg-accent-tint text-accent-strong',     btn: 'bg-accent-strong hover:bg-accent-strong',     icon: 'text-accent-strong' },
  };

  const handleFileSelect = async (key, file) => {
    if (!file) return;
    setImportFiles(f => ({ ...f, [key]: file }));
    setImportResults(r => ({ ...r, [key]: null }));
    try {
      const preview = await api.importData.preview(file);
      setImportPreviews(p => ({ ...p, [key]: preview }));
    } catch (e) {
      const changed = await changedSinceChosen(e, file);
      notify(changed ? chooseAgain(file) : `Could not read ${file.name}: ${e?.message || 'preview failed'}`, { type: 'error' });
    }
  };

  // What the server's answer comes to. An API older than `?check=true` (the
  // website and the API deploy apart) imports the file and answers without
  // `check`: only a report the server marks as a check saved nothing.
  const recordResult = (key, check, result) => {
    const saved = result?.check !== true;
    setImportResults(r => ({
      ...r,
      [key]: check && saved
        ? { ok: false, check, error: 'The server imported this file: it does not support checking yet. Look at the imported records before importing again.' }
        : { ...result, check: !saved, ok: true },
    }));
    return saved;
  };

  // `check`: the same import, run row by row and saved nowhere — the report
  // says what it would do (docs/superpowers/specs/2026-11-27-import-check.md).
  const handleImport = async (key, { check = false } = {}) => {
    const file = importFiles[key];
    if (!file) return;
    setImportLoading(l => ({ ...l, [key]: check ? 'check' : 'import' }));
    setImportResults(r => ({ ...r, [key]: null }));
    try {
      let result;
      if (key === 'card-files') {
        result = await api.importData.cardFiles(file, { check });
      } else {
        result = await api.importData[key](file, { check });
      }
      if (!recordResult(key, check, result)) return; // nothing changed
      // Refresh the affected data via React Query cache invalidation
      if (key === 'customers') queryClient.invalidateQueries({ queryKey: ['customers'] });
      if (key === 'suppliers') queryClient.invalidateQueries({ queryKey: ['suppliers'] });
      if (key === 'inventory') queryClient.invalidateQueries({ queryKey: ['inventory'] });
      if (key === 'jobs') queryClient.invalidateQueries({ queryKey: ['jobs'] });
      if (key === 'card-files') queryClient.invalidateQueries({ queryKey: ['cardFiles'] });
    } catch (e) {
      const error = (await changedSinceChosen(e, file)) ? chooseAgain(file) : e.message;
      setImportResults(r => ({ ...r, [key]: { ok: false, check, error } }));
    } finally {
      setImportLoading(l => ({ ...l, [key]: false }));
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold flex items-center" style={{ color: T.text }}>
            <FileSpreadsheet className="w-6 h-6 mr-2" style={{ color: T.accentStrong }} />
            Import Data
          </h2>
          <p className="text-sm mt-1" style={{ color: T.textMuted }}>Upload CSV files from your previous ERP to migrate data into this system.</p>
        </div>
      </div>

      {/* How it works */}
      <div className="bg-accent-tint border border-accent rounded-lg p-4 text-sm text-accent-strong">
        <p className="font-semibold mb-1">How it works</p>
        <ol className="list-decimal list-inside space-y-1 text-accent-strong">
          <li>Download the CSV template for the data type you want to import.</li>
          <li>Fill it in with your existing data (or export from your old ERP and use the flexible column matching — most common column names are recognised automatically).</li>
          <li>Upload the file below and click <strong>Check file</strong> first: it runs the import row by row and saves nothing, then lists every problem by row and every column it does not read.</li>
          <li>When the check is clean, click <strong>Import</strong>.</li>
          <li>Checking or importing <strong>Jobs</strong> holds up invoicing until it finishes.</li>
          <li>Existing records with the same ID will be <strong>updated</strong>. New records will be <strong>inserted</strong>.</li>
        </ol>
      </div>

      <div className="grid grid-cols-2 gap-6">
        {ENTITIES.map(entity => {
          const Icon = entity.icon;
          const c = colorMap[entity.color];
          const preview = importPreviews[entity.key];
          const result = importResults[entity.key];
          const isLoading = importLoading[entity.key];
          const file = importFiles[entity.key];
          // The check is the import's own route, so the same gate offers both.
          const mayImport = offer('POST', `/import/${entity.key}`);

          return (
            <div key={entity.key} role="region" aria-label={entity.label} className="rounded-xl overflow-hidden"
              style={{ background: T.panel, border: `2px solid ${result?.ok && !result.check ? '#86efac' : T.hairline}` }}>
              {/* Card header — specialty colour kept per entity identity */}
              <div className={`px-5 py-4 border-b flex items-center justify-between ${c.card}`}>
                <div className="flex items-center space-x-3">
                  <Icon className={`w-5 h-5 ${c.icon}`} />
                  <div>
                    <h3 className="font-semibold" style={{ color: T.text }}>{entity.label}</h3>
                    <p className="text-xs" style={{ color: T.textMuted }}>{entity.description}</p>
                  </div>
                </div>
                <a
                  href={api.importData.templateUrl(entity.key)}
                  download
                  className={`flex items-center text-xs px-3 py-1.5 rounded-lg text-white ${c.btn} no-underline`}
                >
                  <Download className="w-3 h-3 mr-1" />Template
                </a>
              </div>

              <div className="p-5 space-y-4">
                {/* Column info */}
                <div>
                  <p className="text-xs font-medium mb-1" style={{ color: T.textMuted }}>Recognised columns (Jim2 names auto-mapped)</p>
                  <p className="text-xs font-mono leading-relaxed" style={{ color: T.textFaint }}>{entity.fields}</p>
                  {entity.jim2hint && (
                    <p className="text-xs mt-1.5 rounded-sm px-2 py-1" style={{ color: T.accentStrong, background: T.accentTint }}>
                      💡 {entity.jim2hint}
                    </p>
                  )}
                </div>

                {/* File drop zone */}
                <label className={`flex flex-col items-center justify-center border-2 border-dashed rounded-lg px-4 py-5 cursor-pointer transition-colors ${file ? 'border-ok bg-ok-tint' : 'border-hairline hover:border-accent hover:bg-accent-tint'}`}>
                  <input
                    type="file"
                    accept=".csv"
                    className="hidden"
                    onChange={e => {
                      // Emptied once read, so choosing the same file again —
                      // fixed on disk — is a change, and it is read again.
                      const picked = e.target.files?.[0];
                      e.target.value = '';
                      handleFileSelect(entity.key, picked);
                    }}
                  />
                  {file ? (
                    <div className="text-center">
                      <FileSpreadsheet className="w-8 h-8 text-ok mx-auto mb-1" />
                      <p className="text-sm font-medium text-ok">{file.name}</p>
                      <p className="text-xs text-ok">
                        {preview
                          ? `${preview.row_count} rows · ${preview.columns.length} columns`
                            + (preview.detected_type && preview.detected_type !== 'unknown' ? ` · auto-detected: ${preview.detected_type}` : '')
                          : 'Parsing...'}
                      </p>
                    </div>
                  ) : (
                    <div className="text-center">
                      <FileSpreadsheet className="w-8 h-8 mx-auto mb-1" style={{ color: T.hairline }} />
                      <p className="text-sm" style={{ color: T.textMuted }}>Click to select CSV file</p>
                      <p className="text-xs" style={{ color: T.textFaint }}>or drag and drop</p>
                    </div>
                  )}
                </label>

                {/* Preview table */}
                {preview && preview.preview.length > 0 && (
                  <div>
                    <p className="text-xs font-medium mb-1" style={{ color: T.textMuted }}>Preview (first {Math.min(preview.preview.length, 3)} rows)</p>
                    <div className="overflow-x-auto rounded-sm text-xs" style={{ border: `1px solid ${T.hairline}` }}>
                      <table className="w-full">
                        <thead style={{ background: T.hairlineSoft }}>
                          <tr>
                            {preview.columns.slice(0, 6).map(col => (
                              <th key={col} className="px-2 py-1.5 text-left font-medium whitespace-nowrap" style={{ color: T.textMuted }}>{col}</th>
                            ))}
                            {preview.columns.length > 6 && <th className="px-2 py-1.5" style={{ color: T.textFaint }}>+{preview.columns.length - 6} more</th>}
                          </tr>
                        </thead>
                        <tbody>
                          {preview.preview.slice(0, 3).map((row, i) => (
                            <tr key={i} style={{ borderTop: `1px solid ${T.hairline}` }}>
                              {preview.columns.slice(0, 6).map(col => (
                                <td key={col} className="px-2 py-1.5 whitespace-nowrap max-w-[120px] truncate" style={{ color: T.text }}>{row[col] || '—'}</td>
                              ))}
                              {preview.columns.length > 6 && <td className="px-2 py-1.5" style={{ color: T.textFaint }}>…</td>}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {/* The report: an import's, or a check's of what it would do */}
                {result && result.ok && <ImportReport report={result} />}
                {result && !result.ok && (
                  <div className="bg-danger-tint border border-danger rounded-lg p-3 text-sm text-danger">
                    <p className="font-semibold">{result.check ? 'Check failed' : 'Import failed'}</p>
                    <p className="text-xs mt-1">{result.error}</p>
                  </div>
                )}

                {mayImport && (
                  <div className="flex gap-2">
                    <Button size="lg" onClick={() => handleImport(entity.key, { check: true })} disabled={!file || !!isLoading}>
                      {isLoading === 'check' ? (
                        <><RefreshCw size={14} className="animate-spin" aria-hidden />Checking…</>
                      ) : (
                        <><FileSearch size={14} aria-hidden />Check file (nothing is saved)</>
                      )}
                    </Button>
                    {/* Import button — specialty colour kept per entity identity */}
                    <button
                      onClick={() => handleImport(entity.key)}
                      disabled={!file || !!isLoading}
                      className={`flex-1 py-2.5 rounded-lg text-white font-medium text-sm flex items-center justify-center transition-colors ${c.btn} disabled:opacity-40 disabled:cursor-not-allowed`}
                    >
                      {isLoading === 'import' ? (
                        <><RefreshCw className="w-4 h-4 mr-2 animate-spin" />Importing…</>
                      ) : (
                        <><FileSpreadsheet className="w-4 h-4 mr-2" />Import {entity.label}</>
                      )}
                    </button>
                  </div>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {/* Tips */}
      <div className="rounded-lg p-4 text-sm" style={{ background: T.hairlineSoft, border: `1px solid ${T.hairline}`, color: T.textMuted }}>
        <p className="font-semibold mb-2" style={{ color: T.text }}>Tips for a successful import</p>
        <ul className="space-y-1 list-disc list-inside" style={{ color: T.textMuted }}>
          <li>Column names are matched flexibly — <code className="px-1 rounded-sm text-xs" style={{ background: T.hairline }}>Customer Name</code>, <code className="px-1 rounded-sm text-xs" style={{ background: T.hairline }}>customer_name</code>, and <code className="px-1 rounded-sm text-xs" style={{ background: T.hairline }}>Company</code> all map to the name field.</li>
          <li>Import <strong>Customers</strong> and <strong>Suppliers</strong> first, then <strong>Inventory</strong>, then <strong>Jobs</strong>.</li>
          <li>Existing records (matched by ID) are <em>updated</em>, not duplicated. Safe to re-run after corrections.</li>
          <li>CSV files must be UTF-8 encoded. Excel users: File → Save As → CSV UTF-8.</li>
          <li>Dates can be in <code className="px-1 rounded-sm text-xs" style={{ background: T.hairline }}>DD/MM/YYYY</code> or <code className="px-1 rounded-sm text-xs" style={{ background: T.hairline }}>YYYY-MM-DD</code> format.</li>
        </ul>
      </div>
    </div>
  );
}
