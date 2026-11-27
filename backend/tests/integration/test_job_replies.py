"""A route that changes a job answers with the whole job: its lines and trail.

The screen puts the answer in place of the job it has open. A status change
answered with the job's own columns only — the lines and comments expired by
the commit and not loaded again — and the open job showed "0 lines" and no
trail until it was opened afresh.
"""

import pytest

pytestmark = pytest.mark.integration

TEE = {"stock_code": "RPL-TEE", "description": "Tee", "order_qty": 2, "price_ex": 20}


@pytest.fixture
def job_at(client, make_customer, make_inventory):
    make_customer(id="RPL-C", credit_limit=100000)
    make_inventory(sku="RPL-TEE", stock=50)

    def _at(status):
        r = client.post(
            "/jobs", json={"customer_id": "RPL-C", "status": status, "items": [TEE]}
        )
        assert r.status_code == 200, r.text
        return r.json()["id"]

    return _at


def _whole(body):
    assert [line["stock_code"] for line in body["items"]] == ["RPL-TEE"]
    assert body["comments"], "the trail is missing"


def test_a_status_change(client, job_at):
    job = job_at("QUOTE")
    _whole(client.post(f"/jobs/{job}/status", json={"status": "ORDER"}).json())


def test_locking_a_job(client, job_at):
    job = job_at("ORDER")
    _whole(client.post(f"/jobs/{job}/lock", json={"locked": True}).json())


def test_a_payment(client, job_at):
    job = job_at("INVOICE")
    _whole(client.post(f"/jobs/{job}/payment", json={"amount": 10}).json())


def test_a_despatch(client, job_at):
    job = job_at("Desp/Ready")
    r = client.post(
        f"/jobs/{job}/dispatch", json={"ship_via": "Courier", "ship_ref": "C1"}
    )
    assert r.status_code == 200, r.text
    _whole(r.json())


def test_recalling_an_invoice(client, job_at):
    job = job_at("INVOICE")
    _whole(client.post(f"/jobs/{job}/unprint").json())
