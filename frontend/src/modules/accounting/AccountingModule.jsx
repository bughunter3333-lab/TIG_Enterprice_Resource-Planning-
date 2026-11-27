import { useState } from 'react';
import Tabs from '../../ui/Tabs';
import { T } from '../../ui/tokens';
import { useOffer } from '../../lib/useMyAccess';
import AccountsPayableModule from '../AccountsPayableModule';
import JournalsTab from './JournalsTab';
import ChartTab from './ChartTab';
import ReportsTab from './ReportsTab';
import SetupTab from './SetupTab';
import XeroTab from './XeroTab';
import { CAN_READ_LEDGER } from './accountingFormat';

/**
 * Accounts: payables, and the general ledger underneath everything.
 *
 * Staff enter and pay bills here, as they always have. The ledger — journals,
 * the chart, the statements — is for admins and managers, because a profit and
 * loss with wages in it is not for every account. The server enforces that;
 * the tabs follow it so nobody is shown a screen that will only refuse them.
 * Bills are money, so Payables shows only to a role that may read them
 * (overseas staff may not), and so does Export to Xero, the month's sales as
 * the file Xero imports.
 *
 * `initialTab` opens it on a tab, and `initialReport` ({ report, from, to })
 * the Reports tab on one report and range — where a Home tile links to.
 */

const LEDGER_TABS = [
  { id: 'reports', label: 'Reports' },
  { id: 'journals', label: 'Journals' },
  { id: 'chart', label: 'Chart of Accounts' },
  { id: 'setup', label: 'Ledger Health' },
];

export default function AccountingModule({ suppliers = [], currentUser, initialTab, initialReport }) {
  const canRead = CAN_READ_LEDGER.includes(currentUser?.role);
  const offer = useOffer();
  const canPay = offer('GET', '/ap/bills');
  const canExport = offer('GET', '/accounting/xero/sales.csv');
  const tabs = [
    ...(canPay ? [{ id: 'payables', label: 'Payables' }] : []),
    ...(canRead ? LEDGER_TABS : []),
    ...(canExport ? [{ id: 'xero', label: 'Export to Xero' }] : []),
  ];
  // Payables and the export are offered once access has loaded, so either may
  // be asked for before it has.
  const opens = (id) => id === 'payables' || id === 'xero' || (canRead && LEDGER_TABS.some((t) => t.id === id));
  const [tab, setTab] = useState(opens(initialTab) ? initialTab : (canRead ? 'reports' : 'payables'));

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', fontFamily: T.font }}>
      <Tabs tabs={tabs} active={tab} onChange={setTab} />
      <div style={{ flex: 1, overflowY: 'auto', paddingTop: 12 }}>
        {tab === 'payables' && canPay && <AccountsPayableModule suppliers={suppliers} />}
        {tab === 'reports' && canRead && (
          <ReportsTab initialReport={initialReport?.report} initialFrom={initialReport?.from} initialTo={initialReport?.to} />
        )}
        {tab === 'journals' && canRead && <JournalsTab currentUser={currentUser} />}
        {tab === 'chart' && canRead && <ChartTab currentUser={currentUser} />}
        {tab === 'setup' && canRead && <SetupTab currentUser={currentUser} />}
        {tab === 'xero' && canExport && <XeroTab />}
      </div>
    </div>
  );
}
