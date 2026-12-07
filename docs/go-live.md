# Going live: replacing Jim2

The order to take TIG from the demo to running the business on this app. Each
step says who does it. Nothing here needs a developer once the steps marked
"Claude" are done; DEPLOY.md is the deploy runbook these steps lean on.

## 1. Lock it down — you, before any real data

1. **Rotate the database password** in Supabase (it was exposed earlier) and the
   Supabase secret key. Put the new connection strings in the Vercel **API**
   project's environment variables: `DATABASE_URL` (transaction pooler, port
   6543) and `MIGRATION_DATABASE_URL` (session pooler, port 5432).
2. **Upgrade both Vercel projects to Pro.** The free plan is for personal use only.
3. The repository is public. Never put Jim2 exports, customer lists or the
   `crash-reports/` folder in it.

## 2. Start from an empty database — you

The demo data is not to be carried into the real system.

1. Create a new Supabase project in the Sydney region (the cleanest way to
   start empty), and set its connection strings in Vercel as in step 1.1.
2. Redeploy the API (or push to `main`): the build runs the migrations and
   builds every table.
3. In GitHub → Actions → **Migrate database** → Run workflow, tick **create the
   first admin**. It reads the `ADMIN_USERNAME`, `ADMIN_PASSWORD` and
   `ADMIN_EMAIL` repository secrets: set them first (a strong password used
   nowhere else), and **delete them** once the admin exists.
4. Sign in. Admins must use two-factor sign-in: you will be shown a QR code to
   scan with an authenticator app (Google Authenticator, Microsoft
   Authenticator, 1Password…). Have the app ready.

## 3. Company settings — you, about 10 minutes

Admin → Company Settings:

- Company name, **ABN** (a tax invoice without the seller's ABN is not a valid
  tax invoice), address, phone, email, website.
- Bank account (printed on invoices so customers can pay).
- **Invoice prefix and next number**: carry on from Jim2's last invoice number,
  so the series has no overlap and no gap.
- Default payment terms.
- Email (SMTP) for sending invoices and purchase orders. Send one test invoice
  to yourself.

Admin → Users and roles: an account for each person, with the right role.
Admins set up two-factor at their first sign-in; no screen offers it to the
other roles yet.

## 4. Bring the data across from Jim2 — you and Claude

1. Export from Jim2 to CSV: customers, suppliers, stock items (with on-hand
   quantities), and the jobs that are still open or not yet paid. Keep the files
   outside this repository's folder.
2. Admin → Import. For each file, in this order — customers, suppliers, stock,
   jobs — first **Check file (nothing is saved)**. It reports every row it would
   add or change, every problem by row number, and every Jim2 column it does not
   read. Fix the file (or ask Claude to fix the import), check again, then
   **Import**.
3. Compare with Jim2 before going further:
   - number of customers and stock items;
   - total stock on hand;
   - number of open jobs;
   - money owed by customers: Reports → Aged receivables against Jim2's aged
     debtors.
   Home → **Ledger health** must read *in agreement*.

## 5. Books in Xero — you, once, then each period

Once:

- In Xero, note the sales account code (Xero's default is **200 Sales**) and
  check the tax rates are named **GST on Income** and **GST Free Income**.
- Download Xero's invoice import template once (Sales → Invoices → Import →
  Download template file) and compare its header row with the first line of an
  export from this app. If Xero has changed a column name, tell Claude.

Each week or month:

1. Accounts → **Export to Xero**: choose the dates, check the account code,
   download.
2. In Xero: Sales → Invoices → Import → choose the file → **tax exclusive** →
   Import. Invoices and credit notes arrive as drafts: approve them.
3. Customer payments are matched in Xero from the bank feed, as usual in Xero.
   Record them in this app too, against the job or as a remittance, so
   statements and the money owed stay right here.

An invoice number already in Xero is skipped by Xero, so importing an
overlapping period twice does not double it.

## 6. A week alongside Jim2 — you and the team

One or two people put that week's real jobs through this app as well as Jim2:
quote, order, pick (on a phone), despatch, invoice, payment. Each day, compare
the invoices (totals and GST) and the stock counts. Anything wrong: the bug
button (top right, **Report a problem**) sends a report with a screenshot.

Ready to switch when a whole week passes with no problem that stopped work,
and the invoices, GST and stock agree with Jim2.

## 7. Switch over

1. Stop starting new work in Jim2.
2. Import any jobs opened in Jim2 since the main import (Check, then Import).
3. Make sure the invoice next number is past Jim2's last.
4. Keep Jim2 read-only for its history.

## Known limits at this stage

- A paid invoice stays at *Invoiced* until someone moves it to *Paid*
  (automatic Paid is decision S2-08).
- Freight is booked outside the app: enter the carrier and connote at despatch.
  Carrier booking (OpenFreight) comes later.
- Bank reconciliation and BAS lodgement are done in Xero.
- Not yet built: quote revisions, attachments on a job, labour time, email into
  jobs.

## If something goes wrong

- A bad deploy: Vercel → the API project → Deployments → promote the previous
  one. A migration is not undone that way: ask Claude before rolling back a
  deploy that added one.
- A wrong record: everything is on the job's trail (the Activity tab). Ask
  Claude before changing data in the database by hand.
