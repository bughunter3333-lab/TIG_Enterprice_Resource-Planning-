import csv
import io
from dataclasses import dataclass, field
from fastapi import APIRouter, Depends, UploadFile, File, HTTPException, Query
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction
from typing import Any, Iterator

# Vercel refuses a request body over 4.5 MB with an error page of its own, so
# the limit sits below it and is said in words.
MAX_CSV_BYTES = 4 * 1024 * 1024  # 4 MB


async def _read_csv_file(file: UploadFile) -> bytes:
    data = await file.read()
    if len(data) > MAX_CSV_BYTES:
        raise HTTPException(status_code=413, detail="File too large (max 4 MB)")
    if not file.filename or not file.filename.lower().endswith(".csv"):
        raise HTTPException(status_code=400, detail="Only CSV files are accepted")
    return data


from app.database import get_db
from app.core.dependencies import require_staff
from app.core.ledger import ZERO, money
from app.models.user import User
from app.models.customer import Customer
from app.models.supplier import Supplier
from app.models.inventory import InventoryItem
from app.models.job import Job
from app.models.card_file import CardFile
from app.routers.jobs import VALID_STATUSES

router = APIRouter(prefix="/import", tags=["import"])


# ── Jim2 status translation ───────────────────────────────────────────────────

JIM2_STATUS_MAP = {
    # Jim2 native statuses → TIG system statuses. Booked is an order not yet
    # released (shown Booked, stored New) and Confirmed is released (ORDER);
    # Ready is FINISH marked ready to invoice — TIG's ladder,
    # docs/superpowers/specs/2026-11-07-tig-status-ladder.md.
    "booked": "New",
    "confirmed": "ORDER",
    "active": "In Progress",
    "ready": "Ready",
    "picked": "Picked",
    "inco/pick": "Inco/Pick",
    "inco pick": "Inco/Pick",
    "prodext": "ProdExt",
    "finish": "FINISH",
    "finished": "FINISH",
    "invoice": "INVOICE",
    "invoiced": "INVOICE",
    "paid": "PAID",
    "quote": "QUOTE",
    "order": "ORDER",
    "in progress": "In Progress",
    "proof": "PROOF",
    "print": "PRINT",
    "pick/pack": "Pick/Pack",
    "pick pack": "Pick/Pack",
    "desp/ready": "Desp/Ready",
    "desp ready": "Desp/Ready",
    "cancel": "CANCEL",
    "cancelled": "CANCEL",
    "canceled": "CANCEL",
    "rai.nr": "CANCEL",
    "rai.us": "CANCEL",
    "new": "New",
}

# The job statuses are the jobs router's own (VALID_STATUSES, imported above):
# a copy kept here had no Desp/Ready, so a job waiting for the carrier came in
# as FINISH, ready to invoice.


# Jim2's Priority holds the order category — Normal, Branch or Employee
# (owner decision 2026-11-06, JIM7) — where this app's `priority` is the
# urgency. Any other value is taken as an urgency, as before, rather than
# refusing the row: old data is flagged, not blocked.
_ORDER_CATEGORIES = {"normal": "Normal", "branch": "Branch", "employee": "Employee"}


def priority_and_category(raw: str | None) -> tuple[str, str]:
    """(priority, order_category) from a Jim2 Priority value."""
    value = (raw or "").strip()
    category = _ORDER_CATEGORIES.get(value.lower())
    if category:
        return "Normal", category
    return value or "Normal", "Normal"


def translate_status(raw: str | None) -> str:
    if not raw:
        return "FINISH"
    norm = raw.strip().lower()
    if norm in JIM2_STATUS_MAP:
        return JIM2_STATUS_MAP[norm]
    # Already a valid system status
    for vs in VALID_STATUSES:
        if vs.lower() == norm:
            return vs
    return "FINISH"


# ── Column alias maps ─────────────────────────────────────────────────────────
# Each key is the canonical DB column name.
# Values are the possible CSV header variants after lowercasing + space→underscore.
# Jim2 actual column names are noted in comments.

CUSTOMER_MAP = {
    # Jim2: "Card Code", "Cust#", "Code"
    "id": [
        "id",
        "customer_id",
        "customerid",
        "code",
        "customer_code",
        "account_no",
        "accountno",
        "cust#",
        "cust_no",
        "card_code",
        "card#",
        "cardcode",
    ],
    # Jim2: "Name"
    "name": [
        "name",
        "customer_name",
        "customername",
        "company",
        "company_name",
        "business_name",
        "businessname",
        "trading_name",
    ],
    # Jim2: "Contact Person"
    "contact": [
        "contact",
        "contact_person",
        "contactperson",
        "contact_name",
        "contactname",
        "contact_person",
    ],
    "email": ["email", "email_address", "emailaddress"],
    "phone": ["phone", "phone_number", "phonenumber", "telephone", "tel", "ph"],
    "mobile": ["mobile", "mobile_number", "mobilenumber", "cell", "cellphone"],
    # Jim2: "Postal Address" or multi-field address
    "address": [
        "address",
        "billing_address",
        "billingaddress",
        "street_address",
        "postal_address",
        "postaladdress",
    ],
    "abn": ["abn", "abn_number", "tax_number", "taxnumber", "gst_number"],
    # Jim2: "Card Type"
    "account_type": ["account_type", "accounttype", "type", "card_type", "cardtype"],
    "payment_terms": ["payment_terms", "paymentterms", "terms", "credit_terms"],
    # Jim2: "Credit Limit $"
    "credit_limit": [
        "credit_limit",
        "creditlimit",
        "credit",
        "credit_limit_$",
        "credit_limit$",
    ],
    # Jim2: "Account Manager" / "Acc. Mgr" / "Acc Mgr"
    "account_manager": [
        "account_manager",
        "accountmanager",
        "rep",
        "sales_rep",
        "salesrep",
        "acc_mgr",
        "acc._mgr",
        "acc.mgr",
        "account_mgr",
        "acct_mgr",
    ],
    "status": ["status", "active", "account_status"],
}

SUPPLIER_MAP = {
    "id": [
        "id",
        "supplier_id",
        "supplierid",
        "code",
        "supplier_code",
        "suppliercode",
        "vend#",
        "vendor_code",
        "vendor#",
    ],
    "name": [
        "name",
        "supplier_name",
        "suppliername",
        "company",
        "company_name",
        "vendor_name",
        "vendorname",
    ],
    "contact": ["contact", "contact_person", "contactperson", "contact_name"],
    "email": ["email", "email_address"],
    "phone": ["phone", "phone_number", "telephone", "tel"],
    "address": ["address", "street_address", "supplier_address"],
    "payment_terms": ["payment_terms", "paymentterms", "terms"],
    "currency": ["currency", "currency_code"],
    "status": ["status"],
}

INVENTORY_MAP = {
    # Jim2: "Stock Code"
    "sku": [
        "sku",
        "code",
        "product_code",
        "productcode",
        "item_code",
        "itemcode",
        "part_number",
        "partno",
        "stock_code",
        "stockcode",
    ],
    # Jim2: "ShortDesc" / "Desc" / "Description"
    "name": [
        "name",
        "description",
        "item_name",
        "itemname",
        "product_name",
        "productname",
        "item_description",
        "shortdesc",
        "short_desc",
        "item_desc",
        "desc",
        "title",
    ],
    # Jim2: "StockGroup1"
    "category": [
        "category",
        "product_category",
        "type",
        "group",
        "stockgroup1",
        "stock_group1",
        "stockgroup",
        "stock_group",
        "prod_group",
        "item_group",
    ],
    "supplier": ["supplier", "supplier_name", "vendor", "vendor_name", "supplier_code"],
    # Jim2: "On Hand"
    "stock": [
        "stock",
        "qty",
        "quantity",
        "on_hand",
        "onhand",
        "stock_qty",
        "current_stock",
        "qty_on_hand",
    ],
    # Jim2: "Reorder Level"
    "min_stock": [
        "min_stock",
        "minstock",
        "reorder_level",
        "reorderlevel",
        "reorder",
        "minimum_stock",
        "min_qty",
    ],
    # Jim2: "SupplierPrice" / "Cost Price"
    "unit_cost": [
        "unit_cost",
        "unitcost",
        "cost",
        "buy_price",
        "buyprice",
        "cost_price",
        "costprice",
        "supplierprice",
        "supplier_price",
    ],
    # Jim2: "RRPInc" / "Sell Price"
    "sell_price": [
        "sell_price",
        "sellprice",
        "unit_price",
        "unitprice",
        "price",
        "selling_price",
        "rrpinc",
        "rrp_inc",
        "rrp",
        "retail_price",
    ],
    "location": [
        "location",
        "bin",
        "bin_location",
        "binlocation",
        "warehouse_location",
        "slot",
    ],
    "status": ["status"],
}

JOB_MAP = {
    # Jim2: "Job#"
    "id": [
        "id",
        "job_id",
        "jobid",
        "job_number",
        "jobnumber",
        "job_no",
        "jobno",
        "job#",
    ],
    # Jim2: "Cust#"
    "customer_id": [
        "customer_id",
        "customerid",
        "customer_code",
        "customercode",
        "account_no",
        "cust#",
        "cust_no",
        "card_code",
    ],
    "customer_name": [
        "customer_name",
        "customername",
        "customer",
        "company",
        "client",
        "cust_name",
    ],
    "status": ["status", "job_status"],
    # Jim2: "Inv#"
    "invoice": [
        "invoice",
        "invoice_number",
        "invoicenumber",
        "invoice_no",
        "invoice#",
        "inv#",
        "inv_no",
    ],
    # Jim2: "Inv Date". Without it an imported invoice had no invoice date, and
    # every report that selects by date — the BAS among them — left it out.
    "invoice_date": [
        "invoice_date",
        "invoicedate",
        "inv_date",
        "invdate",
        "date_invoiced",
    ],
    # Jim2: "Date In"
    "date_in": [
        "date_in",
        "datein",
        "date",
        "order_date",
        "orderdate",
        "start_date",
        "date_created",
    ],
    # Jim2: "Date Due"
    "due": [
        "due",
        "due_date",
        "duedate",
        "delivery_date",
        "required_date",
        "date_due",
        "datedue",
    ],
    # Jim2: "Date Out"
    "out": [
        "out",
        "out_date",
        "dispatch_date",
        "dispatched",
        "shipped_date",
        "date_out",
    ],
    "priority": ["priority"],
    "type": ["type", "job_type", "jobtype"],
    # Jim2: "Name" (responsible staff) / "Acc. Mgr"
    "assigned_to": [
        "assigned_to",
        "assignedto",
        "assignee",
        "staff",
        "acc_mgr",
        "acc._mgr",
        "acc.mgr",
        "account_manager",
        "acct_mgr",
        "name",
        "responsible",
    ],
    # Jim2: "Total Ex."
    "total_ex": [
        "total_ex",
        "totalex",
        "subtotal",
        "subtotal_$",
        "amount_ex",
        "net_amount",
        "total_ex.",
        "sub_total",
        "ex_gst",
        "ex_tax",
    ],
    # Jim2: "Tax Paid" / "TaxContent"
    "tax": [
        "tax",
        "gst",
        "tax_amount",
        "tax_$",
        "tax_paid",
        "taxcontent",
        "tax_content",
        "gst_amount",
    ],
    # Jim2: "Total Inc."
    "total_inc": [
        "total_inc",
        "totalinc",
        "total",
        "total_$_(aud)",
        "total_$(aud)",
        "amount_inc",
        "gross_amount",
        "invoice_amount",
        "total_inc.",
        "inc_gst",
        "inc_tax",
        "total_including_tax",
    ],
    # Jim2: "Invoice Paid $"
    "deposit": [
        "deposit",
        "paid",
        "invoice_paid",
        "amount_paid",
        "payment_received",
        "invoice_paid_$",
        "invoice_paid$",
        "paid_$",
    ],
    # Jim2: "Balance Due $"
    "balance_due": [
        "balance_due",
        "balancedue",
        "balance",
        "outstanding",
        "balance_due_$",
        "balance_due$",
        "amount_outstanding",
    ],
    "payment_method": ["payment_method", "paymentmethod", "payment_type"],
    "shipping_address": [
        "shipping_address",
        "shippingaddress",
        "ship_address",
        "delivery_address",
    ],
    "notes": ["notes", "note", "comments", "remarks", "instructions", "job_notes"],
    # Jim2: "Cust Ref#"
    "cust_ref": [
        "cust_ref",
        "custref",
        "cust_ref#",
        "customer_reference",
        "customer_ref",
        "cust_ref_no",
        "po_number",
        "cust_po",
    ],
    # Jim2: "OurRef"
    "our_ref": [
        "our_ref",
        "ourref",
        "our_ref#",
        "our_reference",
        "our_ref_no",
        "internal_ref",
    ],
    # Jim2: "Item Desc" / "Invoice Description"
    "description": [
        "description",
        "desc",
        "desc.",
        "job_description",
        "job_desc",
        "item_desc",
        "invoice_description",
        "invoice_desc",
    ],
    # Jim2: "Ship#"
    "ship_to": ["ship_to", "shipto", "ship#", "ship_no", "ship_code", "shipping_code"],
    # Jim2: "Project#" (not directly in Jim2 job list but used in custom exports)
    "project_no": ["project_no", "projectno", "project#", "project_number", "project"],
    "serial_no": ["serial_no", "serialno", "serial#", "serial_number", "serial"],
    # Jim2: "Name/Contact" (customer contact on job)
    "name_contact": [
        "name_contact",
        "name/contact",
        "contact_name",
        "contactname",
        "customer_contact",
    ],
}

CARD_FILE_MAP = {
    # Jim2 ship card: "Card Code"
    "ship_code": [
        "ship_code",
        "shipcode",
        "ship#",
        "card_code",
        "code",
        "ship_to_code",
        "delivery_code",
    ],
    # Billing customer code: "Cust#" or derived
    "customer_code": [
        "customer_code",
        "cust#",
        "cust_code",
        "account_code",
        "billing_code",
        "customer_id",
    ],
    # Jim2: "Name"
    "company_name": [
        "company_name",
        "name",
        "company",
        "business_name",
        "ship_to_name",
    ],
    # Jim2: "Contact Person"
    "contact_name": ["contact_name", "contact_person", "contact", "contactname"],
    "address1": [
        "address1",
        "address_1",
        "address",
        "street",
        "street_address",
        "postal_address",
        "delivery_address",
    ],
    "address2": ["address2", "address_2", "street2"],
    "suburb": ["suburb", "city", "town", "locality"],
    "state": ["state", "province"],
    "postcode": ["postcode", "post_code", "zip", "zipcode"],
    "country": ["country", "country_code"],
    "phone": ["phone", "telephone", "tel", "ph"],
    "email": ["email", "email_address"],
    "notes": ["notes", "note", "comments"],
}


# ── CSV parsing helpers ───────────────────────────────────────────────────────


def _decode(content: bytes) -> str:
    """The file as text, handling BOM and common encodings."""
    for encoding in ("utf-8-sig", "utf-8", "latin-1", "cp1252"):
        try:
            return content.decode(encoding)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8-sig", errors="replace")


def parse_csv(content: bytes) -> list[dict]:
    """The file's rows under its headers, each as `csv.DictReader` gives one: a
    header given twice, the later column is the one; a short row has None for
    the headers it lacks; cells beyond the headers are listed under None.

    But an empty line is a row of nothing, where DictReader drops it, so every
    row keeps its number (`_data_rows`). Rows are counted, not lines: a quoted
    cell may run over two lines (so not `reader.line_num`).
    """
    reader = csv.reader(io.StringIO(_decode(content)))
    headers = next(reader, None)
    if headers is None:
        return []
    rows = []
    for cells in reader:
        row: dict = dict(zip(headers, cells))
        if len(cells) > len(headers):
            row[None] = cells[len(headers) :]
        else:
            row.update(dict.fromkeys(headers[len(cells) :]))
        rows.append(row)
    return rows


def csv_headers(content: bytes) -> list[str]:
    """The file's column headers as it writes them, rows or no rows."""
    return list(csv.DictReader(io.StringIO(_decode(content))).fieldnames or [])


def _data_rows(rows: list[dict]) -> Iterator[tuple[int, dict]]:
    """(row number, row) for each row that holds data. Blank rows and the `#`
    comment rows Jim2 templates carry are passed over and keep their numbers:
    row 1 is the first row under the headers. Cells beyond the headers are
    data too (`_extra_cells`); empty ones, trailing commas, are not."""
    for i, row in enumerate(rows, 1):
        values = [v for k, v in row.items() if k is not None] + (row.get(None) or [])
        if values and str(values[0]).startswith("#"):
            continue
        if not any(v and str(v).strip() for v in values):
            continue
        yield i, row


def normalise_key(k: str) -> str:
    """Normalise a CSV header to a lookup key: lowercase, spaces→_, strip."""
    return k.strip().lower().replace(" ", "_")


def map_row(row: dict, field_map: dict[str, list[str]]) -> dict:
    """Map CSV row keys to canonical field names using alias map."""
    lowered = {
        normalise_key(k): (v.strip() if isinstance(v, str) else v)
        for k, v in row.items()
        if k is not None  # cells beyond the headers: `_extra_cells`
    }
    result = {}
    for canonical, aliases in field_map.items():
        for alias in aliases:
            if alias in lowered:
                val = lowered[alias]
                result[canonical] = val if val != "" else None
                break
    return result


def iso_date(val) -> str | None:
    """A date as YYYY-MM-DD, whichever way the export wrote it.

    Jim2 exports Australian day-first dates, and the reports compare dates as
    text — so "05/06/2026" stored as-is sorts before "2025-07-01" and falls out
    of every date range. Anything unreadable is left empty rather than guessed.
    """
    from app.core.ledger import parse_date

    parsed = parse_date(val)
    return parsed.isoformat() if parsed else None


def safe_float(val, default: float = 0.0) -> float:
    try:
        return (
            float(str(val).replace(",", "").replace("$", "").strip())
            if val
            else default
        )
    except (ValueError, TypeError):
        return default


def safe_int(val, default: int = 0) -> int:
    try:
        return int(float(str(val).replace(",", "").strip())) if val else default
    except (ValueError, TypeError):
        return default


# ── The report: what an import did, or what a check says it would do ─────────
# docs/superpowers/specs/2026-11-27-import-check.md

_SKIPPED = "a row without it is skipped"

# The columns each import needs: (the fields any one of which will do, the
# column as the report names it, what happens to a file without it).
CUSTOMER_NEEDS = (
    (
        ("id",),
        "Card Code / Cust#",
        "without it each customer is given a code by its row number "
        "(CUST-IMP-0001), so importing the file again matches rows, not customers",
    ),
    (("name",), "Name", _SKIPPED),
)
SUPPLIER_NEEDS = (
    (
        ("id",),
        "Vend# / Supplier Code",
        "without it each supplier is given a code by its row number "
        "(SUP-IMP-0001), so importing the file again matches rows, not suppliers",
    ),
    (("name",), "Name", _SKIPPED),
)
INVENTORY_NEEDS = (
    (("sku",), "Stock Code", _SKIPPED),
    (("name",), "ShortDesc / Description", _SKIPPED),
)
JOB_NEEDS = (
    (
        ("id",),
        "Job#",
        "without it each job is given a number by its row number (IMP-000001), "
        "so importing the file again matches rows, not jobs",
    ),
    (
        ("customer_id",),
        "Cust#",
        "without it a job goes on the customer UNKNOWN, and is skipped when "
        "there is none",
    ),
    (("status",), "Status", "without it every job comes in as FINISH"),
)
CARD_FILE_NEEDS = ((("ship_code",), "Card Code / Ship#", _SKIPPED),)


@dataclass
class _Tally:
    """What an import does with its rows, counted as it goes."""

    read: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0
    errors: list[dict] = field(default_factory=list)

    def refuse(self, row: int, reason: str) -> None:
        self.errors.append({"row": row, "error": reason})
        self.skipped += 1


def _column_report(
    headers: list[str], field_map: dict[str, list[str]], needs: tuple
) -> dict:
    """The file's columns against what the import reads, as `map_row` reads.

    Unrecognised: no field has the header among its names, so the import never
    looks at it. Unread: a field has it, but reads another of its names that
    the file also has (Jim2's job list has Name and Acc. Mgr; Acc. Mgr is read
    for the person). Missing: a column the import needs that the file lacks.
    """
    # A later column of the same name is the one read, as in `map_row`.
    position_of = {}
    for position, header in enumerate(headers):
        if normalise_key(header or ""):
            position_of[normalise_key(header)] = position
    fields_of: dict[str, list[str]] = {}
    for canonical, aliases in field_map.items():
        for alias in aliases:
            fields_of.setdefault(alias, []).append(canonical)
    read_from = {
        canonical: key
        for canonical, aliases in field_map.items()
        for key in [next((a for a in aliases if a in position_of), None)]
        if key is not None
    }
    read = set(read_from.values())

    unrecognised, unread = [], []
    for position, header in enumerate(headers):
        key = normalise_key(header or "")
        if not key:
            continue
        if key not in fields_of:
            unrecognised.append(header)
        elif key not in read or position_of[key] != position:
            name = fields_of[key][0]
            unread.append(
                {
                    "column": header,
                    "field": name,
                    "read_instead": headers[position_of[read_from[name]]],
                }
            )
    missing = [
        {"column": label, "why": why}
        for fields, label, why in needs
        if not any(f in read_from for f in fields)
    ]
    return {
        "unrecognised_columns": unrecognised,
        "unread_columns": unread,
        "missing_columns": missing,
    }


def _report(
    tally: _Tally,
    *,
    check: bool,
    save_error: str | None,
    content: bytes,
    field_map: dict[str, list[str]],
    needs: tuple,
) -> dict:
    """One report for an import and for its check: the same rows counted the
    same way, every error by its row, and the file's columns."""
    return {
        "check": check,
        "rows_read": tally.read,
        "inserted": tally.inserted,
        "updated": tally.updated,
        "skipped": tally.skipped,
        "errors": tally.errors,
        "save_error": save_error,
        **_column_report(csv_headers(content), field_map, needs),
    }


def _finish(db: Session, outer: SessionTransaction, *, check: bool) -> str | None:
    """End an import. The import commits; a check writes what the import would
    write, so the database refuses what it would refuse, and takes all of it
    back — rows, numbers, ledger entries, stock. A check never commits."""
    if not check:
        outer.commit()
        db.commit()
        return None
    try:
        db.flush()
    # psycopg2 refuses some values (a NUL in text) with a ValueError of its own.
    except (SQLAlchemyError, ValueError) as exc:
        outer.rollback()
        return (
            "the database would refuse the file as a whole, so nothing would "
            f"be saved: {_database_says(exc)}"
        )
    outer.rollback()
    return None


def _database_says(exc: Exception) -> str:
    return str(getattr(exc, "orig", None) or exc).splitlines()[0]


def _why_refused(exc: Exception) -> str:
    """A refused row's reason, as the error that refused it says it."""
    if isinstance(exc, SQLAlchemyError):
        return f"the database refused it: {_database_says(exc)}"
    reason = exc.detail if isinstance(exc, HTTPException) else exc
    if isinstance(reason, dict):  # a repeat names the job it repeats
        reason = reason.get("message", reason)
    return str(reason)


def _too_long(model, data: dict) -> str | None:
    """Each text too long for its column. Postgres refuses one at the commit,
    and took every other row of the file with it; SQLite stores it, so a check
    on it would have said nothing."""
    columns = model.__table__.columns
    over = [
        f"{key.replace('_', ' ')} is {len(value)} characters; it holds at most "
        f"{columns[key].type.length}"
        for key, value in data.items()
        if isinstance(value, str)
        and key in columns
        and getattr(columns[key].type, "length", None)
        and len(value) > columns[key].type.length
    ]
    return "; ".join(over) or None


def _holds_nul(data: dict) -> str | None:
    """Each text holding a NUL character. Postgres refuses one at the save —
    psycopg2 with a ValueError, not a database error, so a check answered a
    500 — and took every other row of the file with it; SQLite stores it."""
    nul = [
        f"{key.replace('_', ' ')} holds a NUL (0x00) character"
        for key, value in data.items()
        if isinstance(value, str) and "\x00" in value
    ]
    return "; ".join(nul) or None


def _extra_cells(row: dict) -> str | None:
    """A row with more cells than the headers, the extra ones holding data: an
    unquoted comma in a name moves every cell after it a column over. Empty
    ones (trailing commas) are nothing, and the row imports."""
    extra = row.get(None) or []
    if not any(cell.strip() for cell in extra):
        return None
    cells = "cell" if len(extra) == 1 else "cells"
    return f"row has {len(extra)} more {cells} than the header (an unquoted comma?)"


def _repeated(what: str, code: str, first_row: int) -> str:
    """A code the file adds and then gives again. The second was added beside
    the first, and the database refused both at the commit, with every other
    row. A code already saved is not one: each row that gives it updates it,
    and the last row's values stand."""
    return f"{what} {code} is on row {first_row} of this file already"


# ── Download CSV templates ────────────────────────────────────────────────────


@router.get("/template/{entity}")
def download_template(entity: str, _: User = Depends(require_staff)):
    templates = {
        "customers": (
            "id,name,contact,email,phone,mobile,address,abn,account_type,payment_terms,credit_limit,account_manager,status\n"
            "CUST001,Acme Corporation,John Smith,john@acme.com,02 9999 0001,0400 000 001,"
            '"123 Example St, Sydney NSW 2000",12 345 678 901,Account,Net 30,5000,Jane Manager,Active\n'
            "\n"
            "# Jim2 tip: export CardFile list from Jim2 — column 'Card Code' maps to id, 'Acc. Mgr' maps to account_manager"
        ),
        "suppliers": (
            "id,name,contact,email,phone,address,payment_terms,currency,status\n"
            "SUP001,Example Supplier,Jane Contact,jane@supplier.com,02 8888 0001,"
            '"456 Supplier Rd, Melbourne VIC 3000",Net 30,AUD,Active'
        ),
        "inventory": (
            "sku,name,category,supplier,stock,min_stock,unit_cost,sell_price,location,status\n"
            "SKU001,Sample T-Shirt,Apparel,SUP001,100,20,12.50,25.00,A-01-1,Active\n"
            "\n"
            "# Jim2 tip: use 'Stock Code','ShortDesc','StockGroup1','On Hand','Cost Price','RRPInc'"
        ),
        "jobs": (
            "Job#,Cust#,Status,Inv#,Date In,Date Due,Ship#,Cust Ref#,OurRef,Item Desc,"
            "Name/Contact,Total Ex.,Tax,Total Inc.,Invoice Paid $,Balance Due $,Acc. Mgr,Notes\n"
            "100001,RESP.HO,Finish,INV-001,01/06/2025,15/06/2025,RESP.SYD,PO-1234,David,Polos,"
            "Jane Smith,100.00,10.00,110.00,110.00,0.00,John Manager,Rush order\n"
            "\n"
            "# Directly paste a Jim2 Job List export CSV — all Jim2 column names are recognised automatically"
        ),
        "card_files": (
            "ship_code,customer_code,company_name,contact_name,address1,address2,suburb,state,postcode,country,phone,email,notes\n"
            'RESP.SYD,RESP.HO,Respite Care Sydney,Jane Smith,"Level 3, 100 Market St",,Sydney,NSW,2000,AU,02 9000 0001,sydney@resp.com.au,\n'
            "\n"
            "# Jim2 tip: export CardFile list filtering by Ship# cards — 'Card Code' maps to ship_code"
        ),
    }
    if entity not in templates:
        raise HTTPException(status_code=404, detail="Unknown entity type")
    from fastapi.responses import Response

    return Response(
        content=templates[entity],
        media_type="text/csv",
        headers={
            "Content-Disposition": f"attachment; filename={entity}_import_template.csv"
        },
    )


# ── Import endpoints ──────────────────────────────────────────────────────────


# Every import takes `?check=true`: the same run, row by row, rolled back at
# the end instead of committed, answering the same report
# (docs/superpowers/specs/2026-11-27-import-check.md).
_CHECK = Query(False, description="Check the file: run the import, save nothing")


@router.post("/customers")
async def import_customers(
    file: UploadFile = File(...),
    check: bool = _CHECK,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
):
    content = await _read_csv_file(file)
    tally = _Tally()
    seen: dict[str, int] = {}
    outer = db.begin_nested()

    for i, row in _data_rows(parse_csv(content)):
        tally.read += 1
        try:
            extra = _extra_cells(row)
            if extra:
                tally.refuse(i, extra)
                continue
            mapped = map_row(row, CUSTOMER_MAP)
            if not mapped.get("name"):
                tally.refuse(i, "Missing required field: name")
                continue

            cust_id = mapped.get("id") or f"CUST-IMP-{i:04d}"
            if cust_id in seen:
                tally.refuse(i, _repeated("Customer code", cust_id, seen[cust_id]))
                continue
            existing = db.query(Customer).filter(Customer.id == cust_id).first()

            data: dict[str, Any] = {
                "id": cust_id,
                "name": mapped.get("name"),
                "contact": mapped.get("contact"),
                "email": mapped.get("email"),
                "phone": mapped.get("phone"),
                "mobile": mapped.get("mobile"),
                "address": mapped.get("address"),
                "abn": mapped.get("abn"),
                "account_type": mapped.get("account_type") or "Account",
                "payment_terms": mapped.get("payment_terms") or "Net 30",
                "credit_limit": safe_float(mapped.get("credit_limit")),
                "account_manager": mapped.get("account_manager"),
                "status": mapped.get("status") or "Active",
            }
            refused = _too_long(Customer, data) or _holds_nul(data)
            if refused:
                tally.refuse(i, refused)
                continue

            if existing:
                for k, v in data.items():
                    if k != "id" and v is not None:
                        setattr(existing, k, v)
                tally.updated += 1
            else:
                db.add(Customer(**data))
                tally.inserted += 1
                seen[cust_id] = i
        except Exception as e:
            tally.refuse(i, str(e))

    save_error = _finish(db, outer, check=check)
    return _report(
        tally,
        check=check,
        save_error=save_error,
        content=content,
        field_map=CUSTOMER_MAP,
        needs=CUSTOMER_NEEDS,
    )


@router.post("/suppliers")
async def import_suppliers(
    file: UploadFile = File(...),
    check: bool = _CHECK,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
):
    content = await _read_csv_file(file)
    tally = _Tally()
    seen: dict[str, int] = {}
    outer = db.begin_nested()

    for i, row in _data_rows(parse_csv(content)):
        tally.read += 1
        try:
            extra = _extra_cells(row)
            if extra:
                tally.refuse(i, extra)
                continue
            mapped = map_row(row, SUPPLIER_MAP)
            if not mapped.get("name"):
                tally.refuse(i, "Missing required field: name")
                continue

            sup_id = mapped.get("id") or f"SUP-IMP-{i:04d}"
            if sup_id in seen:
                tally.refuse(i, _repeated("Supplier code", sup_id, seen[sup_id]))
                continue
            existing = db.query(Supplier).filter(Supplier.id == sup_id).first()

            data: dict[str, Any] = {
                "id": sup_id,
                "name": mapped.get("name"),
                "contact": mapped.get("contact"),
                "email": mapped.get("email"),
                "phone": mapped.get("phone"),
                "address": mapped.get("address"),
                "payment_terms": mapped.get("payment_terms") or "Net 30",
                "currency": mapped.get("currency") or "AUD",
                "status": mapped.get("status") or "Active",
            }
            refused = _too_long(Supplier, data) or _holds_nul(data)
            if refused:
                tally.refuse(i, refused)
                continue

            if existing:
                for k, v in data.items():
                    if k != "id" and v is not None:
                        setattr(existing, k, v)
                tally.updated += 1
            else:
                db.add(Supplier(**data))
                tally.inserted += 1
                seen[sup_id] = i
        except Exception as e:
            tally.refuse(i, str(e))

    save_error = _finish(db, outer, check=check)
    return _report(
        tally,
        check=check,
        save_error=save_error,
        content=content,
        field_map=SUPPLIER_MAP,
        needs=SUPPLIER_NEEDS,
    )


@router.post("/inventory")
async def import_inventory(
    file: UploadFile = File(...),
    check: bool = _CHECK,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
):
    content = await _read_csv_file(file)
    tally = _Tally()
    seen: dict[str, int] = {}
    outer = db.begin_nested()

    for i, row in _data_rows(parse_csv(content)):
        tally.read += 1
        try:
            extra = _extra_cells(row)
            if extra:
                tally.refuse(i, extra)
                continue
            mapped = map_row(row, INVENTORY_MAP)
            if not mapped.get("sku") or not mapped.get("name"):
                tally.refuse(i, "Missing required fields: sku or name")
                continue
            if mapped["sku"] in seen:
                tally.refuse(
                    i, _repeated("Stock code", mapped["sku"], seen[mapped["sku"]])
                )
                continue

            existing = (
                db.query(InventoryItem)
                .filter(InventoryItem.sku == mapped["sku"])
                .first()
            )

            data: dict[str, Any] = {
                "sku": mapped["sku"],
                "name": mapped["name"],
                "category": mapped.get("category"),
                "supplier": mapped.get("supplier"),
                "stock": safe_int(mapped.get("stock")),
                "min_stock": safe_int(mapped.get("min_stock")),
                "unit_cost": safe_float(mapped.get("unit_cost")),
                "sell_price": safe_float(mapped.get("sell_price")),
                "location": mapped.get("location"),
                "status": mapped.get("status") or "Active",
            }
            refused = _too_long(InventoryItem, data) or _holds_nul(data)
            if refused:
                tally.refuse(i, refused)
                continue

            if existing:
                for k, v in data.items():
                    if k != "sku" and v is not None:
                        setattr(existing, k, v)
                tally.updated += 1
            else:
                db.add(InventoryItem(**data))
                tally.inserted += 1
                seen[mapped["sku"]] = i
        except Exception as e:
            tally.refuse(i, str(e))

    save_error = _finish(db, outer, check=check)
    return _report(
        tally,
        check=check,
        save_error=save_error,
        content=content,
        field_map=INVENTORY_MAP,
        needs=INVENTORY_NEEDS,
    )


# What an issued invoice says, by the name a refusal gives it. An import does
# not change these on an invoiced job: the invoice is posted and owed as it
# stands, and setting them by hand re-posted nothing and left the customer's
# balance at the old figure.
_INVOICE_FACTS = {
    "customer_id": "customer",
    "invoice": "invoice number",
    "invoice_date": "invoice date",
    "total_ex": "total ex GST",
    "tax": "GST",
    "total_inc": "total",
}


def _refuse_rewriting_an_invoice(job: Job, data: dict) -> None:
    """An invoiced job may take payments from an import, and go from INVOICE to
    PAID; nothing else about its invoice changes. Unprinting is the way back."""
    status = data["status"]
    if status != job.status and (job.status, status) != ("INVOICE", "PAID"):
        raise ValueError(
            f"job {job.id} is already invoiced ({job.status}); an import cannot "
            f"move it to {status}"
        )
    changed = []
    for key, name in _INVOICE_FACTS.items():
        new = data.get(key)
        if new is None:
            continue
        old = getattr(job, key)
        if key in ("total_ex", "tax", "total_inc"):
            differs = money(old) != money(new)
        else:
            differs = (old or "") != new
        if differs:
            changed.append(name)
    if changed:
        raise ValueError(
            f"job {job.id} is already invoiced ({job.status}); an import cannot "
            f"change its {', '.join(changed)}. Unprint it in the app first."
        )


_TOTALS = ("total_ex", "tax", "total_inc")


def _carried_total(mapped: dict, key: str) -> float | None:
    """A header total as the file gives it; None where the file does not say.

    A missing column read as 0.00, which was written over the job's total and
    refused as a disagreement with its lines or its other parts (F04).
    """
    return safe_float(mapped[key]) if mapped.get(key) is not None else None


def _require_header_agrees(data: dict) -> None:
    """The header's parts add up: total inc GST is total ex GST plus GST.

    A row carrying only a total has no parts to compare, and a part the file
    does not carry is not compared. One whose parts disagree was taken as it
    stood, and invoiced at the inc figure (F04).
    """
    if any(data.get(k) is None for k in _TOTALS):
        return
    ex, tax, inc = (money(data[k]) for k in _TOTALS)
    if (ex or tax) and ex + tax != inc:
        raise ValueError(
            f"job {data['id']}: total ex GST ${ex} plus GST ${tax} is not its "
            f"total ${inc}"
        )


def _refuse_retotalling_lines(job: Job, data: dict) -> None:
    """A job with lines totals its lines; an import does not overwrite that.

    A row for an app job with $330 of lines, saying $1.10, used to overwrite
    the header — and the next invoice billed $1.10 (F04). Only the totals the
    file carries are compared: a file without them says nothing about them.
    """
    differs = [
        k
        for k in _TOTALS
        if data.get(k) is not None and money(getattr(job, k)) != money(data[k])
    ]
    if differs:
        says = ", ".join(f"{_INVOICE_FACTS[k]} ${money(data[k])}" for k in differs)
        raise ValueError(
            f"job {job.id} has lines totalling ${money(job.total_inc)}; the "
            f"import says {says}. Its total is its lines' — change the lines in "
            "the app."
        )


def _import_job_row(
    db: Session, data: dict, existing, user: User, *, paid: float | None
) -> None:
    """Write one imported job, its status through the shared transition.

    The import used to set the status like any other column, so an imported
    invoice posted nothing and was owed by nobody until a backfill, and an
    imported order reserved nothing. Now the job lands as it would have got
    there: off the ladder (it is history, not a step someone picks) and without
    a credit check (the shop took the order long ago).

    `paid` is what Jim2 says has been paid (Invoice Paid $). It was written
    onto the job as its deposit, so an imported paid invoice was posted to
    receivables with no payment against it: the ledger said it was owed while
    the customer's balance said it was not. It is a payment now, taken as the
    app takes one (`_take_payment`), for whatever the job does not already
    have recorded against it. None — a file without the column — leaves the
    payments as they are.
    """
    from app.core import invoice_numbers
    from app.routers.jobs import (
        _DEPLETED_STATUSES,
        PORTAL_ITEM_NO,
        _apply_status_transition,
        _recalculate_customer_balance,
        _require_not_a_repeat,
        _require_own_logos,
        _settle_money,
        _system_comment,
        _take_payment,
    )

    status = data["status"]
    if status in _DEPLETED_STATUSES and not (data.get("invoice") or "").strip():
        raise ValueError("an invoiced job needs its invoice number (Inv#)")
    holder = invoice_numbers.typed_holder(
        db, data.get("invoice"), except_job_id=data["id"]
    )
    if holder is not None:
        raise ValueError(f"invoice number {data['invoice']} is already on job {holder}")

    already = money(existing.deposit) if existing is not None else ZERO
    paid = already if paid is None else money(paid)
    # The job's own total where the file does not carry one (F04).
    total = money(
        data["total_inc"]
        if data["total_inc"] is not None
        else existing.total_inc if existing is not None else 0
    )
    if status == "CANCEL" and paid > already:
        raise ValueError(
            f"job {data['id']} is cancelled but shows ${paid} paid; a payment "
            "is not taken on a cancelled job"
        )
    # Credit notes applied here settle an invoice as payments do: Jim2 knows
    # nothing of them, so its paid amount plus this credit must fit the total
    # (docs/superpowers/specs/2026-11-09-returns-credit-notes.md).
    credited = money(existing.credited) if existing is not None else ZERO
    if status == "PAID" and paid + credited != total:
        raise ValueError(
            f"job {data['id']} is PAID but its paid amount (${paid})"
            + (f" and the ${credited} credited here" if credited else "")
            + f" is not its total (${total}); import it as INVOICE with what was paid"
        )
    if paid + credited > total:
        raise ValueError(
            f"job {data['id']} shows ${paid} paid"
            + (f" and ${credited} is credited here" if credited else "")
            + f" on a total of ${total}"
        )
    _require_header_agrees(data)
    if existing is not None and existing.status in _DEPLETED_STATUSES:
        _refuse_rewriting_an_invoice(existing, data)
    if existing is not None and existing.items:
        _refuse_retotalling_lines(existing, data)
    if paid < already:
        raise ValueError(
            f"payments of ${already} are already recorded on job {data['id']}; "
            f"the import says ${paid}. Take a payment back in the app."
        )
    if existing is not None and existing.item_no == PORTAL_ITEM_NO:
        # A portal order rewritten by a re-import — its order number or its
        # customer — is checked as a PATCH is: one booked a repeat (F01).
        _require_not_a_repeat(
            db,
            data["customer_id"],
            existing.item_no,
            data["serial_no"] if data.get("serial_no") else existing.serial_no,
            job_id=existing.id,
        )
    if existing is not None and data["customer_id"] != existing.customer_id:
        # Moved to another customer with the first one's logo lines (F09).
        _require_own_logos(db, existing, data["customer_id"])

    # An invoice date belongs to an invoiced job. Written onto a FINISH job it
    # outlived an unprint, and invoicing again kept the old date, so the sale
    # landed in the wrong BAS period (F33). A total the file does not carry is
    # not written: it is not a zero (F04).
    skip = (
        {"id", "status"}
        | (set() if status in _DEPLETED_STATUSES else {"invoice_date"})
        | {k for k in _TOTALS if data.get(k) is None}
    )
    fields = {k: v for k, v in data.items() if k not in skip}
    if existing:
        job = existing
        for k, v in fields.items():
            if v is not None:
                setattr(job, k, v)
    else:
        job = Job(id=data["id"], status="QUOTE", created_by_user_id=user.id, **fields)
        # Every job's trail says how it was made (F28).
        opening = _system_comment(job, "Imported from Jim2", by=user)
        opening.status = status
        job.comments.append(opening)
        db.add(job)
        db.flush()
    # What is owed follows from the total and the payments recorded, as on
    # every other write; an imported invoice dated by Jim2 is not re-stamped.
    _settle_money(job)
    # Taken before the move, while the job still owes it: a job lands in PAID
    # with its payment already against it.
    if paid > already:
        _take_payment(
            job,
            db,
            user,
            amount=float(paid - already),
            method=data.get("payment_method") or "Account",
            reference="Jim2 import",
            received_date=data.get("invoice_date"),
            notes="Paid amount on the imported Jim2 job list",
        )
    _apply_status_transition(job, status, db, by=user, ladder=False, credit=False)
    _recalculate_customer_balance(job.customer_id, db)


def _no_such_customer(db: Session, customer_id: str, given: bool) -> str | None:
    """A job's customer must be one the system has: Postgres refuses any other
    at the row's flush (the foreign key), and SQLite stores it."""
    if db.get(Customer, customer_id) is not None:
        return None
    if not given:
        return "no Cust# on the row, and there is no customer UNKNOWN to put it on"
    return (
        f"customer {customer_id} is not in the system: import the customers "
        "first, or correct the Cust#"
    )


@router.post("/jobs")
async def import_jobs(
    file: UploadFile = File(...),
    check: bool = _CHECK,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    from app.core import invoice_numbers

    content = await _read_csv_file(file)
    tally = _Tally()
    # The number sequence once, first: rows that invoice take it after their
    # job otherwise (app/core/row_locks.py). An import is run on its own. Taken
    # before any savepoint, which would let it go on a rollback.
    invoice_numbers._lock_sequence(db)
    outer = db.begin_nested()

    for i, row in _data_rows(parse_csv(content)):
        tally.read += 1
        try:
            extra = _extra_cells(row)
            if extra:
                tally.refuse(i, extra)
                continue
            mapped = map_row(row, JOB_MAP)
            if not mapped.get("customer_name") and not mapped.get("customer_id"):
                tally.refuse(i, "Missing customer_name or Cust#")
                continue

            job_id = str(mapped.get("id") or f"IMP-{i:06d}")
            cust_id = mapped.get("customer_id") or "UNKNOWN"

            status = translate_status(mapped.get("status"))
            priority, order_category = priority_and_category(mapped.get("priority"))

            total_ex = _carried_total(mapped, "total_ex")
            tax = _carried_total(mapped, "tax")
            total_inc = _carried_total(mapped, "total_inc")
            # If total_inc missing but total_ex present, derive it
            if not total_inc and total_ex and total_ex > 0:
                total_inc = round(total_ex + (tax or 0), 2)
            # And the GST, from the two totals that are there: the only figure
            # that agrees with them (F04).
            if tax is None and total_ex is not None and total_inc is not None:
                tax = round(total_inc - total_ex, 2)
            # Taken as a payment, not written onto the job; what is still owed
            # follows from it (`_import_job_row`). None: the file does not say.
            paid = (
                safe_float(mapped["deposit"])
                if mapped.get("deposit") is not None
                else None
            )

            existing = db.query(Job).filter(Job.id == job_id).first()

            data: dict[str, Any] = {
                "id": job_id,
                "customer_id": cust_id,
                "customer_name": mapped.get("customer_name") or cust_id,
                "status": status,
                "invoice": mapped.get("invoice"),
                "invoice_date": iso_date(mapped.get("invoice_date")),
                "date_in": mapped.get("date_in"),
                "due": mapped.get("due"),
                "out": mapped.get("out"),
                "priority": priority,
                "order_category": order_category,
                "type": mapped.get("type") or "Standard",
                "assigned_to": mapped.get("assigned_to"),
                "total_ex": total_ex,
                "tax": tax,
                "total_inc": total_inc,
                "payment_method": mapped.get("payment_method") or "Account",
                "shipping_address": mapped.get("shipping_address"),
                "notes": mapped.get("notes"),
                # Jim2-specific fields
                "cust_ref": mapped.get("cust_ref"),
                "our_ref": mapped.get("our_ref"),
                "description": mapped.get("description"),
                "ship_to": mapped.get("ship_to"),
                "project_no": mapped.get("project_no"),
                "serial_no": mapped.get("serial_no"),
                "name_contact": mapped.get("name_contact"),
            }
            refused = (
                _too_long(Job, data)
                or _holds_nul(data)
                or _no_such_customer(db, cust_id, given=bool(mapped.get("customer_id")))
            )
            if refused:
                tally.refuse(i, refused)
                continue

            # A savepoint per row, so a row that is refused takes nothing of
            # itself into the commit — and nothing of the rows before it out.
            # Whatever refuses it: the database refusing a row, left unrolled,
            # refused every row after it and the commit (a 500), and anything
            # else left the half-written row in the commit.
            savepoint = db.begin_nested()
            try:
                _import_job_row(db, data, existing, current_user, paid=paid)
                savepoint.commit()
            except Exception as exc:
                savepoint.rollback()
                tally.refuse(i, _why_refused(exc))
                continue
            if existing:
                tally.updated += 1
            else:
                tally.inserted += 1
        except Exception as e:
            tally.refuse(i, str(e))

    save_error = _finish(db, outer, check=check)
    return _report(
        tally,
        check=check,
        save_error=save_error,
        content=content,
        field_map=JOB_MAP,
        needs=JOB_NEEDS,
    )


@router.post("/card-files")
async def import_card_files(
    file: UploadFile = File(...),
    check: bool = _CHECK,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
):
    """Import ship-to addresses (Jim2 CardFile export for delivery cards)."""
    content = await _read_csv_file(file)
    tally = _Tally()
    seen: dict[str, int] = {}
    outer = db.begin_nested()

    for i, row in _data_rows(parse_csv(content)):
        tally.read += 1
        try:
            extra = _extra_cells(row)
            if extra:
                tally.refuse(i, extra)
                continue
            mapped = map_row(row, CARD_FILE_MAP)
            ship_code = mapped.get("ship_code")
            if not ship_code:
                tally.refuse(i, "Missing ship_code / Card Code")
                continue
            if ship_code in seen:
                tally.refuse(i, _repeated("Ship code", ship_code, seen[ship_code]))
                continue

            # Derive customer_code from ship_code prefix if not supplied
            customer_code = mapped.get("customer_code")
            if not customer_code:
                prefix = ship_code.split(".")[0]
                customer_code = prefix + ".HO"  # best guess

            existing = (
                db.query(CardFile).filter(CardFile.ship_code == ship_code).first()
            )

            data: dict[str, Any] = {
                "ship_code": ship_code,
                "customer_code": customer_code,
                "company_name": mapped.get("company_name"),
                "contact_name": mapped.get("contact_name"),
                "address1": mapped.get("address1"),
                "address2": mapped.get("address2"),
                "suburb": mapped.get("suburb"),
                "state": mapped.get("state"),
                "postcode": mapped.get("postcode"),
                "country": mapped.get("country") or "AU",
                "phone": mapped.get("phone"),
                "email": mapped.get("email"),
                "notes": mapped.get("notes"),
            }
            refused = _too_long(CardFile, data) or _holds_nul(data)
            if refused:
                tally.refuse(i, refused)
                continue

            if existing:
                for k, v in data.items():
                    if k != "ship_code" and v is not None:
                        setattr(existing, k, v)
                tally.updated += 1
            else:
                db.add(CardFile(**data))
                tally.inserted += 1
                seen[ship_code] = i
        except Exception as e:
            tally.refuse(i, str(e))

    save_error = _finish(db, outer, check=check)
    return _report(
        tally,
        check=check,
        save_error=save_error,
        content=content,
        field_map=CARD_FILE_MAP,
        needs=CARD_FILE_NEEDS,
    )


@router.post("/preview")
async def preview_csv(file: UploadFile = File(...), _: User = Depends(require_staff)):
    """Return first 10 rows + detected columns + auto-detected entity type."""
    content = await _read_csv_file(file)
    rows = parse_csv(content)
    # Skip comment/blank rows for preview
    data_rows = [
        r
        for r in rows
        if any(v and str(v).strip() for v in r.values())
        and not (list(r.values()) and str(list(r.values())[0]).startswith("#"))
    ]
    # The header line, not a row's keys: cells past the header sit under None.
    columns = list(dict.fromkeys(csv_headers(content)))

    # Auto-detect entity type from column names
    col_set = {normalise_key(c) for c in columns}
    detected = "unknown"
    if any(c in col_set for c in ("job#", "job_id", "job_no")):
        detected = "jobs"
    elif any(c in col_set for c in ("stock_code", "sku", "shortdesc")):
        detected = "inventory"
    elif any(c in col_set for c in ("cust#", "card_code", "card#")):
        detected = "customers"
    elif any(c in col_set for c in ("vend#", "supplier_id", "supplier_code")):
        detected = "suppliers"
    elif any(c in col_set for c in ("ship_code", "ship#", "ship_to_code")):
        detected = "card_files"

    return {
        "columns": columns,
        "row_count": len(data_rows),
        "preview": data_rows[:10],
        "detected_type": detected,
    }
