/**
 * Export to Xero: a period's sales as the file Xero's invoice import reads
 * (docs/superpowers/specs/2026-11-27-xero-sales-export.md).
 *
 * The file is the server's, and its figures are tested there. What a person
 * relies on the screen for: last month and Xero's sales account to start
 * from, the file saved under a name that says its range, a plain answer when
 * the range has nothing in it or the server refuses it, how to import it, and
 * the panel offered only to whom the server will answer.
 */
import { screen, fireEvent, waitFor } from '@testing-library/react';
import { renderWithQuery } from '../../../test/renderWithQuery';
import { accounting, supplierBills, users } from '../../../api';
import AccountingModule from '../AccountingModule';
import XeroTab from '../XeroTab';

vi.mock('../../../api', () => ({
  accounting: { xeroSales: vi.fn() },
  supplierBills: { list: vi.fn(), summary: vi.fn() },
  users: { myAccess: vi.fn() },
}));

// Staff, as the server answers them: the bills and the export are both money.
const MAY_EXPORT = {
  role: 'staff',
  areas: [],
  allowed: ['GET /ap/bills', 'GET /ap/summary', 'GET /accounting/xero/sales.csv'],
};

let saved;

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(new Date(2026, 10, 28, 9, 0)); // 28 Nov, 9am, the viewer's own day
  users.myAccess.mockResolvedValue(MAY_EXPORT);
  supplierBills.list.mockResolvedValue([]);
  supplierBills.summary.mockResolvedValue({});
  accounting.xeroSales.mockResolvedValue({ csv: '*ContactName\r\nAcme\r\n', rows: 12 });
  saved = [];
  URL.createObjectURL = vi.fn(() => 'blob:xero');
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function click() {
    saved.push({ name: this.download, href: this.getAttribute('href') });
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

const download = () => screen.getByRole('button', { name: /Download/ });

describe('XeroTab', () => {
  test('starts on last month and Xero’s sales account', () => {
    renderWithQuery(<XeroTab />);
    expect(screen.getByLabelText('From')).toHaveValue('2026-10-01');
    expect(screen.getByLabelText('To')).toHaveValue('2026-10-31');
    expect(screen.getByLabelText('Account code')).toHaveValue('200');
  });

  test('saves the file for the range and account asked for', async () => {
    renderWithQuery(<XeroTab />);
    fireEvent.change(screen.getByLabelText('From'), { target: { value: '2026-10-15' } });
    fireEvent.change(screen.getByLabelText('Account code'), { target: { value: '41000' } });
    fireEvent.click(download());

    expect(await screen.findByRole('status')).toHaveTextContent('12 rows');
    expect(accounting.xeroSales).toHaveBeenCalledWith({ from: '2026-10-15', to: '2026-10-31', accountCode: '41000' });
    expect(saved).toEqual([{ name: 'xero-sales-2026-10-15-to-2026-10-31.csv', href: 'blob:xero' }]);
    const [blob] = URL.createObjectURL.mock.calls[0];
    expect(blob.type).toBe('text/csv');
    expect(await blob.text()).toBe('*ContactName\r\nAcme\r\n');
  });

  test('a range with nothing in it says so and saves nothing', async () => {
    accounting.xeroSales.mockResolvedValue({ csv: '*ContactName\r\n', rows: 0 });
    renderWithQuery(<XeroTab />);
    fireEvent.click(download());
    expect(await screen.findByRole('status')).toHaveTextContent(
      'No invoices or credit notes are dated 1 Oct 2026 to 31 Oct 2026',
    );
    expect(saved).toEqual([]);
  });

  test('the server’s refusal is shown as it gave it', async () => {
    accounting.xeroSales.mockRejectedValue(
      new Error('More than 500 rows — Xero takes up to 500 in one file. Choose a shorter range.'),
    );
    renderWithQuery(<XeroTab />);
    fireEvent.click(download());
    expect(await screen.findByRole('alert')).toHaveTextContent('Choose a shorter range.');
    expect(saved).toEqual([]);
    await waitFor(() => expect(download()).toBeEnabled());
  });

  test.each([
    ['To', '2026-09-30', 'The range ends before it starts.'],
    ['From', '', 'Choose both dates.'],
    ['Account code', '200; x', 'An account code is up to 10 letters or digits'],
    ['Account code', '', 'An account code is up to 10 letters or digits'],
  ])('%s of "%s" is not sent', (label, value, said) => {
    renderWithQuery(<XeroTab />);
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
    expect(screen.getByText(said, { exact: false })).toBeInTheDocument();
    expect(download()).toBeDisabled();
  });

  test('says how to import it, and that payments come from the bank feed', () => {
    renderWithQuery(<XeroTab />);
    expect(screen.getByText(/Sales › Invoices › Import/)).toHaveTextContent(/tax exclusive/i);
    expect(screen.getByText(/Sales › Invoices › Import/)).toHaveTextContent(/approve the drafts/);
    expect(screen.getByText(/bank feed/)).toHaveTextContent(/payments/i);
  });
});

describe('AccountingModule offers it', () => {
  test('to a role the export answers', async () => {
    renderWithQuery(<AccountingModule currentUser={{ role: 'staff' }} />);
    const tab = await screen.findByRole('tab', { name: 'Export to Xero' });
    expect(screen.getAllByRole('tab').map((t) => t.textContent)).toEqual(['Payables', 'Export to Xero']);
    fireEvent.click(tab);
    expect(tab).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: /Download/ })).toBeInTheDocument();
  });

  test('opens on it when given it', async () => {
    renderWithQuery(<AccountingModule currentUser={{ role: 'manager' }} initialTab="xero" />);
    expect(await screen.findByRole('tab', { name: 'Export to Xero' })).toHaveAttribute('aria-selected', 'true');
  });

  test('not to a role it refuses', async () => {
    users.myAccess.mockResolvedValue({ role: 'overseas_staff', areas: [], allowed: ['GET /jobs'] });
    const { client } = renderWithQuery(<AccountingModule currentUser={{ role: 'overseas_staff' }} />);
    await waitFor(() => expect(client.getQueryState(['my-access'])?.status).toBe('success'));
    expect(screen.queryByRole('tab', { name: 'Export to Xero' })).not.toBeInTheDocument();
  });
});
