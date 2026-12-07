"""Sales as Xero imports them: invoices and credit notes, a row per line.

docs/superpowers/specs/2026-11-27-xero-sales-export.md. Xero keeps the books
(bank reconciliation, BAS); the shop invoices here. Xero's invoice import
takes a CSV of its own template, one row per invoice line, imported as drafts.

What Xero holds has to be what the customer was given and what the ledger
posted, to the cent. So each document is the ledger's figures
(`ledger_postings`): what it owes including GST, and its GST. Its rows are the
lines its PDF prints (`printed_lines`), each at its own amount ex GST, and one
more row for whatever of the total they do not itemise — hidden lines, or an
imported header with no lines. GST goes in the TaxAmount column, the
invoice's GST shared over its rows to the cent, so Xero's GST — the figure BAS
reads — is the app's, not Xero's own tenth of each line. Unit amounts are ex
GST: import as "tax exclusive".

A row is a quantity times a unit amount, which Xero rounds to the cent. A line
whose amount no unit amount of four decimals multiplies back to is sent as one
of it, its quantity in the description.

Credit notes go in the same file: Xero reads a negative unit amount on a
positive quantity as a credit note. Customer payments do not: Xero imports
none, and matches them from the bank feed.

A spreadsheet opening the file runs a cell that starts like a formula, so free
text that does is written with an apostrophe in front. A contact's name is not
altered — Xero finds the contact by it — so a file whose contact would run, or
would be filed under another customer of the same name, is refused instead.
"""

import csv
import io
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, selectinload

from app.core import job_totals, payment_terms
from app.core.ledger import CENT, ZERO, money, parse_date
from app.core.ledger_postings import INVOICED_STATUSES, _customer_total
from app.core.printed_lines import described, printable_lines
from app.models.credit_note import CustomerCreditNote
from app.models.customer import Customer
from app.models.job import Job
from app.models.settings import CompanySettings

# Xero's sales invoice template, in its order, as published (Xero help,
# "Import customer invoices", read 2026-11-27). A starred column is required.
HEADER = (
    "*ContactName",
    "EmailAddress",
    "POAddressLine1",
    "POAddressLine2",
    "POAddressLine3",
    "POAddressLine4",
    "POCity",
    "PORegion",
    "POPostalCode",
    "POCountry",
    "*InvoiceNumber",
    "Reference",
    "*InvoiceDate",
    "*DueDate",
    "InventoryItemCode",
    "*Description",
    "*Quantity",
    "*UnitAmount",
    "Discount",
    "*AccountCode",
    "*TaxType",
    "TaxAmount",
    "TrackingName1",
    "TrackingOption1",
    "TrackingName2",
    "TrackingOption2",
    "Currency",
    "BrandingTheme",
)

# Xero recommends no more rows than this in one file.
MAX_ROWS = 500

# Xero's Australian tax rates, by the display names the import matches.
GST_ON_INCOME = "GST on Income"
GST_FREE_INCOME = "GST Free Income"

UNIT = Decimal("0.0001")  # the finest unit amount Xero takes
HALF_CENT = Decimal("0.005")
NOT_ITEMISED = "Included in the invoice total, not itemised"
NOT_ITEMISED_CREDIT = "Included in the credit, not itemised"

# A spreadsheet runs a cell that starts with one of these as a formula.
FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")

_STATES = "NSW|VIC|QLD|SA|WA|TAS|NT|ACT"
_TOWN = re.compile(
    rf"^(?P<city>.+?)\s+(?P<region>{_STATES})\s+(?P<postcode>\d{{4}})$",
    re.IGNORECASE,
)
_ADDRESS_LINES = 4


class TooManyRows(ValueError):
    """More rows than Xero takes in one file."""


class UnsafeContact(ValueError):
    """A customer's name or email that a spreadsheet would run as a formula."""


class SharedContactNames(ValueError):
    """Customers whose invoices Xero would file under one contact."""


@dataclass(frozen=True)
class Contact:
    """The customer as a Xero contact: name, email and postal address."""

    name: str
    email: str = ""
    lines: tuple[str, ...] = ()
    city: str = ""
    region: str = ""
    postcode: str = ""


@dataclass(frozen=True)
class _Part:
    """One row before it is written: a line, or what no line itemises."""

    description: str
    qty: int
    amount: Decimal  # ex GST, to the cent
    gst: Decimal  # the GST in it before the document rounds its GST


def xero_day(day: Optional[date]) -> str:
    """DD/MM/YYYY, as Xero reads an Australian file."""
    return day.strftime("%d/%m/%Y") if day else ""


def _safe_text(value: str) -> str:
    """Free text kept text: one that starts like a formula gets an apostrophe
    in front, which a spreadsheet shows and never runs. Only for words — a
    minus on a figure is its sign."""
    return f"'{value}" if value.startswith(FORMULA_STARTS) else value


def contact(customer, fallback: Optional[str]) -> Contact:
    """The customer master as Xero holds a contact.

    The name as the app keeps it, so every invoice finds the one contact. The
    address is one line of text here; a last part such as "Parramatta NSW
    2150", after a street, is the town, state and postcode, and the rest are
    address lines — four at most, the fourth taking any more.
    """
    if customer is None:
        return Contact(name=fallback or "")
    parts = [
        p.strip() for p in re.split(r"[,\r\n]", customer.address or "") if p.strip()
    ]
    town = _TOWN.match(parts[-1]) if len(parts) > 1 else None
    if town:
        parts = parts[:-1]
    if len(parts) > _ADDRESS_LINES:
        keep = _ADDRESS_LINES - 1
        parts = parts[:keep] + [", ".join(parts[keep:])]
    return Contact(
        name=customer.name or fallback or "",
        email=customer.email or "",
        lines=tuple(parts),
        city=town["city"] if town else "",
        region=town["region"].upper() if town else "",
        postcode=town["postcode"] if town else "",
    )


def _cents(value: Decimal) -> Decimal:
    """To the cent, half a cent up, alike for every amount — so whole cents
    added to a running total move its rounding by exactly that much."""
    hundredths = (value * 100 + Decimal("0.5")).to_integral_value(rounding=ROUND_FLOOR)
    return (hundredths / 100).quantize(CENT)


def _shares(gst: list[Decimal], total: Decimal) -> list[Decimal]:
    """`total`, the document's GST, over its rows in whole cents, exactly.

    Shared by rounding the running total of the rows' own GST, so a document
    whose GST is its lines' (the job's rule) gives each line its own to within
    a cent, a line priced inc GST exactly its own. The job rounds its GST once,
    half a cent away from zero, so its lines' own come to within half a cent
    of it either way. A total the rows do not come to that nearly — a header
    kept from an import, an invoice that charged no GST — is shared in their
    proportion; with no GST in any row, the last takes it.
    """
    if not gst:
        return []
    whole = sum(gst, ZERO)
    if abs(whole - total) > HALF_CENT:
        if whole == ZERO:
            gst = [ZERO] * (len(gst) - 1) + [total]
        else:
            gst = [g * total / whole for g in gst]
    shares, before, running = [], ZERO, ZERO
    for i, g in enumerate(gst):
        running += g
        upto = total if i == len(gst) - 1 else _cents(running)
        shares.append(upto - before)
        before = upto
    return shares


def _unit(qty: int, amount: Decimal) -> Optional[Decimal]:
    """A unit amount of four decimals that `qty` of comes to `amount` once
    Xero rounds it to the cent — nearer than half a cent, so how Xero rounds a
    half does not matter. None when there is none."""
    if qty == 0:
        return None
    near = (amount / qty).quantize(UNIT, rounding=ROUND_HALF_UP)
    best = min((near - UNIT, near, near + UNIT), key=lambda u: abs(qty * u - amount))
    return best if abs(qty * best - amount) < HALF_CENT else None


def _text(value: Decimal, places: Decimal = CENT) -> str:
    """A figure for the file: at least two decimals, no trailing zeros past
    them, never "-0.00"."""
    value = value.quantize(places)
    if value.is_zero():
        return "0.00"
    whole, _, frac = f"{value:f}".partition(".")
    return f"{whole}.{frac.rstrip('0').ljust(2, '0')}"


def _rows(
    head: dict, parts: list[_Part], gst: Decimal, sign: int, credit: bool
) -> list[dict]:
    """A document's rows, signed as Xero reads them.

    `sign` is -1 for a credit note, whose figures the app keeps positive. An
    invoice's unit amounts are positive, a line that takes money off it a
    negative quantity; a credit's unit amounts are negative on positive
    quantities, which is what makes Xero import it as a credit note.
    """
    unit_sign = -1 if credit else 1
    tax_type = GST_ON_INCOME if gst != ZERO else GST_FREE_INCOME
    rows = []
    for part, tax in zip(parts, _shares([sign * p.gst for p in parts], sign * gst)):
        amount = sign * part.amount
        towards = -1 if amount * unit_sign < 0 else 1  # the quantity's sign
        qty = towards * abs(part.qty)
        unit = _unit(qty, amount)
        description = part.description
        if unit is None:
            qty, unit = towards, amount * towards
            description = f"{description} (qty {part.qty})"
        rows.append(
            {
                **head,
                "*Description": _safe_text(description),
                "*Quantity": str(qty),
                "*UnitAmount": _text(unit, UNIT),
                "*TaxType": tax_type,
                "TaxAmount": _text(tax),
            }
        )
    return rows


def _head(
    who: Contact, number: str, reference: str, day, due, account_code: str
) -> dict:
    """What every row of one document repeats. The contact's name and email
    are as the customer master has them (`_check_contacts` refuses one that
    would run as a formula)."""
    lines = list(who.lines) + [""] * (_ADDRESS_LINES - len(who.lines))
    return {
        "*ContactName": who.name,
        "EmailAddress": who.email,
        **{f"POAddressLine{i + 1}": _safe_text(line) for i, line in enumerate(lines)},
        "POCity": _safe_text(who.city),
        "PORegion": who.region,
        "POPostalCode": _safe_text(who.postcode),
        "*InvoiceNumber": number,
        "Reference": _safe_text(reference),
        "*InvoiceDate": xero_day(day),
        "*DueDate": xero_day(due),
        "*AccountCode": account_code,
    }


def _due(job, customer, issued: Optional[date], default_terms) -> Optional[date]:
    """As stamped when the invoice was issued; else as its PDF works it out
    (`pdf._invoice_terms`): the customer's terms from the invoice date."""
    stamped = parse_date(job.invoice_due_date)
    if stamped or issued is None:
        return stamped or issued
    terms = customer.payment_terms if customer else None
    return payment_terms.due_date(issued, terms, default_terms)


def invoice_rows(
    job, customer, account_code: str, default_terms: Optional[str] = None
) -> list[dict]:
    """An invoiced job as Xero's rows: the lines its PDF prints, then the rest
    of its total, to the cent of what the ledger posted for it."""
    owed, gst = _customer_total(job.total_inc, job.total_ex, job.tax)
    printed = printable_lines(job)
    parts = [
        _Part(
            described(it) or "Item",
            int(it.order_qty or 0),
            job_totals.line_total(it),
            job_totals.line_gst(it),
        )
        for it in printed
    ]
    unprinted = [it for it in (job.items or []) if not any(it is p for p in printed)]
    rest = owed - gst - sum((p.amount for p in parts), ZERO)
    unprinted_ex = sum((job_totals.line_total(it) for it in unprinted), ZERO)
    rest_gst = (
        sum((job_totals.line_gst(it) for it in unprinted), ZERO)
        + (rest - unprinted_ex) * job_totals.GST_RATE
    )
    number = job.invoice or job.id
    if rest != ZERO or rest_gst != ZERO or not parts:
        named = NOT_ITEMISED if parts else (job.invoice_desc or f"Invoice {number}")
        parts.append(_Part(named, 1, rest, rest_gst))
    issued = parse_date(job.invoice_date)
    head = _head(
        contact(customer, job.customer_name or job.customer_id),
        number,
        " / ".join(r for r in (job.id, job.cust_ref) if r),
        issued,
        _due(job, customer, issued, default_terms),
        account_code,
    )
    # An invoice for less than nothing (a refund) is a credit to Xero.
    return _rows(head, parts, gst, sign=1, credit=owed < ZERO)


def credit_note_rows(note, job, customer, account_code: str) -> list[dict]:
    """A credit note as Xero's rows: numbered and dated as itself, referring to
    the invoice it credits, its lines — or its amount — negative."""
    owed, gst = money(note.total_inc), money(note.tax)
    parts = [
        _Part(
            described(line) or "Item",
            int(line.qty or 0),
            money(line.total_ex),
            money(line.tax),
        )
        for line in note.lines
    ]
    rest = owed - gst - sum((p.amount for p in parts), ZERO)
    if rest != ZERO or not parts:
        if parts:
            named = NOT_ITEMISED_CREDIT
        else:
            named = " — ".join(r for r in ("Adjustment", note.reason) if r)
        parts.append(_Part(named, 1, rest, rest * job_totals.GST_RATE))
    day = parse_date(note.credit_date)
    head = _head(
        contact(customer, (job.customer_name if job else None) or note.customer_id),
        note.id,
        (job.invoice or job.id) if job else note.job_id,
        day,
        day,
        account_code,
    )
    return _rows(head, parts, gst, sign=-1, credit=owed >= ZERO)


def to_csv(rows: list[dict]) -> str:
    """The file: Xero's header, then the rows."""
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=HEADER, restval="", lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def _invoices(db: Session, date_from: date, date_to: date) -> list:
    """Invoiced jobs dated in the range, as the ledger dates them
    (`parse_date`): ISO, or a day-first date from Jim2. Before the day after
    the last, as a date may carry a time; no day follows `date.max`."""
    in_range = [Job.invoice_date >= date_from.isoformat()]
    if date_to < date.max:
        in_range.append(Job.invoice_date < (date_to + timedelta(days=1)).isoformat())
    candidates = (
        db.query(Job)
        .options(selectinload(Job.items))
        .filter(
            Job.status.in_(INVOICED_STATUSES),
            or_(and_(*in_range), Job.invoice_date.like("%/%")),
        )
    )
    dated = [(parse_date(job.invoice_date), job) for job in candidates]
    return [
        job
        for day, job in sorted(
            dated, key=lambda d: (d[0] or date.min, d[1].invoice or d[1].id)
        )
        if day is not None and date_from <= day <= date_to
    ]


def _credit_notes(db: Session, date_from: date, date_to: date) -> list:
    return (
        db.query(CustomerCreditNote)
        .options(selectinload(CustomerCreditNote.lines))
        .filter(
            CustomerCreditNote.credit_date >= date_from.isoformat(),
            CustomerCreditNote.credit_date <= date_to.isoformat(),
        )
        .order_by(CustomerCreditNote.credit_date, CustomerCreditNote.id)
        .all()
    )


def _added(rows: list[dict], more: list[dict]) -> list[dict]:
    rows = rows + more
    if len(rows) > MAX_ROWS:
        raise TooManyRows(
            f"More than {MAX_ROWS} rows — Xero takes up to {MAX_ROWS} in one "
            "file. Choose a shorter range."
        )
    return rows


def _same_name(name: str) -> str:
    """A contact name as Xero matches one: case and spacing aside."""
    return " ".join(name.split()).casefold()


def _check_contacts(db: Session, written: set[tuple[str, str, str]]) -> None:
    """Refuse a file whose contacts Xero would get wrong; `written` is each
    document's customer id, contact name and email.

    Xero finds the contact by its name, ignoring case, so neither is altered
    here: a name or email that would run as a formula, or a name another
    customer in the master shares, is for the owner to correct in Customers.
    """
    unsafe = sorted(
        {
            cid
            for cid, name, email in written
            if name.startswith(FORMULA_STARTS) or email.startswith(FORMULA_STARTS)
        }
    )
    if unsafe:
        raise UnsafeContact(
            "A customer's name or email starts with =, +, -, @, a tab or a line "
            "break, which a spreadsheet runs as a formula. Xero finds the "
            "contact by its exact name, so it is not changed here: correct it "
            f"in Customers, then export again — {', '.join(unsafe)}."
        )
    master: dict[str, set[str]] = defaultdict(set)
    for cid, name in db.query(Customer.id, Customer.name):
        master[_same_name(name or "")].add(cid)
    shared: dict[str, tuple[str, frozenset[str]]] = {}
    for cid, name, _email in sorted(written):
        key = _same_name(name)
        ids = master.get(key, set()) | {cid}
        if key and len(ids) > 1:
            first, before = shared.get(key, (name, frozenset()))
            shared[key] = (first, before | ids)
    if shared:
        listed = "; ".join(
            f"“{name}” ({', '.join(sorted(ids))})" for name, ids in shared.values()
        )
        raise SharedContactNames(
            "Xero files invoices under one contact per name, whatever its case "
            f"or spacing, so these customers would share one: {listed}. Rename "
            "all but one of each in Customers, then export again."
        )


def sales(db: Session, date_from: date, date_to: date, account_code: str) -> list[dict]:
    """Every invoice dated in the range, then every credit note, as Xero's rows.

    A document of nothing — no total and no GST — posts nothing to the ledger
    and is left out here too. A file whose contacts Xero would get wrong is
    refused (`_check_contacts`).
    """
    default_terms = db.query(CompanySettings.payment_terms_default).limit(1).scalar()
    jobs = _invoices(db, date_from, date_to)
    notes = _credit_notes(db, date_from, date_to)
    credited = {n.job_id for n in notes} - {j.id for j in jobs}
    jobs_by_id = {j.id: j for j in jobs}
    if credited:
        jobs_by_id.update(
            {j.id: j for j in db.query(Job).filter(Job.id.in_(credited)).all()}
        )
    wanted = {j.customer_id for j in jobs} | {n.customer_id for n in notes}
    customers = {
        c.id: c for c in db.query(Customer).filter(Customer.id.in_(wanted - {None}))
    }

    rows: list[dict] = []
    written: set[tuple[str, str, str]] = set()
    for job in jobs:
        owed, gst = _customer_total(job.total_inc, job.total_ex, job.tax)
        if owed == ZERO and gst == ZERO:
            continue
        customer = customers.get(job.customer_id)
        more = invoice_rows(job, customer, account_code, default_terms)
        written |= {
            (job.customer_id, r["*ContactName"], r["EmailAddress"]) for r in more
        }
        rows = _added(rows, more)
    for note in notes:
        if money(note.total_inc) == ZERO and money(note.tax) == ZERO:
            continue
        customer = customers.get(note.customer_id)
        more = credit_note_rows(
            note, jobs_by_id.get(note.job_id), customer, account_code
        )
        written |= {
            (note.customer_id, r["*ContactName"], r["EmailAddress"]) for r in more
        }
        rows = _added(rows, more)
    _check_contacts(db, written)
    return rows
