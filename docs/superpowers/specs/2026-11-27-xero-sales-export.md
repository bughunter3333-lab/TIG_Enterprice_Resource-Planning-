# Export sales to Xero (2026-11-27)

The owner chose Xero to keep the books: bank reconciliation and BAS
lodgement. The shop goes on invoicing here; each period's sales go to Xero as
the CSV its invoice import reads (Xero help, "Import customer invoices", read
2026-11-27). Nothing is sent to Xero directly: the file is downloaded and
imported by hand.

- `GET /accounting/xero/sales.csv?date_from=YYYY-MM-DD&date_to=YYYY-MM-DD&account_code=200`
  (`app/routers/xero.py`, rows built in `app/core/xero_export.py`).
  `require_staff`, like every money read: overseas staff are refused. Dates
  are ISO and both required; a range that ends before it starts is a 400. The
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
  line; a line priced inc GST keeps its own GST. A GST the rows do not come to
  (an imported header) is shared in their proportion.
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
- AccountCode: the one asked for, on every row. InventoryItemCode, tracking,
  currency and branding theme are blank: an item code Xero does not know makes
  it create a stock item.
- An invoice's unit amounts are positive; a line that takes money off it is a
  negative quantity, never a negative unit amount, which Xero reads as a
  credit note. An invoice below zero (a refund) goes as a credit.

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
refusal shows the server's words. Two lines of help: import in Xero via
Sales › Invoices › Import, choose "Tax exclusive", approve the drafts; payments
are matched in Xero from the bank feed.
