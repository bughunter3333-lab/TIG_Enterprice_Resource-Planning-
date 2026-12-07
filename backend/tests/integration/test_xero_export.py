"""GET /accounting/xero/sales.csv — a period's sales as Xero imports them
(docs/superpowers/specs/2026-11-27-xero-sales-export.md).

Invoices made and credited as the shop makes them, then read back from the
file: every invoice and credit note dated in the range and nothing else, each
to the cent of the job and the note, and the period's GST what the ledger's
BAS says it is. Money, so staff and above.
"""

import csv
import io
from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import pytest

from app.core import xero_export
from app.core.ledger_reports import bas
from app.models.credit_note import CustomerCreditNote
from app.models.customer import Customer
from app.models.inventory import InventoryItem
from app.models.job import Job

pytestmark = pytest.mark.integration

CUSTOMER = "XERO-C"
URL = "/accounting/xero/sales.csv"
OCTOBER = {"date_from": "2026-10-01", "date_to": "2026-10-31"}


def _setup(db):
    db.add(
        Customer(
            id=CUSTOMER,
            name="Xero Test Co",
            email="accounts@xerotest.example",
            address="12 Smith St, Parramatta NSW 2150",
            credit_limit=99999.0,
        )
    )
    for sku, price, kind in (
        ("XT-TEE", 10, None),
        ("XT-CAP", 8, None),
        ("XT-POLO", 31.77, None),
        ("XT-FREIGHT", 15, "Service"),
    ):
        db.add(
            InventoryItem(
                sku=sku,
                name=sku,
                stock=500,
                unit_cost=4,
                sell_price=price,
                item_type=kind,
            )
        )
    db.commit()


def _invoice(client, shop_clock, on, lines, **header):
    shop_clock(f"{on} 01:00")  # 11am or noon in Sydney, the same day
    r = client.post(
        "/jobs",
        json={"customer_id": CUSTOMER, "status": "ORDER", "items": lines, **header},
    )
    assert r.status_code == 200, r.text
    job_id = r.json()["id"]
    for status in ("FINISH", "INVOICE"):
        r = client.post(f"/jobs/{job_id}/status", json={"status": status})
        assert r.status_code == 200, r.text
    return client.get(f"/jobs/{job_id}").json()


@pytest.fixture
def october(client, db, shop_clock):
    """Two invoices and a credit note in October, an invoice in November."""
    _setup(db)
    first = _invoice(
        client,
        shop_clock,
        "2026-10-06",
        [
            {"sort": 0, "stock_code": "XT-TEE", "order_qty": 4, "price_ex": 10},
            {"sort": 1, "stock_code": "XT-CAP", "order_qty": 3, "price_ex": 8.33},
            {
                "sort": 2,
                "stock_code": "XT-CAP",
                "description": "Rush fee",
                "order_qty": 1,
                "price_ex": 25,
                "hide": True,
            },
            {"sort": 3, "stock_code": "XT-FREIGHT", "order_qty": 1, "price_ex": 15.5},
        ],
        cust_ref="PO-5566",
    )
    store = _invoice(
        client,
        shop_clock,
        "2026-10-20",
        [
            # The online store's shelf prices: priced inc GST.
            {"sort": 0, "stock_code": "XT-POLO", "order_qty": 3, "price_inc": 34.95},
            {"sort": 1, "stock_code": "XT-POLO", "order_qty": 109, "price_inc": 34.95},
        ],
    )
    november = _invoice(
        client,
        shop_clock,
        "2026-11-02",
        [{"sort": 0, "stock_code": "XT-TEE", "order_qty": 1, "price_ex": 10}],
    )
    shop_clock("2026-10-28 01:00")
    tee = next(i for i in first["items"] if i["stock_code"] == "XT-TEE")
    r = client.post(
        f"/jobs/{first['id']}/credit-notes",
        json={
            "lines": [{"item_id": tee["id"], "qty": 3, "goods_back": False}],
            "reason": "Wrong size",
        },
    )
    assert r.status_code == 200, r.text
    r = client.post(
        f"/jobs/{store['id']}/credit-notes",
        json={"amount": 12.34, "reason": "Late delivery"},
    )
    assert r.status_code == 200, r.text
    shop_clock("2026-11-27 01:00")
    return first, store, november


def _rows(response):
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text)))


def _documents(rows):
    totals = defaultdict(lambda: [Decimal("0"), Decimal("0")])
    for row in rows:
        amount = (Decimal(row["*Quantity"]) * Decimal(row["*UnitAmount"])).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )
        tax = Decimal(row["TaxAmount"])
        totals[row["*InvoiceNumber"]][0] += amount + tax
        totals[row["*InvoiceNumber"]][1] += tax
    return {number: tuple(t) for number, t in totals.items()}


def _money(value):
    return Decimal(str(value)).quantize(Decimal("0.01"))


class TestTheFile:
    def test_it_is_a_csv_with_xeros_header(self, client, october):
        r = client.get(URL, params=OCTOBER)
        assert r.headers["content-type"].startswith("text/csv")
        assert (
            'filename="xero-sales-2026-10-01-to-2026-10-31.csv"'
            in r.headers["content-disposition"]
        )
        first_line = r.text.splitlines()[0]
        assert first_line == ",".join(xero_export.HEADER)
        assert first_line.startswith("*ContactName,EmailAddress,POAddressLine1,")
        assert first_line.endswith(",Currency,BrandingTheme")
        assert r.headers["x-row-count"] == str(len(_rows(r)))

    def test_every_invoice_and_credit_note_dated_in_the_range_and_nothing_else(
        self, client, db, october
    ):
        first, store, november = october
        numbers = set(_documents(_rows(client.get(URL, params=OCTOBER))))
        assert numbers == {first["invoice"], store["invoice"], "CN-0001", "CN-0002"}
        only_november = _rows(
            client.get(URL, params={"date_from": "2026-11-01", "date_to": "2026-11-30"})
        )
        assert {r["*InvoiceNumber"] for r in only_november} == {november["invoice"]}

    def test_each_document_is_the_apps_to_the_cent(self, client, db, october):
        documents = _documents(_rows(client.get(URL, params=OCTOBER)))
        db.expire_all()
        for job_id in (october[0]["id"], october[1]["id"]):
            job = db.get(Job, job_id)
            assert documents[job.invoice] == (_money(job.total_inc), _money(job.tax))
        for note in db.query(CustomerCreditNote):
            assert documents[note.id] == (-_money(note.total_inc), -_money(note.tax))

    def test_the_periods_gst_is_what_the_ledgers_bas_says(self, client, db, october):
        """1A, the GST BAS reports, and G1, sales inc GST less credit notes."""
        documents = _documents(_rows(client.get(URL, params=OCTOBER)))
        found = bas(db, date(2026, 10, 1), date(2026, 10, 31))
        assert sum(tax for _, tax in documents.values()) == _money(found["1A"])
        assert sum(total for total, _ in documents.values()) == _money(found["G1"])

    def test_the_invoice_reads_as_the_customer_was_given_it(self, client, october):
        first = october[0]
        rows = [
            r
            for r in _rows(client.get(URL, params=OCTOBER))
            if r["*InvoiceNumber"] == first["invoice"]
        ]
        assert {r["*ContactName"] for r in rows} == {"Xero Test Co"}
        assert {r["EmailAddress"] for r in rows} == {"accounts@xerotest.example"}
        assert {r["POCity"] for r in rows} == {"Parramatta"}
        assert {r["Reference"] for r in rows} == {f"{first['id']} / PO-5566"}
        assert {r["*InvoiceDate"] for r in rows} == {"06/10/2026"}
        assert {r["*AccountCode"] for r in rows} == {"200"}
        assert {r["InventoryItemCode"] for r in rows} == {""}
        # Lines sent with no description print as their code (`described`).
        assert [r["*Description"] for r in rows] == [
            "XT-TEE",
            "XT-CAP",
            "XT-FREIGHT",
            "Included in the invoice total, not itemised",
        ]
        assert "Rush fee" not in "".join(r["*Description"] for r in rows)
        assert {r["*TaxType"] for r in rows} == {"GST on Income"}

    def test_a_credit_note_is_negative_and_refers_to_its_invoice(self, client, october):
        first = october[0]
        (row,) = [
            r
            for r in _rows(client.get(URL, params=OCTOBER))
            if r["*InvoiceNumber"] == "CN-0001"
        ]
        assert (row["*Quantity"], row["*UnitAmount"], row["TaxAmount"]) == (
            "3",
            "-10.00",
            "-3.00",
        )
        assert row["Reference"] == first["invoice"]
        assert row["*InvoiceDate"] == "28/10/2026"

    def test_the_account_code_asked_for(self, client, october):
        rows = _rows(client.get(URL, params={**OCTOBER, "account_code": "41000"}))
        assert {r["*AccountCode"] for r in rows} == {"41000"}


class TestWhatItRefuses:
    def test_a_range_that_ends_before_it_starts(self, client):
        r = client.get(URL, params={"date_from": "2026-10-31", "date_to": "2026-10-01"})
        assert r.status_code == 400

    @pytest.mark.parametrize(
        "params",
        [
            {},
            {"date_from": "2026-10-01"},
            {"date_from": "01/10/2026", "date_to": "2026-10-31"},
            {**OCTOBER, "account_code": ""},
            {**OCTOBER, "account_code": "200; DROP"},
            {**OCTOBER, "account_code": "12345678901"},
            {**OCTOBER, "account_code": "-A1"},
        ],
    )
    def test_missing_or_malformed_parameters(self, client, params):
        assert client.get(URL, params=params).status_code == 422

    def test_more_rows_than_xero_takes_in_one_file(self, client, october, monkeypatch):
        monkeypatch.setattr(xero_export, "MAX_ROWS", 3)
        r = client.get(URL, params=OCTOBER)
        assert r.status_code == 422
        assert "shorter range" in r.json()["detail"]

    def test_an_empty_period_is_the_header_alone(self, client, db):
        r = client.get(URL, params={"date_from": "2020-01-01", "date_to": "2020-01-31"})
        assert r.status_code == 200
        assert r.text.splitlines() == [",".join(xero_export.HEADER)]
        assert r.headers["x-row-count"] == "0"

    def test_a_range_to_the_last_day_there_is(self, client, october):
        """No day follows 31 December 9999: the range ends on it, not after."""
        first, store, november = october
        r = client.get(URL, params={"date_from": "2026-10-01", "date_to": "9999-12-31"})
        numbers = {row["*InvoiceNumber"] for row in _rows(r)}
        assert numbers == {
            first["invoice"],
            store["invoice"],
            november["invoice"],
            "CN-0001",
            "CN-0002",
        }

    @pytest.mark.parametrize(
        "field, value",
        [("name", "=X"), ("name", "+61 Fitness"), ("email", "@accounts.example")],
    )
    def test_a_contact_that_starts_like_a_formula(
        self, client, db, october, field, value
    ):
        """Xero matches the contact on the exact name, so the name is never
        altered to keep it from running in a spreadsheet: the customer is
        named, to be corrected in Customers."""
        customer = db.get(Customer, CUSTOMER)
        setattr(customer, field, value)
        db.commit()
        r = client.get(URL, params=OCTOBER)
        assert r.status_code == 422
        assert CUSTOMER in r.json()["detail"]
        assert "Customers" in r.json()["detail"]


class TestOneContactPerCustomer:
    """Xero files every invoice whose contact name matches, ignoring case,
    under one contact. Two customers of the same name would be one in Xero,
    and their invoices one account's: the file is refused until one is
    renamed."""

    def test_two_customers_whose_names_differ_only_in_case_and_spacing(
        self, client, db, october
    ):
        db.get(Customer, CUSTOMER).name = "St Mary's School"
        db.add(Customer(id="STM-2", name="st mary's  school ", credit_limit=0))
        db.commit()
        r = client.get(URL, params=OCTOBER)
        assert r.status_code == 422
        detail = r.json()["detail"]
        assert "St Mary's School" in detail
        assert f"STM-2, {CUSTOMER}" in detail

    def test_a_namesake_with_nothing_in_the_range_is_still_refused(
        self, client, db, october
    ):
        """The other customer need not be in the file: Xero has one contact
        of that name either way."""
        db.add(Customer(id="XERO-OLD", name="XERO TEST CO", credit_limit=0))
        db.commit()
        r = client.get(URL, params=OCTOBER)
        assert r.status_code == 422
        assert "XERO-OLD" in r.json()["detail"]

    def test_namesakes_with_nothing_in_the_file_do_not_stop_it(
        self, client, db, october
    ):
        db.add(Customer(id="DUP-1", name="Bondi Bowls", credit_limit=0))
        db.add(Customer(id="DUP-2", name="bondi bowls", credit_limit=0))
        db.commit()
        assert client.get(URL, params=OCTOBER).status_code == 200


class TestWhatTheStoreSends:
    def test_a_line_that_would_run_as_a_formula_is_written_as_text(
        self, client_as, db, shop_clock
    ):
        """The online store may put any words on a line with no stock code,
        and the invoice prints them as sent; the file keeps them text."""
        _setup(db)
        typed = '=HYPERLINK("http://x/","Tee")'
        shop_clock("2026-10-06 01:00")
        r = client_as("portal").post(
            "/jobs",
            json={
                "customer_id": CUSTOMER,
                "status": "New",
                "serial_no": "WEB-1",
                "items": [{"description": typed, "order_qty": 2, "price_inc": 22}],
            },
        )
        assert r.status_code == 200, r.text
        job_id = r.json()["id"]
        office = client_as("admin")
        for status in ("ORDER", "FINISH", "INVOICE"):
            r = office.post(f"/jobs/{job_id}/status", json={"status": status})
            assert r.status_code == 200, r.text
        (row,) = _rows(office.get(URL, params=OCTOBER))
        assert row["*Description"] == f"'{typed}"


class TestWhoMayExport:
    def test_overseas_staff_are_refused_and_staff_answered(self, client_as, db):
        with client_as("overseas_staff") as c:
            assert c.get(URL, params=OCTOBER).status_code == 403
        with client_as("staff") as c:
            assert c.get(URL, params=OCTOBER).status_code == 200
