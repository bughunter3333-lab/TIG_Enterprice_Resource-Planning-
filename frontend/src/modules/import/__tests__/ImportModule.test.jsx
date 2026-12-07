/**
 * The import surface.
 *
 * It takes no props, which is the point of how it was extracted: the four
 * pieces of state it needs (chosen files, previews, results, per-file loading)
 * are read here and nowhere else, so they moved down with it rather than being
 * threaded back through the monolith as eight props.
 *
 * That is exactly what makes it testable in isolation — mount it and it works,
 * with no scaffolding to stand up first. These assert the surface renders each
 * importable record type and that nothing calls the API until a file is chosen,
 * since the module's whole job is to not touch the database by accident.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { renderWithQuery } from '../../../test/renderWithQuery';
import ImportModule from '../ImportModule';

import { importData, users } from '../../../api';
import { subscribe } from '../../../lib/notify';

const ROUTES = ['customers', 'suppliers', 'inventory', 'jobs', 'card-files'].map((r) => `POST /import/${r}`);
const access = (allowed) => vi.spyOn(users, 'myAccess').mockResolvedValue({ role: 'admin', areas: [], allowed });

// Spies on the real module rather than a mock of it. A partial object literal
// here is the project's one absolute testing rule, and this is why: the first
// attempt mocked preview and commit, the component also calls templateUrl
// during render, and the whole surface threw. Spying keeps every other method
// real, so a call the component makes cannot be silently absent.
let preview, customers;
beforeEach(() => {
  access(ROUTES);
  preview = vi.spyOn(importData, 'preview').mockResolvedValue({
    columns: ['Card Code', 'Name', 'Fax Number'], row_count: 6, preview: [], detected_type: 'customers',
  });
  customers = vi.spyOn(importData, 'customers').mockResolvedValue({ inserted: 0 });
});
afterEach(() => vi.restoreAllMocks());

// What the server answers for the customers file of the backend's own test
// (tests/integration/test_import_check.py).
const CHECKED = {
  check: true, rows_read: 6, inserted: 2, updated: 1, skipped: 3, save_error: null,
  errors: [
    { row: 4, error: 'Missing required field: name' },
    { row: 5, error: 'Customer code CK-2 is on row 2 of this file already' },
    { row: 6, error: 'phone is 32 characters; it holds at most 30' },
  ],
  unrecognised_columns: ['Fax Number'],
  unread_columns: [{ column: 'Name', field: 'assigned_to', read_instead: 'Acc. Mgr' }],
  missing_columns: [{ column: 'Card Code / Cust#', why: 'without it each customer is given a code by its row number' }],
};

const FILE = new File(['Card Code,Name\n'], 'cardfiles.csv', { type: 'text/csv' });

async function chooseFile(card) {
  fireEvent.change(within(card).getByLabelText(/Click to select CSV file/), { target: { files: [FILE] } });
  await within(card).findByText('cardfiles.csv');
  await waitFor(() => expect(preview).toHaveBeenCalledWith(FILE));
}

test('checking a file runs the import with nothing saved, and reports it all', async () => {
  customers.mockResolvedValue(CHECKED);
  const { client } = renderWithQuery(<ImportModule />);
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const card = screen.getByRole('region', { name: 'Customers' });
  await chooseFile(card);

  fireEvent.click(await within(card).findByRole('button', { name: 'Check file (nothing is saved)' }));

  expect(await within(card).findByText(/^Checked, nothing saved: 3 rows would be skipped/)).toBeInTheDocument();
  expect(customers).toHaveBeenCalledWith(FILE, { check: true });
  // The counts, as what the import would do.
  for (const label of ['Rows read', 'Would insert', 'Would update', 'Skipped']) {
    expect(within(card).getByText(label)).toBeInTheDocument();
  }
  // Then every problem, by its row.
  const problems = within(card).getByRole('list', { name: 'Problems by row' });
  expect(within(problems).getAllByRole('listitem').map((li) => li.textContent)).toEqual([
    'Row 4: Missing required field: name',
    'Row 5: Customer code CK-2 is on row 2 of this file already',
    'Row 6: phone is 32 characters; it holds at most 30',
  ]);
  // Then the columns.
  expect(within(within(card).getByRole('list', { name: /not recognised/ })).getByText('Fax Number')).toBeInTheDocument();
  expect(within(card).getByText('Name (Acc. Mgr is read for assigned to)')).toBeInTheDocument();
  expect(within(within(card).getByRole('list', { name: /missing/ })).getByText(/Card Code \/ Cust#/)).toBeInTheDocument();
  // Nothing was saved, so nothing on screen is reloaded.
  expect(invalidate).not.toHaveBeenCalled();
});

test('a file the database would refuse says that nothing would be saved', async () => {
  customers.mockResolvedValue({ ...CHECKED, errors: [], skipped: 0, save_error: 'the database would refuse the file as a whole, so nothing would be saved: duplicate key' });
  renderWithQuery(<ImportModule />);
  const card = screen.getByRole('region', { name: 'Customers' });
  await chooseFile(card);
  fireEvent.click(await within(card).findByRole('button', { name: 'Check file (nothing is saved)' }));
  expect(await within(card).findByRole('alert')).toHaveTextContent('duplicate key');
});

test('Import still imports, and reloads what it changed', async () => {
  customers.mockResolvedValue({ ...CHECKED, check: false });
  const { client } = renderWithQuery(<ImportModule />);
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const card = screen.getByRole('region', { name: 'Customers' });
  await chooseFile(card);
  fireEvent.click(within(card).getByRole('button', { name: 'Import Customers' }));
  expect(await within(card).findByText('Import complete: 3 rows skipped')).toBeInTheDocument();
  expect(customers).toHaveBeenCalledWith(FILE, { check: false });
  expect(within(card).getByText('Inserted')).toBeInTheDocument();
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['customers'] });
});

test('a server that imported instead of checking is never reported as a check', async () => {
  // The website and the API deploy apart. An API without `?check=true` imports
  // the file and answers an import's report, with no `check` in it.
  customers.mockResolvedValue({ inserted: 2, updated: 0, skipped: 0, errors: [] });
  const { client } = renderWithQuery(<ImportModule />);
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const card = screen.getByRole('region', { name: 'Customers' });
  await chooseFile(card);
  fireEvent.click(await within(card).findByRole('button', { name: 'Check file (nothing is saved)' }));

  expect(await within(card).findByText(
    'The server imported this file: it does not support checking yet. Look at the imported records before importing again.',
  )).toBeInTheDocument();
  expect(within(card).queryByText(/nothing saved/)).not.toBeInTheDocument();
  // It was saved, so what it changed is reloaded.
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['customers'] });
});

test('a file chosen again is read again, so the file as it is now is the one sent', async () => {
  // A browser sends no change for the same file chosen again unless the input
  // was emptied; and Chrome and Edge will not send a file changed on disk
  // since it was chosen. "Fix them in the file and check again" needs both.
  const emptied = vi.spyOn(HTMLInputElement.prototype, 'value', 'set');
  renderWithQuery(<ImportModule />);
  const card = screen.getByRole('region', { name: 'Customers' });
  const input = within(card).getByLabelText(/Click to select CSV file/);
  await chooseFile(card);
  expect(emptied).toHaveBeenCalledWith('');
  expect(emptied.mock.contexts).toContain(input);

  const fixed = new File(['Card Code,Name\nCK-1,One\n'], 'cardfiles.csv', { type: 'text/csv' });
  fireEvent.change(input, { target: { files: [fixed] } });
  await waitFor(() => expect(preview).toHaveBeenLastCalledWith(fixed));
  fireEvent.click(within(card).getByRole('button', { name: 'Check file (nothing is saved)' }));
  await waitFor(() => expect(customers).toHaveBeenCalledWith(fixed, { check: true }));
});

const CHOOSE_AGAIN = 'Could not read cardfiles.csv: if you changed it since you chose it, choose it again, then check.';

test('a file changed on disk since it was chosen is asked for again', async () => {
  // Chrome's upload of it fails as a network failure does, "Failed to fetch";
  // reading it fails too.
  customers.mockRejectedValue(new TypeError('Failed to fetch'));
  vi.spyOn(FILE, 'arrayBuffer').mockRejectedValue(new DOMException('The requested file could not be read', 'NotReadableError'));
  renderWithQuery(<ImportModule />);
  const card = screen.getByRole('region', { name: 'Customers' });
  await chooseFile(card);
  fireEvent.click(await within(card).findByRole('button', { name: 'Check file (nothing is saved)' }));
  expect(await within(card).findByText(CHOOSE_AGAIN)).toBeInTheDocument();
});

test('a file that cannot be read when it is chosen is asked for again', async () => {
  // The preview is the first upload of it, and fails the same way.
  const told = [];
  const stop = subscribe((n) => told.push(n));
  try {
    preview.mockRejectedValue(new TypeError('Failed to fetch'));
    vi.spyOn(FILE, 'arrayBuffer').mockRejectedValue(new DOMException('The requested file could not be read', 'NotReadableError'));
    renderWithQuery(<ImportModule />);
    await chooseFile(screen.getByRole('region', { name: 'Customers' }));
    await waitFor(() => expect(told).toContainEqual({ message: CHOOSE_AGAIN, type: 'error' }));
  } finally {
    stop();
  }
});

test('a failed upload of a file that still reads is not blamed on the file', async () => {
  // The API out of reach fails the same way; the file is not the problem.
  customers.mockRejectedValue(new TypeError('Failed to fetch'));
  renderWithQuery(<ImportModule />);
  const card = screen.getByRole('region', { name: 'Customers' });
  await chooseFile(card);
  fireEvent.click(await within(card).findByRole('button', { name: 'Check file (nothing is saved)' }));
  expect(await within(card).findByText('Failed to fetch')).toBeInTheDocument();
  expect(within(card).queryByText(CHOOSE_AGAIN)).not.toBeInTheDocument();
});

test('neither is offered to someone who may not import', async () => {
  vi.restoreAllMocks();
  access(['GET /jobs']);
  renderWithQuery(<ImportModule />);
  await waitFor(() => expect(users.myAccess).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByRole('button', { name: 'Check file (nothing is saved)' })).not.toBeInTheDocument();
  expect(screen.queryByRole('button', { name: 'Import Customers' })).not.toBeInTheDocument();
});

test('mounts with no props at all', () => {
  expect(() => renderWithQuery(<ImportModule />)).not.toThrow();
});

test('offers every record type the importer supports', () => {
  renderWithQuery(<ImportModule />);
  // The full set, by heading. Several also appear in the surrounding copy, so
  // this pins the card rather than any mention of the word — and it fails if a
  // record type is dropped from the importer.
  for (const kind of ['Customers', 'Suppliers', 'Inventory / Stock',
                      'Jobs / Orders', 'Card Files (Ship Addresses)']) {
    expect(screen.getByRole('heading', { name: kind })).toBeInTheDocument();
  }
});

test('touches nothing until a file is chosen', () => {
  // Landing on the tab must not preview or commit anything: the import writes
  // to customers, stock and suppliers, so an accidental call is a data event.
  renderWithQuery(<ImportModule />);
  expect(preview).not.toHaveBeenCalled();
  expect(customers).not.toHaveBeenCalled();
});

test('explains itself before anything is uploaded', () => {
  renderWithQuery(<ImportModule />);
  expect(screen.getByText('How it works')).toBeInTheDocument();
  expect(screen.getAllByText('Click to select CSV file').length).toBeGreaterThan(0);
  // The jobs import takes the invoice-number lock for its run, by design.
  expect(screen.getByText(/holds up invoicing until it finishes/)).toBeInTheDocument();
});
