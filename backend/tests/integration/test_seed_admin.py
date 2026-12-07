"""seed_admin.py, the first-admin seed — and the sole admin's way back in.

When the only admin loses their phone, the Migrate database workflow runs this
with the ADMIN_* secrets to make a second admin (spec
docs/superpowers/specs/2026-11-27-admin-two-factor.md). Left with the lost
admin's address in ADMIN_EMAIL it used to die on the unique index with an
IntegrityError traceback; it now says what is wrong and stops, as it does for a
username that is taken.
"""

import pytest

import seed_admin
from app.core.security import hash_password
from app.models.user import User


@pytest.fixture
def seed(db, monkeypatch, capsys):
    """Run seed_admin.main() on the test database with these ADMIN_* values;
    returns its exit code (0 when it ran through) and what it printed."""
    monkeypatch.setattr(seed_admin, "SessionLocal", lambda: db)

    def run(username, email):
        monkeypatch.setenv("ADMIN_USERNAME", username)
        monkeypatch.setenv("ADMIN_PASSWORD", "Recovery1pw")
        monkeypatch.setenv("ADMIN_EMAIL", email)
        try:
            seed_admin.main()
            code = 0
        except SystemExit as stopped:
            code = stopped.code
        return code, capsys.readouterr().out

    return run


@pytest.mark.integration
class TestTheFirstAdminSeed:
    def test_makes_an_admin(self, seed, db):
        code, out = seed("first", "first@tig-mail.com")
        assert code == 0, out
        made = db.query(User).filter_by(username="first").one()
        assert made.role == "admin" and made.email == "first@tig-mail.com"

    def test_an_address_in_use_is_refused_with_a_reason_not_a_traceback(self, seed, db):
        assert seed("first", "boss@tig-mail.com")[0] == 0
        # The same address again, as a recovery left with the lost admin's.
        code, out = seed("recovery", "boss@tig-mail.com")
        assert code == 1
        assert "boss@tig-mail.com" in out and "already" in out
        assert db.query(User).filter_by(username="recovery").first() is None

    def test_whatever_its_case(self, seed, db):
        db.add(
            User(
                username="boss",
                email="Boss@TIG-mail.com",
                full_name="Boss",
                hashed_password=hash_password("Original1pw"),
                role="admin",
                is_active=True,
            )
        )
        db.commit()
        code, out = seed("recovery", "boss@tig-mail.com")
        assert code == 1 and "already" in out
        assert db.query(User).filter_by(username="recovery").first() is None

    def test_no_address_is_refused(self, seed, db):
        code, out = seed("recovery", "  ")
        assert code == 1 and "email" in out.lower()
        assert db.query(User).filter_by(username="recovery").first() is None
