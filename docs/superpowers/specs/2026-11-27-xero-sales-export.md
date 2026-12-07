# Export sales to Xero (2026-11-27)

The owner chose Xero to keep the books: bank reconciliation and BAS
lodgement. The shop goes on invoicing here; each period's sales go to Xero as
the CSV its invoice import reads (Xero help, "Import customer invoices", read
2026-11-27). Nothing is sent to Xero directly: the file is downloaded and
imported by hand.

- `GET /accounting/xero/sales.csv?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD&account_code=200`
  (`app/routers/xero.py`, rows built in `app/core/xero_export.py`).
  `require_staff`, like every money read: overseas staff are refused. Dates
  are ISO and both required; a range that ends before it starts is a 400. A
  range may end on 9999-12-31, the last day there is (an invoice is in range
  before the day after `date_to`, as its date may carry a time; no day follows
  that one, so it is the end of the range itself). The
  account code is up to 10 letters, digits, `.` or `-` (default 200, Xero's
  Sales account). The answer is `text/csv`, saved as
  `xero-sales-<from>-to-<to>.csv`, with `X-Row-Count`.
- In it: every job at INVOICE or PAID whose invoice date is in the range, read
  as the ledger reads it (`ledger.parse_date`: ISO, or Jim2's day-first), then
  every customer credit note whose credit date is. An invoice with no
  readable date is in no range (Ledger Health lists invoices with no date).
  A document of nothing (no total and no GST) posts nothing to the ledger and
  is left out.
- The header is Xero's sales invoice template in its order, kept in one
  constant (`xero_export.HEADER`). One row per line; the rows of a document
  share its number. Xero imports them as drafts, approved there.
- More than 500 rows (Xero's recommended most) is a 422 asking for a shorter
  range. The file is never split: a split could cut an invoice in two.
- A file whose contacts Xero would get wrong is a 422 too, naming the
  customers to correct (see "One contact per customer" below): a contact name
  or email that starts like a formula, or a name another customer shares.

## The totals match the app to the cent

Each document is the ledger's figures (`ledger_postings`): what it owes
including GST (an invoice with no inclusive total owes ex + GST) and its GST.
In Xero, the rows' quantity × unit amount, rounded to the cent, plus their
TaxAmount, come to the document's total; their TaxAmount is its GST, so BAS in
Xero reads the app's GST.

- Rows are the lines the PDF prints (`app/core/printed_lines.py`, now shared
  by `routers/pdf.py`): not hidden lines, not section or note markers. Each at
  its own amount ex GST (`job_totals.line_total`), so a line priced inc GST
  (the online store) is its inc total less its own GST, exactly as the job
  totals it. Decoration, alteration and charge lines (FREIGHT) are lines like
  any other and carry GST, as the invoice charges it.
- Whatever of the total those rows do not itemise is one more row: hidden
  lines ("Included in the invoice total, not itemised" — never naming what is
  hidden, as the printed invoice does not), or an imported header with no
  lines (named by its `invoice_desc`, else "Invoice <number>"). A header that
  disagrees with its lines is the header: the ledger posted it and BAS read it.
- GST goes in the TaxAmount column; unit amounts are ex GST, so the import is
  "tax exclusive". The document's GST is shared over its rows by rounding a
  running total of each row's own GST (`job_totals.line_gst`), so the rows add
  up to the invoice's GST, which it rounds once for the invoice, not line by
  line; a line priced inc GST keeps its own GST. The rows keep their own GST
  whenever it comes to within half a cent of the invoice's (`HALF_CENT`), the
  most the invoice's one rounding moves it: the job rounds a half away from
  zero, so an exact test against the rows' sum rounded half up mistook a
  store line of $1,000.12 inc less a $909.05 ex line (15c ex, 1c GST) for an
  imported header and put $60.61 and -$60.60 of GST on rows whose own is
  $90.92 and -$90.905; they now carry $90.92 and -$90.91, the last row taking
  what makes the invoice's GST exact. A GST the rows do not come to that
  nearly (an imported header) is shared in their proportion.
- Tax type per document: "GST on Income" when it carries GST, else
  "GST Free Income". The app has no GST-free line: every line is taxed when
  the invoice is.
- A unit amount has at most 4 decimals and must multiply back to the line's
  amount nearer than half a cent, so how Xero rounds a half never matters. A
  line it cannot (109 at $34.95 inc) is 1 of the line's amount, "(qty 109)" in
  its description. So is a line of quantity 0.
- Discount is left blank: the line amount already is the price (job totals do
  not apply it), and Xero would take it off again.

## What each row says

- ContactName: the customer's name in the customer master, so every invoice
  finds the one Xero contact (the job's typed name only when there is no
  customer record). EmailAddress and the PO address are the customer's: the
  address text split into up to four lines, and a last part like "Parramatta
  NSW 2150" after a street into city, state and postcode. Xero updates the
  contact from them when the import is told to; there is no contacts export.
  Not the job's delivery address, which the PDF prints under Bill To: it
  changes job to job and would move the contact's postal address each time.
- InvoiceNumber: the invoice number, else the job id. Reference: the job id,
  then " / " and the customer's reference (`cust_ref`) when the invoice prints
  one. InvoiceDate DD/MM/YYYY. DueDate: as stamped when issued, else worked out
  from the customer's terms (else the company's, else Net 30) as the PDF does.
- Description: code and description as the PDF prints them.
- No cell in the file runs as a formula. The account code must start with a
  letter or digit (`^[A-Za-z0-9][A-Za-z0-9.\-]{0,9}$`, else 422), and the
  invoice and credit-note numbers are the app's own. Excel and Sheets run a cell that
  starts with `=`, `+`, `-`, `@`, a tab or a carriage return when the file is
  opened, and the online store can put any words on a line with no stock code
  (`POST /jobs` as `portal`), which the invoice prints as sent. So free text
  that starts so — Description (also in its "(qty N)" form), Reference, the
  four address lines, POCity and POPostalCode — is written with an apostrophe
  (`'`) in front (`xero_export._safe_text`). The apostrophe is part of the
  text: Xero shows it on that line's description or the contact's address.
  Never on a figure: the minus of a Quantity, UnitAmount or TaxAmount is its
  sign. ContactName and EmailAddress are never altered, since Xero finds the
  contact by its exact name; one that starts so is refused (below).
- AccountCode: the one asked for, on every row. InventoryItemCode, tracking,
  currency and branding theme are blank: an item code Xero does not know makes
  it create a stock item.
- An invoice's unit amounts are positive; a line that takes money off it is a
  negative quantity, never a negative unit amount, which Xero reads as a
  credit note. An invoice below zero (a refund) goes as a credit.

## One contact per customer

Xero files every invoice whose ContactName matches a contact's, ignoring case,
under that one contact. The customer master's names are not unique, so two
customers called "St Mary's School" and "st mary's  school " would become one
Xero contact, their invoices and what they owe merged. Decision: the export
refuses rather than renames. A renamed contact (a suffix such as the
customer id) would be a different contact from the one already in Xero, and
the name the customer sees on their statements would no longer be theirs;
renaming one of the two in Customers fixes it once, for every later export.

- `xero_export._check_contacts`, after the rows are built: for each customer
  with a document in the file, its ContactName is compared, whitespace
  collapsed and case folded (`_same_name`), with every customer in the master
  — not only those in the file, since Xero holds one contact of that name
  either way. Any other customer id sharing the name is a 422
  (`SharedContactNames`) listing each shared name with all its customer ids:
  "Rename all but one of each in Customers, then export again." Customers who
  share a name but have nothing in the file do not stop it.
- A ContactName or EmailAddress that starts with `=`, `+`, `-`, `@`, a tab or
  a carriage return is a 422 (`UnsafeContact`) naming the customer ids to
  correct in Customers: it cannot be kept from running as a formula without
  changing the name Xero matches on.
- What is compared is the ContactName as written, so a job's typed name
  counts only where it is written: when its customer record has no name.
  There is no separate check for a job with no customer record:
  `jobs.customer_id` (and `customer_credit_notes.customer_id`) is a not-null
  foreign key to `customers`, so every document has one.

## Credit notes

In the same file. InvoiceNumber is the note's (CN-0001), Reference the invoice
it credits (its number, else the job id), both dates its credit date. Its
lines, or for an amount-only note one row "Adjustment — <reason>", are negative
unit amounts on positive quantities with negative TaxAmount, to the cent of
the note's total and GST. A note that took what was left of its invoice may not
be its lines added up; its own totals win, the GST shared as above.

## Not in it

Customer payments: Xero imports none by CSV, and matches them from the bank
feed, which is the normal Xero workflow. Supplier bills are not part of this.

## The screen

Accounting → Export to Xero, offered where `GET /accounting/xero/sales.csv` is
allowed (`useOffer`). From and To start on last month, the viewer's own day
(`lastMonth` in `accountingFormat.js`), the account code on 200. Download
saves the file; a range with nothing in it says so and saves nothing; a
refusal (too many rows, or the customers to correct) shows the server's words
as its alert. Two lines of help: import in Xero via
Sales › Invoices › Import, choose "Tax exclusive", approve the drafts; payments
are matched in Xero from the bank feed.
