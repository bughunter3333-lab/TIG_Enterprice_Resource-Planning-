# Checking an import file: run it, save nothing (2026-11-27)

At go-live the owner imports the real Jim2 exports — customers, stock items,
jobs, suppliers, ship-to cards — and must see every problem in them before
anything changes. `POST /import/preview` shows the first 10 rows and says
nothing about what the import would do with them.

## The check

Every import route — `/import/customers`, `/import/suppliers`,
`/import/inventory`, `/import/jobs`, `/import/card-files` — takes
`?check=true`.

- A check **is** the import: the same code, row by row — the same
  validation, the same matching against what the database holds, the same
  savepoint per job row, the status gate, invoice numbers, payments, ledger
  postings, stock movements. Only the end differs.
- At the end an import commits. A check flushes instead — so the database
  refuses what it would refuse at the commit — and rolls back to a savepoint
  taken before the first row (`_finish` in `app/routers/import_data.py`).
  Nothing persists: no rows, no invoice numbers (the sequence is a row of
  `company_settings`, rolled back with the rest), no payments, no journal
  entries, no stock movements, no balance changes.
- No commit runs inside a row loop. The import's helpers and the status gate
  only flush; a row's `savepoint.commit()` is a release of its savepoint. The
  one commit is in `_finish`, and a check never reaches it.
- Postgres row ids a check used (serial sequences) are not handed back, as
  with any rolled-back transaction. A journal entry's reference is its row id
  (`JE-000123`, `ledger.entry_number`), so a check of a jobs file uses some
  references up: they are references, not a gap-free numbering. Invoice
  numbers come from the `company_settings` counter, and credit-note numbers
  from the notes themselves (the next after the highest, under the same
  lock); both are rolled back with the check, so neither has a gap.
- The jobs import takes the number-sequence lock before its savepoint, as the
  lock order asks (`2026-11-15-lock-order.md`): a lock taken in a savepoint
  that is rolled back is let go. A check holds it until the request ends, as
  an import does.

## The report

An import and its check answer the same report; `check` says which it was.

| Field | |
| --- | --- |
| `check` | true for a check |
| `rows_read` | rows that hold data. Row 1 is the first row under the headers; blank rows (an empty line among them) and `#` comment rows are not read and keep their numbers |
| `inserted`, `updated`, `skipped` | what the rows did, or would do. `rows_read` is their sum |
| `errors` | every refused row as `{row, error}` — all of them, no longer the first 20 |
| `save_error` | a check only: the database would refuse the file at the save, so the import would fail as a whole and save nothing. The import itself answers a server error then, as it always has |
| `unrecognised_columns` | headers no field of the import has among its names: the import never reads them |
| `unread_columns` | `{column, field, read_instead}`: a header the import knows, but another name for the same field is in the file and is the one read (Jim2's job list has Name and Acc. Mgr; Acc. Mgr is read for the person). A header given twice: the later one is read |
| `missing_columns` | `{column, why}`: a column the import needs that the file lacks, and what happens without it |

The columns each import needs:

- Customers: Card Code / Cust# (without it each customer is coded by its row
  number, `CUST-IMP-0001`, so importing the file again matches rows, not
  customers); Name (a row without it is skipped).
- Suppliers: Vend# / Supplier Code (`SUP-IMP-0001`, as above); Name.
- Stock: Stock Code; ShortDesc / Description.
- Jobs: Job# (`IMP-000001`, as above); Cust# (without it a job goes on the
  customer UNKNOWN, and is refused when there is none); Status (without it
  every job comes in as FINISH).
- Card files: Card Code / Ship#.

### Row numbers

A row's number is its place under the headers, counting every row the file
has, read or not. `parse_csv` reads the file with `csv.reader` and keeps an
empty line as a row of nothing: `csv.DictReader` dropped it, so every row
after one was reported a row early. Rows are counted, not lines — a quoted
cell may run over two lines and is still one row. Otherwise a row is as
DictReader gives it: a header given twice, the later column is read; a short
row has nothing for the headers it lacks; cells beyond the headers are kept
apart (`_extra_cells`). A file without codes is coded by this number
(`CUST-IMP-0003`, `SUP-IMP-0003`, `IMP-000003` for the third row).

## All or nothing

An import is one transaction: the rows it accepts are saved together at one
commit, or none are. A refused row is skipped, listed, and takes nothing of
itself in.

- Jobs: each row has its savepoint, and **whatever** refuses the row rolls it
  back. Before, only a refusal the import named did: a database refusal left
  the session failed — every later row refused with it and the import a 500 —
  and anything unforeseen left the half-written row in the commit.
- Customers, suppliers, stock and card files write nothing to the database
  until the end; a refused row is refused before it is added.

## Refusals a check has to name by row, so the import makes them too

Postgres refuses these only at the save, where they failed the whole file with
a 500; SQLite (the tests, local development) stored them. A check could name
neither the row nor the reason, so each is now a row refusal, in the import and
the check alike:

- A value longer than its column: "phone is 32 characters; it holds at most
  30".
- A NUL character in a text: "name holds a NUL (0x00) character"
  (`_holds_nul`). psycopg2 refuses one with a plain `ValueError`, not a
  database error, so it was a 500 for the check as well as the import. The
  check's save catches a `ValueError` too, as a `save_error`.
- A code the file adds twice (customer, supplier, stock or ship code): the
  second row is refused, naming the first. Two inserts of one key failed the
  commit. A code already saved is not refused: each row that gives it updates
  it, and the last row's values stand, as they always have.
- A job whose Cust# is not in the system (the job's foreign key): "import the
  customers first, or correct the Cust#".

And one the file has written wrongly, which every import refuses first: a row
with more cells than the header, the extra ones holding data — "row has 1 more
cell than the header (an unquoted comma?)" (`_extra_cells`). An unquoted comma
in a name moves every cell after it a column over. Extra cells that are empty
(trailing commas) are nothing: the row imports, and a row of empty cells only
is blank. Before, any extra cell refused the row with "'NoneType' object has
no attribute 'strip'".

Decision: these change a real import from "a server error, nothing saved" to
"that row skipped and listed". The other way — a check that predicts the
server error — leaves the owner a 500 at go-live and no row to fix.

## The screen

The Import screen (`frontend/src/modules/import/`) has **Check file (nothing
is saved)** beside each Import. It shows the report (`ImportReport.jsx`, words
in `importOutcome.js`): a line saying what it comes to ("Checked, nothing
saved: 3 rows would be skipped…"), the counts ("Would insert", "Would
update"), every problem by row, then the columns not recognised, not read and
missing. A check reloads nothing; an import reloads what it changed. Both are
offered by the route's own gate (`useOffer('POST', '/import/<kind>')`): the
check is the same route.

- The screen trusts the server's `check`, never its own. The website and the
  API are separate Vercel projects, and an API build that fails leaves the old
  API live: one without `?check=true` imports the file and answers an
  import's report. "Nothing saved" is said only of a report marked
  `check: true`; a check answered without it says "The server imported this
  file: it does not support checking yet. Look at the imported records before
  importing again." and reloads what an import reloads.
- A file with no rows to import (`rows_read` 0) is a warning, not a clean
  check: "Checked, nothing saved: the file has no rows to import (blank rows
  and # rows are not read)."; an import says "Import complete: the file had
  no rows to import." A report without `rows_read` (an older API) is not
  taken for one.
- "Fix them in the file and check again": the file input is emptied as soon
  as the chosen file is taken from it, so choosing the same file again is a
  change and the file is read afresh. Chrome and Edge will not send a file
  changed on disk since it was chosen — the upload (the preview, the check or
  the import) fails as a network failure does, a `TypeError` "Failed to
  fetch". The screen then reads the file itself: if that fails too it says
  "Could not read <name>: if you changed it since you chose it, choose it
  again, then check."; if it reads, the failure is the API's (out of reach)
  and is shown as it is. Decision: a `TypeError` alone is not taken for a
  changed file, so an outage is never blamed on the file.
- "How it works" says that checking or importing Jobs holds up invoicing
  until it finishes: the jobs import holds the number-sequence lock, which
  every invoice takes, for its whole run (above), by design.

## Not changed

- `/import/preview`.
- What an accepted row writes.
- The stock import still writes an item's `stock` straight onto it, with no
  movement and no position (`adjust_location`) — as before; outside this
  change.
