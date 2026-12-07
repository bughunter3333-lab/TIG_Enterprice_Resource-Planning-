"""Two people part-way through an admin's first sign-in at once, on real Postgres.

Until an admin has a second factor the password is all it takes to reach the
setup routes (spec docs/superpowers/specs/2026-11-27-admin-two-factor.md), so
two people may be at them together. Whoever confirms first holds the account.
The setup route read the account, saw no second factor, and wrote a new secret;
with a confirm committing between the read and the write, the account was left
on with a secret the confirming person never scanned. `_setting_up` now reads
the account under a lock (one user row, nothing else held, so the lock order in
app/core/row_locks.py is not touched), and the late setup waits, then sees the
factor on and is refused.
"""

import time

import pyotp
import pytest
from fastapi import HTTPException
from starlette.responses import Response

from app.core.security import create_mfa_setup_token
from app.models.user import User
from app.routers import auth
from app.routers.auth import MFASetupConfirmRequest

from .conftest import failures, race

pytestmark = pytest.mark.postgres

USER_LOCKED = r"^\s*SELECT\b.*\bFROM users\b.*\bFOR (NO KEY )?UPDATE"


def _admin_part_way(pg_session, tag):
    """An admin with no second factor, and the setup cookie a sign-in gives it."""
    with pg_session() as db:
        user = User(
            username=f"setup-{tag}",
            email=f"setup-{tag}@example.test",
            full_name="Setting Up",
            hashed_password="unused",
            role="admin",
            is_active=True,
        )
        db.add(user)
        db.commit()
        return user.id, create_mfa_setup_token(user.id, user.token_version or 0)


def _setup(pg_session, token):
    """POST /auth/setup-2fa-at-sign-in, as the route runs it (the rate limit's
    wrapper left out: it needs a real request and is not what is raced)."""

    def work():
        with pg_session() as db:
            return auth.setup_2fa_at_sign_in.__wrapped__(
                request=None, pre_mfa_token=token, db=db
            )["secret"]

    return work


def _confirm(pg_session, token, code):
    def work():
        with pg_session() as db:
            return auth.confirm_2fa_at_sign_in.__wrapped__(
                request=None,
                body=MFASetupConfirmRequest(code=code),
                response=Response(),
                pre_mfa_token=token,
                db=db,
            )["user"]["totp_enabled"]

    return work


def _a_code_that_will_last(totp):
    """The code now, with a few seconds of its step still to run: the race
    holds A for a moment before its code is checked."""
    left = totp.interval - time.time() % totp.interval
    if left < 5:
        time.sleep(left + 0.1)
    return totp.now()


class TestTwoPeopleSettingUpOneAdmin:
    def test_a_setup_late_to_a_confirm_is_refused_and_the_scanned_secret_holds(
        self, pg_engine, pg_session, tag
    ):
        user_id, token = _admin_part_way(pg_session, tag)
        scanned = _setup(pg_session, token)()
        code = _a_code_that_will_last(pyotp.TOTP(scanned))

        # A confirms with a code from the secret it scanned, and is held just
        # after reading the account; B asks for a new secret meanwhile, and
        # waits for A's lock.
        results = race(
            pg_engine,
            _confirm(pg_session, token, code),
            _setup(pg_session, token),
            pause_after=USER_LOCKED,
        )
        assert results["A"] == (True, True), failures(results)
        ok, refused = results["B"]
        assert not ok and isinstance(refused, HTTPException)
        assert refused.status_code == 409
        with pg_session() as db:
            user = db.get(User, user_id)
            assert user.totp_enabled and user.totp_secret == scanned
