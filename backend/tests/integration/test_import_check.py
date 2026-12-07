"""A test run of the Jim2 imports: check the file, save nothing
(docs/superpowers/specs/2026-11-27-import-check.md).

`?check=true` on any import route runs the import exactly as it would run —
the same rows, the same matching, the same per-row savepoints — and rolls the
whole of it back instead of committing. The report it answers is the one the
real import answers for the same file, so the owner sees every problem before
anything changes: rows refused and why, columns the import does not read, and
columns it needs that the file does not have.
"""

import io

import pytest
from sqlalchemy import func

from app.models.card_file import CardFile
from app.models.customer import Customer
from app.models.inventory import InventoryItem, StockMovement
from app.models.job import Job, JobComment
from app.models.job_payment import JobPayment
from app.models.ledger import JournalEntry, JournalLine
from app.models.settings import CompanySettings
from app.models.supplier import Supplier
from app.routers import import_data

pytestmark = pytest.mark.integration


def _post(client, route, text, *, check):
    body = io.BytesIO(text.encode())
    path = f"/import/{route}" + ("?check=true" if check else "")
    r = client.post(path, files={"file": (f"{route}.csv", body, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def _same_but_saved(checked):
    """What the real import should answer, given what the check answered."""
    return {**checked, "check": False}


def _count(db, model):
    db.expire_all()
    return db.query(func.count()).select_from(model).scalar()


# ── Customers: the report, and nothing saved ─────────────────────────────────

_CUSTOMERS = (
    "Card Code,Name,Phone,Fax Number\n"
    "CK-1,New Name,02 1111 1111,\n"
    "CK-2,Second Co,02 2222 2222,\n"
    ",Third Co,,\n"
    "CK-4,,,\n"
    "CK-2,Again Co,,\n"
    "CK-6,Long Phone Co,0123456789 0123456789 0123456789,\n"
)


class TestACustomerCheck:
    def _existing(self, db):
        db.add(Customer(id="CK-1", name="Old Name"))
        db.commit()

    def test_reports_what_the_import_would_do(self, client, db):
        self._existing(db)
        report = _post(client, "customers", _CUSTOMERS, check=True)
        assert report["check"] is True
        assert report["rows_read"] == 6
        assert (report["inserted"], report["updated"], report["skipped"]) == (2, 1, 3)
        assert [e["row"] for e in report["errors"]] == [4, 5, 6]
        assert "name" in report["errors"][0]["error"].lower()
        assert "row 2" in report["errors"][1]["error"]
        assert "phone" in report["errors"][2]["error"]
        assert "30" in report["errors"][2]["error"]
        assert report["unrecognised_columns"] == ["Fax Number"]
        assert report["missing_columns"] == []

    def test_saves_nothing(self, client, db):
        self._existing(db)
        before = _count(db, Customer)
        _post(client, "customers", _CUSTOMERS, check=True)
        assert _count(db, Customer) == before
        assert db.get(Customer, "CK-1").name == "Old Name"
        assert db.get(Customer, "CK-2") is None

    def test_the_real_import_answers_the_same_and_saves_it(self, client, db):
        self._existing(db)
        checked = _post(client, "customers", _CUSTOMERS, check=True)
        saved = _post(client, "customers", _CUSTOMERS, check=False)
        assert saved == _same_but_saved(checked)
        db.expire_all()
        assert db.get(Customer, "CK-1").name == "New Name"
        assert db.get(Customer, "CK-2").name == "Second Co"
        assert db.get(Customer, "CK-6") is None

    def test_counts_only_rows_that_hold_data(self, client, db):
        text = "Card Code,Name\n# a note,\nCK-7,Seven\n,\nCK-8,Eight\n"
        report = _post(client, "customers", text, check=True)
        assert report["rows_read"] == 2
        assert report["inserted"] == 2

    def test_lists_every_error_not_the_first_twenty(self, client, db):
        text = "Card Code,Name\n" + "".join(f"CK-E{n},\n" for n in range(25))
        report = _post(client, "customers", text, check=True)
        assert len(report["errors"]) == 25
        assert report["skipped"] == 25


# ── Every import route takes a check ─────────────────────────────────────────

_SIMPLE = [
    ("suppliers", "Vend#,Name\nSK-S1,Supplier One\n", Supplier),
    ("inventory", "Stock Code,ShortDesc,On Hand\nSK-I1,Tee,5\n", InventoryItem),
    (
        "card-files",
        "Card Code,Cust#,Name,Suburb\nSK.SYD,SK.HO,Sydney,Sydney\n",
        CardFile,
    ),
]


@pytest.mark.parametrize("route,text,model", _SIMPLE, ids=[r for r, _, _ in _SIMPLE])
def test_each_import_checks_without_saving(client, db, route, text, model):
    before = _count(db, model)
    checked = _post(client, route, text, check=True)
    assert (checked["rows_read"], checked["inserted"], checked["errors"]) == (1, 1, [])
    assert _count(db, model) == before
    saved = _post(client, route, text, check=False)
    assert saved == _same_but_saved(checked)
    assert _count(db, model) == before + 1


@pytest.mark.parametrize(
    "route,text",
    [("customers", "Card Code,Name\nSK-C1,One\n")] + [(r, t) for r, t, _ in _SIMPLE],
)
def test_a_check_never_commits(client, db, monkeypatch, route, text):
    commits = []
    monkeypatch.setattr(db, "commit", lambda: commits.append("commit"))
    _post(client, route, text, check=True)
    assert commits == []


def test_a_check_says_when_the_database_would_refuse_the_file(client, db, monkeypatch):
    """A refusal the database makes only at the save (Postgres) fails the whole
    import, as it always has: the check says so, and that nothing would be
    saved, rather than answering a 500."""
    from sqlalchemy.exc import IntegrityError

    real_flush = db.flush

    def _refused(*args, **kwargs):
        if db.new:  # the save of the file's rows, not an empty flush
            raise IntegrityError("INSERT", {}, Exception("duplicate key value"))
        return real_flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", _refused)
    report = _post(client, "customers", "Card Code,Name\nSK-C2,Two\n", check=True)
    monkeypatch.undo()
    assert "nothing would be saved" in report["save_error"]
    assert "duplicate key value" in report["save_error"]
    assert report["inserted"] == 1  # what the rows say, before the save
    assert db.get(Customer, "SK-C2") is None


@pytest.mark.parametrize(
    "route,text",
    [
        ("suppliers", "Vend#,Name\nSK-S2,One\nSK-S2,Two\n"),
        ("inventory", "Stock Code,ShortDesc\nSK-I2,One\nSK-I2,Two\n"),
        ("card-files", "Card Code,Name\nSK.MEL,One\nSK.MEL,Two\n"),
    ],
)
def test_a_code_twice_in_one_file_is_refused_on_its_second_row(client, route, text):
    for check in (True, False):
        report = _post(client, route, text, check=check)
        assert (report["inserted"], report["skipped"]) == (1, 1)
        assert report["errors"][0]["row"] == 2
        assert "row 1" in report["errors"][0]["error"]


# ── Columns: not recognised, not read, missing ───────────────────────────────


class TestTheColumns:
    def test_names_the_ones_the_import_needs_and_the_file_lacks(self, client):
        report = _post(client, "customers", "Phone,Email\n0400,a@b.c\n", check=True)
        missing = {m["column"]: m["why"] for m in report["missing_columns"]}
        assert set(missing) == {"Card Code / Cust#", "Name"}
        assert "skipped" in missing["Name"]
        assert report["skipped"] == 1

    def test_a_jobs_file_without_job_numbers_or_status_says_so(self, client):
        text = "Cust#,Customer,Colour\nNOPE,Nobody,Red\n"
        report = _post(client, "jobs", text, check=True)
        missing = {m["column"] for m in report["missing_columns"]}
        assert missing == {"Job#", "Status"}
        assert report["unrecognised_columns"] == ["Colour"]

    def test_names_a_column_another_one_is_read_instead_of(self, client):
        # Jim2's job list has both: Acc. Mgr is read for the person, Name not.
        text = "Job#,Cust#,Status,Name,Acc. Mgr\n"
        report = _post(client, "jobs", text, check=True)
        assert report["unread_columns"] == [
            {"column": "Name", "field": "assigned_to", "read_instead": "Acc. Mgr"}
        ]
        assert report["rows_read"] == 0

    def test_a_blank_header_is_not_reported(self, client):
        report = _post(client, "suppliers", "Vend#,Name,\nSK-S3,Three,\n", check=True)
        assert report["unrecognised_columns"] == []


# ── Jobs: invoices, payments, stock and the ledger stay as they were ─────────

CUSTOMER = "CK-C"
_JOBS_HEAD = (
    "Job#,Cust#,Customer,Status,Inv#,Inv Date,Total Ex,Tax,Total Inc,Invoice Paid $\n"
)


def _finished_app_job(client, db):
    """A job made in the app, with a line of stock, at FINISH."""
    db.add(Customer(id=CUSTOMER, name="Check Co", credit_limit=99999.0))
    db.add(
        InventoryItem(sku="CK-TEE", name="Tee", stock=50, unit_cost=4, sell_price=10)
    )
    db.commit()
    r = client.post(
        "/jobs",
        json={
            "customer_id": CUSTOMER,
            "status": "ORDER",
            "items": [
                {"sort": 0, "stock_code": "CK-TEE", "order_qty": 4, "price_ex": 10}
            ],
        },
    )
    assert r.status_code == 200, r.text
    job_id = r.json()["id"]
    r = client.post(f"/jobs/{job_id}/status", json={"status": "FINISH"})
    assert r.status_code == 200, r.text
    return job_id


def _jobs_file(app_job):
    return _JOBS_HEAD + "\n".join(
        [
            # A paid invoice from Jim2: a job, a payment, ledger postings.
            f"CK-J1,{CUSTOMER},Check Co,Paid,INV-K1,01/10/2026,100,10,110,110",
            # The app's job invoiced: its stock leaves, the invoice posts.
            f"{app_job},{CUSTOMER},Check Co,Invoice,INV-K2,02/10/2026,,,,",
            # A customer the system does not have.
            "CK-J3,NOPE,Nobody,Invoice,INV-K3,03/10/2026,100,10,110,0",
            # Paid, but not its total.
            f"CK-J4,{CUSTOMER},Check Co,Paid,INV-K4,04/10/2026,100,10,110,50",
        ]
    )


def _state(db, app_job):
    db.expire_all()
    tee = db.get(InventoryItem, "CK-TEE")
    job = db.get(Job, app_job)
    settings = db.query(CompanySettings).first()
    return {
        "jobs": _count(db, Job),
        "payments": _count(db, JobPayment),
        "entries": _count(db, JournalEntry),
        "lines": _count(db, JournalLine),
        "movements": _count(db, StockMovement),
        "comments": _count(db, JobComment),
        "next_invoice": settings.invoice_next_number,
        "app_job": (job.status, job.invoice, job.invoice_date),
        "stock": (tee.stock, tee.committed_qty),
        "balance": float(db.get(Customer, CUSTOMER).balance or 0),
    }


class TestAJobsCheck:
    def test_reports_the_rows_as_the_import_would(self, client, db):
        app_job = _finished_app_job(client, db)
        report = _post(client, "jobs", _jobs_file(app_job), check=True)
        assert (report["inserted"], report["updated"], report["skipped"]) == (1, 1, 2)
        assert [e["row"] for e in report["errors"]] == [3, 4]
        assert "NOPE" in report["errors"][0]["error"]
        assert "not in the system" in report["errors"][0]["error"]
        assert "PAID" in report["errors"][1]["error"]

    def test_changes_nothing_at_all(self, client, db):
        app_job = _finished_app_job(client, db)
        before = _state(db, app_job)
        _post(client, "jobs", _jobs_file(app_job), check=True)
        assert _state(db, app_job) == before

    def test_never_commits(self, client, db, monkeypatch):
        # Recorded, not raised: a raise inside the row loop is caught there and
        # reported as that row's error, and the check would still pass.
        app_job = _finished_app_job(client, db)
        commits = []
        monkeypatch.setattr(db, "commit", lambda: commits.append("commit"))
        _post(client, "jobs", _jobs_file(app_job), check=True)
        assert commits == []

    def test_the_real_import_does_what_the_check_said(self, client, db):
        app_job = _finished_app_job(client, db)
        before = _state(db, app_job)
        checked = _post(client, "jobs", _jobs_file(app_job), check=True)
        saved = _post(client, "jobs", _jobs_file(app_job), check=False)
        assert saved == _same_but_saved(checked)
        after = _state(db, app_job)
        assert after["jobs"] == before["jobs"] + 1
        assert after["payments"] == before["payments"] + 1
        assert after["entries"] > before["entries"]
        assert after["movements"] > before["movements"]
        assert after["app_job"][0] == "INVOICE"


def test_a_database_refusal_is_its_rows_error(client, db, monkeypatch):
    """A row the database refuses is rolled back to its savepoint and listed;
    the rows after it still go in. It used to leave the session failed, every
    later row refused with that failure and the import a 500."""
    db.add(Customer(id=CUSTOMER, name="Check Co", credit_limit=99999.0))
    db.commit()
    real = import_data._import_job_row

    def _refused_by_the_database(db_, data, existing, user, *, paid):
        if data["id"] == "CK-D1":
            db_.add(Customer(id="CK-BAD", name=None))  # name is NOT NULL
            db_.flush()
        return real(db_, data, existing, user, paid=paid)

    monkeypatch.setattr(import_data, "_import_job_row", _refused_by_the_database)
    text = _JOBS_HEAD + (
        f"CK-D1,{CUSTOMER},Check Co,Order,,,,,,\n"
        f"CK-D2,{CUSTOMER},Check Co,Order,,,,,,\n"
    )
    for check in (True, False):
        report = _post(client, "jobs", text, check=check)
        assert (report["inserted"], report["skipped"]) == (1, 1), report
        assert report["errors"][0]["row"] == 1
    db.expire_all()
    assert db.get(Job, "CK-D2") is not None
    assert db.get(Customer, "CK-BAD") is None


def test_a_row_refused_part_written_takes_nothing_of_itself_in(client, db, monkeypatch):
    """Whatever refuses a row, its savepoint is rolled back: a half-written row
    was left in the commit when the refusal was not one the import named."""
    db.add(Customer(id=CUSTOMER, name="Check Co", credit_limit=99999.0))
    db.commit()
    real = import_data._import_job_row

    def _fails_half_way(db_, data, existing, user, *, paid):
        if data["id"] == "CK-H1":
            db_.add(Customer(id="CK-HALF", name="Half Written"))
            db_.flush()
            raise RuntimeError("something unforeseen")
        return real(db_, data, existing, user, paid=paid)

    monkeypatch.setattr(import_data, "_import_job_row", _fails_half_way)
    text = _JOBS_HEAD + (
        f"CK-H1,{CUSTOMER},Check Co,Order,,,,,,\n"
        f"CK-H2,{CUSTOMER},Check Co,Order,,,,,,\n"
    )
    report = _post(client, "jobs", text, check=False)
    assert report["errors"] == [{"row": 1, "error": "something unforeseen"}]
    assert report["inserted"] == 1
    db.expire_all()
    assert db.get(Customer, "CK-HALF") is None
    assert db.get(Job, "CK-H2") is not None


def test_a_job_value_too_long_for_its_column_is_refused(client, db):
    db.add(Customer(id=CUSTOMER, name="Check Co", credit_limit=99999.0))
    db.commit()
    text = "Job#,Cust#,Status,Item Desc\n" f"CK-L1,{CUSTOMER},Order,{'x' * 201}\n"
    report = _post(client, "jobs", text, check=True)
    assert report["skipped"] == 1
    assert "description" in report["errors"][0]["error"]
    assert "200" in report["errors"][0]["error"]


# ── Rows keep their numbers; a code already saved may be given again ────────


def test_a_row_keeps_its_number_after_an_empty_line(client):
    """csv's DictReader dropped an empty line, so every row after one was
    reported a row early. Row 1 is the first line under the headers."""
    text = "Card Code,Name\nRN-A,Alpha\n\nRN-B,\n"
    report = _post(client, "customers", text, check=True)
    assert report["rows_read"] == 2
    assert [e["row"] for e in report["errors"]] == [3]


def test_a_quoted_field_over_two_lines_is_one_row(client):
    text = 'Card Code,Name,Address\nRN-C,Charlie,"1 Main St\nSydney"\nRN-D,\n'
    report = _post(client, "customers", text, check=True)
    assert [e["row"] for e in report["errors"]] == [2]


def test_a_file_without_codes_numbers_them_by_that_row(client, db):
    _post(client, "customers", "Name\nRN Alpha\n\nRN Beta\n", check=False)
    db.expire_all()
    assert db.get(Customer, "CUST-IMP-0001").name == "RN Alpha"
    assert db.get(Customer, "CUST-IMP-0003").name == "RN Beta"


_ALREADY_SAVED = [
    (
        "customers",
        lambda: Customer(id="RP-C", name="Old"),
        "Card Code,Name\nRP-C,First\nRP-C,Last\n",
        lambda db: db.get(Customer, "RP-C").name,
    ),
    (
        "suppliers",
        lambda: Supplier(id="RP-S", name="Old"),
        "Vend#,Name\nRP-S,First\nRP-S,Last\n",
        lambda db: db.get(Supplier, "RP-S").name,
    ),
    (
        "inventory",
        lambda: InventoryItem(sku="RP-I", name="Old"),
        "Stock Code,ShortDesc\nRP-I,First\nRP-I,Last\n",
        lambda db: db.get(InventoryItem, "RP-I").name,
    ),
    (
        "card-files",
        lambda: CardFile(ship_code="RP.SYD", customer_code="RP.HO", company_name="Old"),
        "Card Code,Name\nRP.SYD,First\nRP.SYD,Last\n",
        lambda db: db.get(CardFile, "RP.SYD").company_name,
    ),
]


@pytest.mark.parametrize("check", [True, False], ids=["check", "import"])
@pytest.mark.parametrize(
    "route,saved,text,name", _ALREADY_SAVED, ids=[r[0] for r in _ALREADY_SAVED]
)
def test_a_code_already_saved_given_twice_updates_it_twice(
    client, db, route, saved, text, name, check
):
    """Only a code the file adds twice is refused: two inserts of one key fail
    the save. One already saved is updated by each row, and the last stands."""
    db.add(saved())
    db.commit()
    report = _post(client, route, text, check=check)
    assert (report["updated"], report["skipped"], report["errors"]) == (2, 0, [])
    db.expire_all()
    assert name(db) == ("Old" if check else "Last")


# ── Rows the file has written wrongly, or the database would refuse ─────────

# Each import, given a row with a cell more than the header (an unquoted comma
# in a name) and a row whose extra cells are empty (trailing commas).
_EXTRA_CELLS = [
    ("customers", "Card Code,Name\nXC-1,Alpha, Pty Ltd\nXC-2,Beta,,\n"),
    ("suppliers", "Vend#,Name\nXS-1,Alpha, Pty Ltd\nXS-2,Beta,,\n"),
    ("inventory", "Stock Code,ShortDesc\nXI-1,Tee, red\nXI-2,Tee,,\n"),
    ("card-files", "Card Code,Name\nXF.1,Alpha, Pty Ltd\nXF.2,Beta,,\n"),
    (
        "jobs",
        f"Job#,Cust#,Status\nXJ-1,{CUSTOMER},Order,Rush\nXJ-2,{CUSTOMER},Order,,\n",
    ),
]


@pytest.mark.parametrize("route,text", _EXTRA_CELLS, ids=[r for r, _ in _EXTRA_CELLS])
def test_a_row_with_more_cells_than_the_header(client, db, route, text):
    """The extra cells were read as a column with no name, and the row refused
    with "'NoneType' object has no attribute 'strip'"."""
    db.add(Customer(id=CUSTOMER, name="Check Co", credit_limit=99999.0))
    db.commit()
    for check in (True, False):
        report = _post(client, route, text, check=check)
        assert report["errors"] == [
            {
                "row": 1,
                "error": "row has 1 more cell than the header (an unquoted comma?)",
            }
        ]
        assert (report["inserted"], report["skipped"]) == (1, 1)


def test_a_row_of_empty_cells_only_is_blank(client):
    text = "Card Code,Name\n,,,\nXC-3,Three\n"
    report = _post(client, "customers", text, check=True)
    assert (report["rows_read"], report["errors"]) == (1, [])


_NUL = [
    ("customers", "Card Code,Name\nNU-1,Bad\x00Name\nNU-2,Good\n", "name"),
    ("suppliers", "Vend#,Name\nNU-S1,Bad\x00Name\nNU-S2,Good\n", "name"),
    ("inventory", "Stock Code,ShortDesc\nNU-I1,Bad\x00Tee\nNU-I2,Tee\n", "name"),
    ("card-files", "Card Code,Name\nNU.1,Bad\x00Name\nNU.2,Good\n", "company name"),
    (
        "jobs",
        f"Job#,Cust#,Status,Notes\nNU-J1,{CUSTOMER},Order,Bad\x00note\n"
        f"NU-J2,{CUSTOMER},Order,Good\n",
        "notes",
    ),
]


@pytest.mark.parametrize("route,text,field", _NUL, ids=[r for r, _, _ in _NUL])
def test_a_nul_character_is_refused_by_its_row(client, db, route, text, field):
    """Postgres refuses a NUL in text at the save with a plain ValueError — a
    500 for the check and the import alike; SQLite stores it."""
    db.add(Customer(id=CUSTOMER, name="Check Co", credit_limit=99999.0))
    db.commit()
    report = _post(client, route, text, check=True)
    assert report["errors"] == [
        {"row": 1, "error": f"{field} holds a NUL (0x00) character"}
    ]
    assert report["inserted"] == 1


def test_a_check_names_a_value_error_at_the_save(client, db, monkeypatch):
    """psycopg2 refuses some values with a ValueError, not a database error:
    the check answered a 500 instead of saying the save would fail."""
    real_flush = db.flush

    def _refused(*args, **kwargs):
        if db.new:
            raise ValueError("A string literal cannot contain NUL (0x00) characters.")
        return real_flush(*args, **kwargs)

    monkeypatch.setattr(db, "flush", _refused)
    report = _post(client, "customers", "Card Code,Name\nNU-3,Three\n", check=True)
    monkeypatch.undo()
    assert "nothing would be saved" in report["save_error"]
    assert "NUL (0x00)" in report["save_error"]
    assert db.get(Customer, "NU-3") is None


# ── The preview: the file's columns are its header line ──────────────────────


def _preview(client, text):
    body = io.BytesIO(text.encode())
    r = client.post("/import/preview", files={"file": ("f.csv", body, "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()


def test_a_preview_whose_first_row_runs_past_the_header(client):
    """The columns were the first row's keys, and that row's extra cells sit
    under None: normalise_key(None) answered a 500, which the screen showed as
    "Could not read" for a file Check then read row by row."""
    preview = _preview(client, "Card Code,Name\nC-1,Acme,stray\nC-2,Bravo\n")
    assert preview["columns"] == ["Card Code", "Name"]
    assert (preview["detected_type"], preview["row_count"]) == ("customers", 2)


def test_a_preview_of_a_file_with_only_its_headers(client):
    preview = _preview(client, "Card Code,Name\n")
    assert (preview["columns"], preview["detected_type"]) == (
        ["Card Code", "Name"],
        "customers",
    )
    assert preview["row_count"] == 0


def test_a_preview_names_a_header_given_twice_once(client):
    """As the import reads it: the later column is the one."""
    preview = _preview(client, "Card Code,Name,Name\nC-1,First,Second\n")
    assert preview["columns"] == ["Card Code", "Name"]
    assert preview["preview"][0]["Name"] == "Second"
