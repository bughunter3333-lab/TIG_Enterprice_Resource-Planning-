"""Sales as Xero imports them (docs/superpowers/specs/2026-11-27-xero-sales-export.md).

What Xero holds has to be what the customer was given and what the ledger
posts, to the cent: for each invoice, its rows' quantity × unit amount (as Xero
rounds it) plus their GST come to the invoice's total, and their GST is the
invoice's GST — the figure BAS reads. These tests build documents the way the
server totals them (`core/job_totals.py`) and check the file itself.
"""

import csv
import io
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from types import SimpleNamespace

import pytest

from app.core import job_totals, xero_export
from app.core.ledger import money

pytestmark = pytest.mark.unit

# Xero's sales invoice template, as published (Xero help, 2026-11-27).
XERO_TEMPLATE = (
    "*ContactName,EmailAddress,POAddressLine1,POAddressLine2,POAddressLine3,"
    "POAddressLine4,POCity,PORegion,POPostalCode,POCountry,*InvoiceNumber,"
    "Reference,*InvoiceDate,*DueDate,InventoryItemCode,*Description,*Quantity,"
    "*UnitAmount,Discount,*AccountCode,*TaxType,TaxAmount,TrackingName1,"
    "TrackingOption1,TrackingName2,TrackingOption2,Currency,BrandingTheme"
)

CUSTOMER = SimpleNamespace(
    id="ACME",
    name="Acme Pty Ltd",
    email="accounts@acme.example",
    address="Level 2, 12 Smith St, Parramatta NSW 2150",
    payment_terms="Net 30",
)


def _line(code, qty, *, ex=None, inc=None, **over):
    fields = {
        "display_type": "product",
        "hide": False,
        "stock_code": code,
        "description": f"{code} description",
        "order_qty": qty,
        "price_ex": Decimal(str(ex)) if ex is not None else Decimal("0"),
        "price_inc": Decimal(str(inc)) if inc is not None else Decimal("0"),
        "priced_inc": inc is not None,
        "logo_id": None,
        "applies_to_item_id": None,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _job(*lines, number="INV1001", totals=None, **over):
    """An invoice totalled as the server totals it, unless `totals` says
    otherwise (an import keeps the header it came with)."""
    worked = totals or job_totals.from_lines(lines)
    fields = {
        "id": "J100",
        "invoice": number,
        "invoice_date": "2026-10-15",
        "invoice_due_date": "2026-11-14",
        "cust_ref": None,
        "customer_id": CUSTOMER.id,
        "customer_name": "Acme (as typed on the job)",
        "invoice_desc": None,
        "description": None,
        "total_ex": worked[0],
        "tax": worked[1],
        "total_inc": worked[2],
        "items": list(lines),
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _rows(job, customer=CUSTOMER, account="200"):
    return xero_export.invoice_rows(job, customer, account, default_terms="Net 30")


def _parsed(rows):
    """The file as Xero reads it: one dict per row."""
    text = xero_export.to_csv(rows)
    return list(csv.DictReader(io.StringIO(text)))


def _xero_amount(row):
    """Quantity × unit amount as Xero rounds a line: to the cent."""
    product = Decimal(row["*Quantity"]) * Decimal(row["*UnitAmount"])
    return product.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _documents(rows):
    """Each document's total and GST, added up from the file."""
    totals = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    for row in _parsed(rows):
        tax = Decimal(row["TaxAmount"])
        totals[row["*InvoiceNumber"]][0] += _xero_amount(row) + tax
        totals[row["*InvoiceNumber"]][1] += tax
    return {number: tuple(t) for number, t in totals.items()}


def _agrees(job, rows=None):
    rows = rows if rows is not None else _rows(job)
    assert _documents(rows) == {job.invoice: (money(job.total_inc), money(job.tax))}
    for row in _parsed(rows):
        unit = Decimal(row["*UnitAmount"])
        assert unit == unit.quantize(Decimal("0.0001")), row["*UnitAmount"]
    return _parsed(rows)


class TestTheFile:
    def test_the_header_is_xeros_template_in_its_order(self):
        assert ",".join(xero_export.HEADER) == XERO_TEMPLATE
        text = xero_export.to_csv([])
        assert text.splitlines() == [XERO_TEMPLATE]

    def test_a_row_says_who_which_invoice_when_and_how_it_is_taxed(self):
        job = _job(_line("TEE", 4, ex=10), cust_ref="PO-5566")
        (row,) = _agrees(job)
        assert row["*ContactName"] == "Acme Pty Ltd"
        assert row["EmailAddress"] == "accounts@acme.example"
        assert row["*InvoiceNumber"] == "INV1001"
        assert row["Reference"] == "J100 / PO-5566"
        assert row["*InvoiceDate"] == "15/10/2026"
        assert row["*DueDate"] == "14/11/2026"
        assert row["*Description"] == "TEE — TEE description"
        assert (row["*Quantity"], row["*UnitAmount"]) == ("4", "10.00")
        assert row["*AccountCode"] == "200"
        assert row["*TaxType"] == "GST on Income"
        assert row["TaxAmount"] == "4.00"

    def test_nothing_is_written_that_would_change_xero_beyond_the_invoice(self):
        """An inventory item code makes Xero create the item; a discount would
        take the price down again; tracking and currency are Xero's to set."""
        (row,) = _agrees(_job(_line("TEE", 4, ex=10, discount=Decimal("10"))))
        for column in (
            "InventoryItemCode",
            "Discount",
            "TrackingName1",
            "TrackingOption1",
            "TrackingName2",
            "TrackingOption2",
            "Currency",
            "BrandingTheme",
        ):
            assert row[column] == "", column

    def test_the_contact_is_the_customer_as_the_app_keeps_them(self):
        (row,) = _agrees(_job(_line("TEE", 1, ex=10)))
        assert row["*ContactName"] == CUSTOMER.name  # not the job's typed name
        assert (row["POAddressLine1"], row["POAddressLine2"]) == (
            "Level 2",
            "12 Smith St",
        )
        assert (row["POCity"], row["PORegion"], row["POPostalCode"]) == (
            "Parramatta",
            "NSW",
            "2150",
        )

    def test_no_customer_record_falls_back_to_the_name_on_the_job(self):
        (row,) = _agrees(
            _job(_line("TEE", 1, ex=10)), _rows(_job(_line("TEE", 1, ex=10)), None)
        )
        assert row["*ContactName"] == "Acme (as typed on the job)"
        assert row["EmailAddress"] == "" and row["POAddressLine1"] == ""

    def test_the_account_code_asked_for_is_on_every_row(self):
        job = _job(_line("TEE", 1, ex=10), _line("CAP", 2, ex=8))
        rows = _agrees(job, _rows(job, account="41000"))
        assert {r["*AccountCode"] for r in rows} == {"41000"}


class TestTotalsMatchTheInvoice:
    def test_plain_lines(self):
        job = _job(_line("TEE", 4, ex=10), _line("CAP", 3, ex="8.33"))
        assert (job.total_inc, job.tax) == (Decimal("71.49"), Decimal("6.50"))
        rows = _agrees(job)
        assert [(r["*Quantity"], r["*UnitAmount"]) for r in rows] == [
            ("4", "10.00"),
            ("3", "8.33"),
        ]

    def test_gst_rounded_on_the_invoice_not_line_by_line(self):
        """Three 5c lines: 1.5c of GST, which the invoice rounds to 2c and each
        line to 1c. The file states the invoice's 2c."""
        job = _job(*(_line(code, 1, ex="0.05") for code in ("A", "B", "C")))
        assert job.tax == Decimal("0.02")
        rows = _agrees(job)
        assert sorted(r["TaxAmount"] for r in rows) == ["0.00", "0.01", "0.01"]

    def test_priced_inc_lines_from_the_online_store(self):
        job = _job(_line("POLO", 2, inc="34.95"), _line("SOFT", 1, inc="69.95"))
        assert (job.total_inc, job.tax) == (Decimal("139.85"), Decimal("12.71"))
        rows = _agrees(job)
        assert [(r["*Quantity"], r["*UnitAmount"], r["TaxAmount"]) for r in rows] == [
            ("2", "31.775", "6.35"),
            ("1", "63.59", "6.36"),
        ]

    def test_an_odd_quantity_that_does_not_divide_evenly(self):
        job = _job(_line("POLO", 3, inc="34.95"))  # $95.32 ex over 3
        (row,) = _agrees(job)
        assert (row["*Quantity"], row["*UnitAmount"]) == ("3", "31.7733")

    def test_a_line_xero_cannot_multiply_back_is_one_of_it(self):
        """109 at $34.95 inc is $3,463.23 ex: no unit amount of four decimals
        times 109 comes to it, so the line is 1 of $3,463.23 for 109."""
        job = _job(_line("POLO", 109, inc="34.95"))
        (row,) = _agrees(job)
        assert (row["*Quantity"], row["*UnitAmount"]) == ("1", "3463.23")
        assert row["*Description"] == "POLO — POLO description (qty 109)"

    def test_freight_and_other_charges_carry_gst_as_the_invoice_does(self):
        job = _job(_line("TEE", 4, ex=10), _line("FREIGHT", 1, ex="15.50"))
        rows = _agrees(job)
        assert [r["*TaxType"] for r in rows] == ["GST on Income"] * 2
        assert rows[1]["TaxAmount"] == "1.55"

    def test_decoration_and_alteration_lines_are_lines_like_any_other(self):
        tee = _line("TEE", 4, ex=10, id=1)
        emb = _line("EMB.LOGO", 4, ex="6.65", logo_id=7, applies_to_item_id=1)
        hem = _line("ALTER", 4, ex="2.50", applies_to_item_id=1)
        rows = _agrees(_job(tee, emb, hem))
        assert [r["*Description"].split(" — ")[0] for r in rows] == [
            "TEE",
            "EMB.LOGO",
            "ALTER",
        ]

    def test_a_gst_free_invoice_is_gst_free_income(self):
        """An imported invoice that charged no GST."""
        job = _job(
            _line("TEE", 4, ex=10),
            totals=(Decimal("40"), Decimal("0"), Decimal("40")),
        )
        (row,) = _agrees(job)
        assert (row["*TaxType"], row["TaxAmount"]) == ("GST Free Income", "0.00")

    def test_section_and_note_lines_are_not_rows(self):
        job = _job(
            _line(None, 0, display_type="section", description="Polos"),
            _line("TEE", 2, ex=10),
            _line(None, 0, display_type="note", description="Fold in half"),
        )
        rows = _agrees(job)
        assert len(rows) == 1

    def test_a_negative_line_is_a_negative_quantity_never_a_negative_unit(self):
        """Xero reads a negative unit amount on a positive quantity as a credit
        note, so a discount line on an invoice keeps its unit amount positive."""
        job = _job(_line("TEE", 4, ex=10), _line("DISC", 1, ex=-5))
        rows = _agrees(job)
        assert (rows[1]["*Quantity"], rows[1]["*UnitAmount"]) == ("-1", "5.00")
        assert rows[1]["TaxAmount"] == "-0.50"

    def test_an_invoice_for_less_than_nothing_is_a_credit_to_xero(self):
        """A refund invoiced as a negative job: the ledger posts it as a credit,
        so Xero gets negative unit amounts on positive quantities."""
        job = _job(_line("REFUND", 2, ex=-25))
        assert (job.total_inc, job.tax) == (Decimal("-55.00"), Decimal("-5.00"))
        (row,) = _agrees(job)
        assert (row["*Quantity"], row["*UnitAmount"], row["TaxAmount"]) == (
            "2",
            "-25.00",
            "-5.00",
        )

    def test_a_line_of_none_is_one_row_of_nothing(self):
        job = _job(_line("TEE", 0, ex=10), _line("CAP", 2, ex=8))
        rows = _agrees(job)
        assert (rows[0]["*Quantity"], rows[0]["*UnitAmount"]) == ("1", "0.00")
        assert rows[0]["*Description"] == "TEE — TEE description (qty 0)"

    def test_a_store_line_less_a_credit_line_keeps_each_lines_own_gst(self):
        """$1,000.12 inc from the store less a $909.05 ex line: the invoice is
        15c ex, 1c GST, 16c inc. The rows' own GST (90.92 and -90.905) is
        within half a cent of the invoice's, so each keeps its own — not a
        share in proportion, which put $60.61 and -$60.60 on them."""
        job = _job(_line("STORE", 1, inc="1000.12"), _line("CREDIT", 1, ex="-909.05"))
        assert (job.total_ex, job.tax, job.total_inc) == (
            Decimal("0.15"),
            Decimal("0.01"),
            Decimal("0.16"),
        )
        rows = _agrees(job)
        assert [r["TaxAmount"] for r in rows] == ["90.92", "-90.91"]


class TestNothingRunsAsAFormula:
    """A spreadsheet runs a cell that starts with =, +, -, @, a tab or a
    carriage return as a formula when the file is opened, and the online store
    can put any words on a line. Free text that starts so is written with an
    apostrophe in front, which keeps it text."""

    @pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
    def test_a_description_that_starts_like_a_formula_is_kept_as_text(self, start):
        typed = f'{start}HYPERLINK("http://x/","Tee")'
        job = _job(_line(None, 2, ex=10, description=typed))
        (row,) = _agrees(job)
        assert row["*Description"] == f"'{typed}"

    def test_so_is_one_written_with_its_quantity(self):
        job = _job(_line(None, 109, inc="34.95", description="=SUM(A1:A9)"))
        (row,) = _agrees(job)
        assert row["*Description"] == "'=SUM(A1:A9) (qty 109)"

    def test_so_are_the_reference_and_the_address(self):
        customer = SimpleNamespace(
            **{
                **vars(CUSTOMER),
                "address": "=cmd|'/C calc'!A0, @Level 2, -Bondi NSW 2026",
            }
        )
        (row,) = _agrees(_job(_line("TEE", 1, ex=10), id="+J100"))
        assert row["Reference"] == "'+J100"
        job = _job(_line("TEE", 1, ex=10))
        (row,) = _agrees(job, _rows(job, customer))
        assert (row["POAddressLine1"], row["POAddressLine2"]) == (
            "'=cmd|'/C calc'!A0",
            "'@Level 2",
        )
        assert row["POCity"] == "'-Bondi"

    def test_figures_keep_their_sign(self):
        """A minus on a quantity, unit amount or GST is a sign, not a formula."""
        rows = _agrees(_job(_line("TEE", 4, ex=10), _line("DISC", 1, ex=-5)))
        assert (rows[1]["*Quantity"], rows[1]["TaxAmount"]) == ("-1", "-0.50")


class TestHiddenLines:
    def test_the_invoice_total_includes_them_and_the_file_names_none(self):
        """Hidden lines never print, but their amounts are in the invoice's
        totals. The file carries what the invoice prints, and the rest of its
        total as one row that names nothing hidden."""
        job = _job(
            _line("TEE", 4, ex=10),
            _line("SETUP", 1, ex=25, hide=True, description="Our setup cost"),
        )
        assert job.total_inc == Decimal("71.50")
        rows = _agrees(job)
        assert [
            (r["*Description"], r["*Quantity"], r["*UnitAmount"]) for r in rows
        ] == [
            ("TEE — TEE description", "4", "10.00"),
            ("Included in the invoice total, not itemised", "1", "25.00"),
        ]
        assert "setup" not in xero_export.to_csv(_rows(job)).lower()

    def test_the_lines_are_the_ones_the_invoice_prints(self):
        from app.routers.pdf import printable_lines

        job = _job(
            _line(None, 0, display_type="section", description="Polos"),
            _line("TEE", 4, ex=10),
            _line("SETUP", 1, ex=25, hide=True),
            _line("CAP", 2, ex=8),
        )
        printed = [f"{it.stock_code} — {it.description}" for it in printable_lines(job)]
        exported = [r["*Description"] for r in _agrees(job)][: len(printed)]
        assert exported == printed


class TestHeadersThatAreNotTheirLines:
    def test_an_imported_header_with_no_lines_is_one_row(self):
        job = _job(
            totals=(Decimal("100"), Decimal("10"), Decimal("110")),
            invoice_desc="Uniforms, October",
        )
        (row,) = _agrees(job)
        assert (row["*Description"], row["*Quantity"], row["*UnitAmount"]) == (
            "Uniforms, October",
            "1",
            "100.00",
        )
        assert row["TaxAmount"] == "10.00"

    def test_a_header_with_no_description_names_its_invoice(self):
        job = _job(totals=(Decimal("100"), Decimal("10"), Decimal("110")))
        (row,) = _agrees(job)
        assert row["*Description"] == "Invoice INV1001"

    def test_an_older_header_that_disagrees_with_its_lines_is_the_header(self):
        """The ledger posted the header, and BAS read it: Xero has to agree."""
        job = _job(
            _line("TEE", 4, ex=10),
            totals=(Decimal("45"), Decimal("4.50"), Decimal("49.50")),
        )
        rows = _agrees(job)
        assert rows[-1]["*UnitAmount"] == "5.00"

    def test_a_header_with_no_inclusive_total_owes_ex_plus_gst_as_the_ledger_says(self):
        job = _job(
            _line("TEE", 4, ex=10),
            totals=(Decimal("40"), Decimal("4"), Decimal("0")),
        )
        assert _documents(_rows(job)) == {
            "INV1001": (Decimal("44.00"), Decimal("4.00"))
        }


class TestDates:
    def test_due_falls_back_to_the_terms_as_the_invoice_prints_them(self):
        job = _job(_line("TEE", 1, ex=10), invoice_due_date=None)
        (row,) = _agrees(job)
        assert row["*DueDate"] == "14/11/2026"  # Net 30 from 15 October

    def test_a_jim2_day_first_date_is_read_as_the_ledger_reads_it(self):
        job = _job(_line("TEE", 1, ex=10), invoice_date="15/10/2026 05:00 PM")
        (row,) = _agrees(job)
        assert row["*InvoiceDate"] == "15/10/2026"

    def test_an_invoice_with_no_number_goes_by_its_job(self):
        job = _job(_line("TEE", 1, ex=10), number=None)
        rows = xero_export.invoice_rows(job, CUSTOMER, "200")
        assert _parsed(rows)[0]["*InvoiceNumber"] == "J100"


def _note(*lines, totals=None, reason="Wrong size", **over):
    worked = totals or (
        sum((money(line.total_ex) for line in lines), Decimal("0")),
        sum((money(line.tax) for line in lines), Decimal("0")),
        sum((money(line.total_inc) for line in lines), Decimal("0")),
    )
    fields = {
        "id": "CN-0001",
        "customer_id": CUSTOMER.id,
        "job_id": "J100",
        "credit_date": "2026-10-20",
        "reason": reason,
        "total_ex": worked[0],
        "tax": worked[1],
        "total_inc": worked[2],
        "lines": list(lines),
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def _credited(code, qty, *, ex=None, inc=None):
    """A credit note line as `credit_notes.raise_note` records it."""
    stand_in = _line(code, qty, ex=ex, inc=inc)
    t = job_totals.from_lines([stand_in])
    return SimpleNamespace(
        stock_code=code,
        description=f"{code} description",
        qty=qty,
        total_ex=t.ex,
        tax=t.tax,
        total_inc=t.inc,
    )


def _note_rows(note, job=None):
    job = job or _job(_line("TEE", 4, ex=10))
    return xero_export.credit_note_rows(note, job, CUSTOMER, "200")


def _note_agrees(note, rows):
    """A credit note comes to minus its total and minus its GST."""
    assert _documents(rows) == {note.id: (-money(note.total_inc), -money(note.tax))}
    parsed = _parsed(rows)
    for row in parsed:
        assert Decimal(row["*Quantity"]) > 0, row
        assert Decimal(row["*UnitAmount"]) <= 0, row
    return parsed


class TestCreditNotes:
    def test_lines_are_negative_unit_amounts_on_positive_quantities(self):
        note = _note(_credited("TEE", 2, ex=10), _credited("CAP", 1, ex=8))
        rows = _note_agrees(note, _note_rows(note))
        assert [(r["*Quantity"], r["*UnitAmount"], r["TaxAmount"]) for r in rows] == [
            ("2", "-10.00", "-2.00"),
            ("1", "-8.00", "-0.80"),
        ]

    def test_it_is_numbered_and_dated_as_itself_and_refers_to_its_invoice(self):
        note = _note(_credited("TEE", 1, ex=10))
        (row,) = _note_agrees(note, _note_rows(note))
        assert row["*InvoiceNumber"] == "CN-0001"
        assert row["Reference"] == "INV1001"
        assert row["*InvoiceDate"] == row["*DueDate"] == "20/10/2026"
        assert row["*ContactName"] == "Acme Pty Ltd"

    def test_an_odd_quantity_of_a_priced_inc_line(self):
        note = _note(_credited("POLO", 3, inc="34.95"))
        (row,) = _note_agrees(note, _note_rows(note))
        assert (row["*Quantity"], row["*UnitAmount"]) == ("3", "-31.7733")

    def test_an_amount_with_no_lines_is_one_row_for_its_reason(self):
        note = _note(
            totals=(Decimal("30"), Decimal("3"), Decimal("33")), reason="Late delivery"
        )
        (row,) = _note_agrees(note, _note_rows(note))
        assert (row["*Description"], row["*Quantity"], row["*UnitAmount"]) == (
            "Adjustment — Late delivery",
            "1",
            "-30.00",
        )
        assert row["TaxAmount"] == "-3.00"

    def test_a_note_that_takes_what_is_left_of_the_invoice_is_its_own_total(self):
        """The note crediting everything left takes the invoice's remainder to
        the cent, which its lines added up need not be (`_note_totals`)."""
        lines = (
            _credited("A", 1, ex="0.05"),
            _credited("B", 1, ex="0.05"),
            _credited("C", 1, ex="0.05"),
        )
        note = _note(*lines, totals=(Decimal("0.15"), Decimal("0.02"), Decimal("0.17")))
        _note_agrees(note, _note_rows(note))

    def test_the_reference_is_the_job_when_the_invoice_has_no_number(self):
        note = _note(_credited("TEE", 1, ex=10))
        (row,) = _note_agrees(
            note, _note_rows(note, _job(_line("TEE", 1, ex=10), number=None))
        )
        assert row["Reference"] == "J100"


class TestAddresses:
    @pytest.mark.parametrize(
        "address, lines, town",
        [
            (
                "12 Smith St, Parramatta NSW 2150",
                ["12 Smith St"],
                ("Parramatta", "NSW", "2150"),
            ),
            (
                "12 Smith St\nSt Kilda vic 3182",
                ["12 Smith St"],
                ("St Kilda", "VIC", "3182"),
            ),
            (
                "12 Smith St Parramatta NSW 2150",
                ["12 Smith St Parramatta NSW 2150"],
                ("", "", ""),
            ),
            ("PO Box 7, Auckland 1010", ["PO Box 7", "Auckland 1010"], ("", "", "")),
            (
                "a, b, c, d, e, Bondi NSW 2026",
                ["a", "b", "c", "d, e"],
                ("Bondi", "NSW", "2026"),
            ),
            ("", [], ("", "", "")),
        ],
    )
    def test_the_customers_address_is_split_as_xero_holds_one(
        self, address, lines, town
    ):
        found = xero_export.contact(
            SimpleNamespace(**{**vars(CUSTOMER), "address": address}), "x"
        )
        assert list(found.lines) == lines
        assert (found.city, found.region, found.postcode) == town


def test_dates_are_day_first():
    assert xero_export.xero_day(date(2026, 7, 1)) == "01/07/2026"
