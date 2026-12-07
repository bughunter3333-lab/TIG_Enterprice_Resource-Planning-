"""Admins sign in with a second factor; one who has none sets it up then.

Owner decision 2026-11-27: "Required at next sign-in", and nobody may be locked
out. What is asserted here:

- an admin with the right password and no second factor is not let in: they are
  given a short-lived cookie that does two things only, hand out a code to scan
  and take the first code back, and the second of those signs them in;
- that cookie reaches no other route — every route the app serves is tried;
- an admin who has a second factor, and every other role, sign in as before;
- an admin still on a password another admin chose chooses their own first, and
  sets up the second factor after (no factor is bound to a shared password);
- an admin can reset another account's second factor, never their own, and an
  admin so reset sets it up again at their next sign-in;
- leaving a sign-in part-way (signing out, or another sign-in on the same
  browser) ends the setup cookie; a second factor in use is never replaced from
  a session; wrong codes count against the account as wrong passwords do; and a
  code lets someone in once.
"""

import base64
import logging
import re
import time
from datetime import timedelta

import pyotp
import pytest

from app.core.access import api_routes
from app.core.dependencies import ALL_ROLES
from app.core.limiter import limiter
from app.core.security import (
    create_access_token,
    create_pre_mfa_token,
    create_refresh_token,
    create_token,
    hash_password,
)
from app.core.two_factor import TWO_FACTOR_ROLES, must_set_up_two_factor
from app.main import app
from app.models.user import User
from app.routers.auth import MAX_FAILED_LOGINS

PASSWORD = "Original1pw"
START = "/auth/setup-2fa-at-sign-in"
CONFIRM = "/auth/confirm-2fa-at-sign-in"


@pytest.fixture(autouse=True)
def _fresh_rate_limit():
    limiter.reset()
    yield
    limiter.reset()


def _account(db, username="person", role="admin", **fields):
    user = User(
        username=username,
        email=f"{username}@tig-mail.com",
        full_name=username.title(),
        hashed_password=hash_password(PASSWORD),
        role=role,
        is_active=True,
        **fields,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _with_two_factor(db, username="person", role="admin", **fields):
    secret = pyotp.random_base32()
    user = _account(db, username, role, totp_secret=secret, totp_enabled=True, **fields)
    return user, pyotp.TOTP(secret)


def _sign_in(client, username="person", password=PASSWORD):
    client.cookies.clear()
    return client.post("/auth/login", json={"username": username, "password": password})


def _not(code: str) -> str:
    """A six-digit code that is not `code`."""
    return "000000" if code != "000000" else "111111"


def _as(client, cookies):
    client.cookies.clear()
    for name, value in cookies.items():
        client.cookies.set(name, value)
    return client


def _setup_token(user):
    from app.core.security import create_mfa_setup_token

    return create_mfa_setup_token(user.id, user.token_version or 0)


@pytest.mark.unit
class TestWhoHasToHaveOne:
    def test_the_roles_are_named_once_and_are_admins(self):
        assert TWO_FACTOR_ROLES == ("admin",)
        assert set(TWO_FACTOR_ROLES) <= set(ALL_ROLES)

    def test_an_admin_without_one_has_to_and_with_one_does_not(self):
        assert must_set_up_two_factor(User(role="admin", totp_enabled=False))
        assert must_set_up_two_factor(User(role="admin", totp_enabled=None))
        assert not must_set_up_two_factor(User(role="admin", totp_enabled=True))

    @pytest.mark.parametrize("role", [r for r in ALL_ROLES if r != "admin"])
    def test_no_other_role_has_to(self, role):
        assert not must_set_up_two_factor(User(role=role, totp_enabled=False))


@pytest.mark.integration
class TestAnAdminWithoutOne:
    def test_is_asked_to_set_it_up_and_not_let_in(self, unauth_client, db):
        admin = _account(db)
        r = _sign_in(unauth_client)
        assert r.status_code == 200, r.text
        assert r.json() == {"requires_2fa": False, "requires_2fa_setup": True}
        assert unauth_client.cookies.get("pre_mfa_token")
        assert unauth_client.cookies.get("access_token") is None
        assert unauth_client.cookies.get("refresh_token") is None
        db.refresh(admin)
        assert admin.last_login is None and not admin.totp_enabled

    def test_is_given_a_code_to_scan_and_the_key_to_type(self, unauth_client, db):
        admin = _account(db)
        _sign_in(unauth_client)
        r = unauth_client.post(START)
        assert r.status_code == 200, r.text
        body = r.json()
        assert base64.b64decode(body["qr_code"]).startswith(b"\x89PNG")
        assert re.fullmatch(r"[A-Z2-7]{32}", body["secret"])
        db.refresh(admin)
        # Held, but not on until a code from it has come back.
        assert admin.totp_secret == body["secret"] and not admin.totp_enabled

    def test_the_first_code_turns_it_on_and_signs_them_in(self, unauth_client, db):
        admin = _account(db)
        _sign_in(unauth_client)
        secret = unauth_client.post(START).json()["secret"]
        r = unauth_client.post(CONFIRM, json={"code": pyotp.TOTP(secret).now()})
        assert r.status_code == 200, r.text
        user = r.json()["user"]
        assert user["username"] == "person" and user["totp_enabled"] is True
        # The same cookies a normal sign-in gives, and the half-way one gone.
        assert unauth_client.cookies.get("access_token")
        assert unauth_client.cookies.get("refresh_token")
        assert unauth_client.cookies.get("pre_mfa_token") is None
        assert unauth_client.get("/users").status_code == 200
        db.refresh(admin)
        assert admin.totp_enabled and admin.last_login is not None

    def test_and_signs_in_with_a_code_from_then_on(self, unauth_client, db):
        _account(db)
        _sign_in(unauth_client)
        totp = pyotp.TOTP(unauth_client.post(START).json()["secret"])
        unauth_client.post(CONFIRM, json={"code": totp.now()})
        assert _sign_in(unauth_client).json() == {"requires_2fa": True}

    def test_a_wrong_code_is_refused_and_leaves_it_off(self, unauth_client, db):
        admin = _account(db)
        _sign_in(unauth_client)
        totp = pyotp.TOTP(unauth_client.post(START).json()["secret"])
        r = unauth_client.post(CONFIRM, json={"code": _not(totp.now())})
        # 400, not 401: the attempt is still open, and the website reads a 401
        # as "signed out".
        assert r.status_code == 400
        assert "code" in r.json()["detail"]
        assert unauth_client.cookies.get("access_token") is None
        db.refresh(admin)
        assert not admin.totp_enabled
        # ...and they can try again with the right one.
        assert unauth_client.post(CONFIRM, json={"code": totp.now()}).status_code == 200

    def test_a_code_before_one_was_handed_out_is_refused(self, unauth_client, db):
        _account(db)
        _sign_in(unauth_client)
        r = unauth_client.post(CONFIRM, json={"code": "123456"})
        assert r.status_code == 400

    def test_who_is_already_set_up_cannot_be_set_up_again_with_it(
        self, unauth_client, db
    ):
        # Two people part-way at once (the password is all it takes until then):
        # whoever finishes first holds the account, and the other's cookie must
        # not then swap the secret the account is using for one of theirs.
        admin = _account(db)
        _sign_in(unauth_client)
        late = unauth_client.cookies.get("pre_mfa_token")
        totp = pyotp.TOTP(unauth_client.post(START).json()["secret"])
        assert unauth_client.post(CONFIRM, json={"code": totp.now()}).status_code == 200
        db.refresh(admin)
        in_use = admin.totp_secret

        for path, body in ((START, None), (CONFIRM, {"code": totp.now()})):
            r = _as(unauth_client, {"pre_mfa_token": late}).post(path, json=body)
            assert r.status_code == 409, path
        db.refresh(admin)
        assert admin.totp_secret == in_use and admin.totp_enabled


@pytest.mark.integration
class TestTheCookieForSettingUp:
    def test_without_it_nothing_is_set_up(self, unauth_client, db):
        _account(db)
        unauth_client.cookies.clear()
        assert unauth_client.post(START).status_code == 401
        assert unauth_client.post(CONFIRM, json={"code": "123456"}).status_code == 401

    def test_not_once_it_has_run_out(self, unauth_client, db):
        admin = _account(db)
        expired = create_token(
            {"sub": str(admin.id), "type": "mfa_setup", "tv": 0},
            timedelta(seconds=-1),
        )
        _as(unauth_client, {"pre_mfa_token": expired})
        assert unauth_client.post(START).status_code == 401
        assert unauth_client.post(CONFIRM, json={"code": "123456"}).status_code == 401

    def test_not_after_the_password_was_reset_or_the_account_switched_off(
        self, unauth_client, db
    ):
        admin = _account(db)
        token = _setup_token(admin)
        admin.token_version = (admin.token_version or 0) + 1
        db.commit()
        assert (
            _as(unauth_client, {"pre_mfa_token": token}).post(START).status_code == 401
        )

        other = _account(db, username="other")
        token = _setup_token(other)
        other.is_active = False
        db.commit()
        assert (
            _as(unauth_client, {"pre_mfa_token": token}).post(START).status_code == 401
        )

    def test_the_code_check_cookie_does_not_set_up_and_this_one_does_not_check(
        self, unauth_client, db
    ):
        admin, totp = _with_two_factor(db)
        verify_cookie = create_pre_mfa_token(admin.id, admin.token_version or 0)
        _as(unauth_client, {"pre_mfa_token": verify_cookie})
        assert unauth_client.post(START).status_code == 401
        db.refresh(admin)
        assert admin.totp_enabled

        fresh = _account(db, username="fresh", totp_secret=pyotp.random_base32())
        _as(unauth_client, {"pre_mfa_token": _setup_token(fresh)})
        code = pyotp.TOTP(fresh.totp_secret).now()
        r = unauth_client.post("/auth/verify-2fa", json={"code": code})
        assert r.status_code == 401
        assert unauth_client.cookies.get("access_token") is None

    def test_it_reaches_no_other_route(self, unauth_client, db):
        """Every route the app serves, with the setup cookie in every cookie a
        route reads, answers 401 — save the two it exists for and the ones that
        answer anybody (sign in, sign out, the health checks)."""
        admin = _account(db)
        token = _setup_token(admin)
        open_to_all = {
            ("POST", "/auth/login"),
            ("POST", "/auth/logout"),
            ("GET", "/health"),
            ("GET", "/health/ready"),
            ("POST", START),
            ("POST", CONFIRM),
        }
        # What the routes that read the cookie themselves would want, so that
        # they get as far as reading it.
        body = {
            "code": "123456",
            "current_password": PASSWORD,
            "new_password": "Another1pw",
        }
        reached = []
        tried = 0
        for route in api_routes(app):
            path = re.sub(r"\{[^}]+\}", "1", route.path)
            for method in route.methods - {"HEAD", "OPTIONS"}:
                if (method, route.path) in open_to_all:
                    continue
                _as(
                    unauth_client,
                    {
                        "pre_mfa_token": token,
                        "access_token": token,
                        "refresh_token": token,
                    },
                )
                r = unauth_client.request(method, path, json=body)
                tried += 1
                if r.status_code != 401:
                    reached.append(f"{method} {route.path} -> {r.status_code}")
        assert tried > 100
        assert not reached, reached
        db.refresh(admin)
        assert admin.totp_secret is None and not admin.totp_enabled
        assert admin.hashed_password and admin.last_login is None


@pytest.mark.integration
class TestEveryoneElseAsBefore:
    def test_an_admin_with_one_gets_the_code_check(self, unauth_client, db):
        _, totp = _with_two_factor(db)
        assert _sign_in(unauth_client).json() == {"requires_2fa": True}
        r = unauth_client.post("/auth/verify-2fa", json={"code": totp.now()})
        assert r.status_code == 200
        assert unauth_client.get("/users").status_code == 200

    @pytest.mark.parametrize("role", [r for r in ALL_ROLES if r != "admin"])
    def test_any_other_role_is_let_in_on_a_password(self, unauth_client, db, role):
        _account(db, role=role)
        r = _sign_in(unauth_client)
        assert r.status_code == 200
        assert r.json()["requires_2fa"] is False
        assert "requires_2fa_setup" not in r.json()
        assert r.json()["user"]["role"] == role
        assert unauth_client.cookies.get("access_token")
        assert unauth_client.cookies.get("pre_mfa_token") is None

    def test_a_wrong_password_is_still_just_a_wrong_password(self, unauth_client, db):
        _account(db)
        r = _sign_in(unauth_client, password="Wrong1pass")
        assert r.status_code == 401
        assert unauth_client.cookies.get("pre_mfa_token") is None


@pytest.mark.integration
class TestAnAdminOnAPasswordSomeoneElseChose:
    """A new admin, or one whose password and second factor were both reset:
    their own password first, so no second factor is bound to one that two
    people know, then the second factor, then in."""

    def test_chooses_a_password_then_sets_up_the_second_factor(self, unauth_client, db):
        admin = _account(db, must_change_password=True)
        r = _sign_in(unauth_client)
        assert r.status_code == 200
        assert r.json()["user"]["must_change_password"] is True
        # Signed in as far as choosing a password, and no further.
        assert unauth_client.get("/users").status_code == 403
        assert unauth_client.post(START).status_code == 401
        given = dict(unauth_client.cookies)

        r = unauth_client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": "MyOwn2pass"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["requires_2fa_setup"] is True
        # The new password is not a session: only the setup cookie is given.
        assert unauth_client.cookies.get("access_token") is None
        assert unauth_client.cookies.get("refresh_token") is None
        assert unauth_client.cookies.get("pre_mfa_token")

        totp = pyotp.TOTP(unauth_client.post(START).json()["secret"])
        r = unauth_client.post(CONFIRM, json={"code": totp.now()})
        assert r.status_code == 200
        assert r.json()["user"]["must_change_password"] is False
        assert unauth_client.get("/users").status_code == 200
        # The cookies from the given password are dead.
        assert _as(unauth_client, given).get("/users/me").status_code == 401
        db.refresh(admin)
        assert admin.totp_enabled and not admin.must_change_password

    def test_one_who_has_a_second_factor_changes_the_password_as_before(
        self, unauth_client, db
    ):
        admin, totp = _with_two_factor(db, must_change_password=True)
        _sign_in(unauth_client)
        unauth_client.post("/auth/verify-2fa", json={"code": totp.now()})
        r = unauth_client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": "MyOwn2pass"},
        )
        assert r.status_code == 200
        assert "requires_2fa_setup" not in r.json()
        assert unauth_client.get("/users").status_code == 200

    def test_staff_change_theirs_and_go_on_in_as_before(self, unauth_client, db):
        _account(db, role="staff", must_change_password=True)
        _sign_in(unauth_client)
        r = unauth_client.post(
            "/auth/change-password",
            json={"current_password": PASSWORD, "new_password": "MyOwn2pass"},
        )
        assert r.status_code == 200
        assert "requires_2fa_setup" not in r.json()
        assert unauth_client.get("/customers").status_code == 200


@pytest.mark.integration
class TestTheSetupRoutesAreRateLimited:
    def test_guessing_codes(self, unauth_client, db):
        _account(db)
        _sign_in(unauth_client)
        unauth_client.post(START)
        answers = [
            unauth_client.post(CONFIRM, json={"code": "000000"}).status_code
            for _ in range(10)
        ]
        assert 429 in answers
        assert (
            "Too many requests"
            in unauth_client.post(CONFIRM, json={"code": "000000"}).json()["detail"]
        )

    def test_asking_for_codes(self, unauth_client, db):
        _account(db)
        _sign_in(unauth_client)
        answers = [unauth_client.post(START).status_code for _ in range(15)]
        assert 429 in answers


def _cookies(user):
    version = user.token_version or 0
    return {
        "access_token": create_access_token(
            user.id, user.role, mfa_verified=True, token_version=version
        ),
        "refresh_token": create_refresh_token(user.id, token_version=version),
    }


@pytest.mark.integration
class TestResettingAnothersSecondFactor:
    """Through real cookies: an admin who has a second factor acting on others."""

    @pytest.fixture
    def boss(self, db):
        """An admin with a second factor, to act as."""
        admin, _ = _with_two_factor(db, username="boss")
        return admin

    def _reset(self, client, boss, user_id):
        return _as(client, _cookies(boss)).post(f"/users/{user_id}/reset-2fa")

    def test_an_admin_resets_it_and_is_told_the_account_as_it_now_is(
        self, unauth_client, db, boss
    ):
        person, _ = _with_two_factor(db, username="other", role="staff")
        before = person.token_version or 0
        r = self._reset(unauth_client, boss, person.id)
        assert r.status_code == 200, r.text
        assert r.json()["username"] == "other" and r.json()["totp_enabled"] is False
        assert "totp_secret" not in r.json() and "hashed_password" not in r.json()
        db.refresh(person)
        assert person.totp_secret is None and not person.totp_enabled
        assert person.token_version == before + 1

    def test_an_admin_so_reset_sets_it_up_again_at_next_sign_in(
        self, unauth_client, db, boss
    ):
        other, _ = _with_two_factor(db, username="other")
        assert self._reset(unauth_client, boss, other.id).status_code == 200
        r = _sign_in(unauth_client, "other")
        assert r.json() == {"requires_2fa": False, "requires_2fa_setup": True}
        totp = pyotp.TOTP(unauth_client.post(START).json()["secret"])
        assert unauth_client.post(CONFIRM, json={"code": totp.now()}).status_code == 200

    def test_anyone_else_so_reset_signs_in_on_a_password(self, unauth_client, db, boss):
        staff, _ = _with_two_factor(db, username="other", role="staff")
        assert self._reset(unauth_client, boss, staff.id).status_code == 200
        r = _sign_in(unauth_client, "other")
        assert r.json()["requires_2fa"] is False
        assert r.json()["user"]["username"] == "other"

    def test_their_sessions_and_a_sign_in_half_done_end(self, unauth_client, db, boss):
        other, totp = _with_two_factor(db, username="other")
        theirs = _cookies(other)
        halfway = create_pre_mfa_token(other.id, other.token_version or 0)
        assert _as(unauth_client, theirs).get("/users/me").status_code == 200

        assert self._reset(unauth_client, boss, other.id).status_code == 200
        assert _as(unauth_client, theirs).get("/users/me").status_code == 401
        assert _as(unauth_client, theirs).post("/auth/refresh").status_code == 401
        r = _as(unauth_client, {"pre_mfa_token": halfway}).post(
            "/auth/verify-2fa", json={"code": totp.now()}
        )
        assert r.status_code == 401

    def test_not_their_own(self, unauth_client, db, boss):
        r = self._reset(unauth_client, boss, boss.id)
        assert r.status_code == 400
        assert "Another admin" in r.json()["detail"]
        db.refresh(boss)
        assert boss.totp_enabled and boss.totp_secret

    def test_nor_their_own_by_way_of_a_password_reset(self, unauth_client, db, boss):
        # The password reset can clear a second factor too: not one's own, or
        # the rule above has a way round it.
        before = boss.hashed_password
        r = _as(unauth_client, _cookies(boss)).post(
            f"/users/{boss.id}/reset-password",
            json={"new_password": "MyOwn2pass", "clear_2fa": True},
        )
        assert r.status_code == 400
        assert "Another admin" in r.json()["detail"]
        db.refresh(boss)
        assert boss.totp_enabled and boss.totp_secret
        assert boss.hashed_password == before

    def test_their_own_password_reset_leaves_their_second_factor(
        self, unauth_client, db, boss
    ):
        r = _as(unauth_client, _cookies(boss)).post(
            f"/users/{boss.id}/reset-password", json={"new_password": "MyOwn2pass"}
        )
        assert r.status_code == 200
        db.refresh(boss)
        assert boss.totp_enabled and boss.totp_secret

    def test_not_an_account_without_one(self, unauth_client, db, boss):
        person = _account(db, username="other", role="staff")
        r = self._reset(unauth_client, boss, person.id)
        assert r.status_code == 400
        assert "no two-factor" in r.json()["detail"]

    def test_not_an_account_that_is_not_there(self, unauth_client, boss):
        assert self._reset(unauth_client, boss, 999999).status_code == 404

    @pytest.mark.parametrize("role", [r for r in ALL_ROLES if r != "admin"])
    def test_nobody_but_an_admin(self, unauth_client, db, role):
        person, _ = _with_two_factor(db, username="other", role="staff")
        them = _account(db, username="them", role=role)
        r = _as(unauth_client, _cookies(them)).post(f"/users/{person.id}/reset-2fa")
        assert r.status_code == 403
        db.refresh(person)
        assert person.totp_enabled

    def test_not_without_signing_in(self, unauth_client, db):
        person, _ = _with_two_factor(db, username="other", role="staff")
        unauth_client.cookies.clear()
        assert unauth_client.post(f"/users/{person.id}/reset-2fa").status_code == 401

    def test_it_is_recorded_as_other_changes_to_an_account_are(
        self, unauth_client, db, boss, caplog
    ):
        person, _ = _with_two_factor(db, username="other", role="staff")
        with caplog.at_level(logging.INFO, logger="app.routers.users"):
            self._reset(unauth_client, boss, person.id)
        assert "user other: second factor reset, by boss" in caplog.text


LOCKED = "Too many failed sign-in attempts"


def _from(address):
    """A request from this address, as far as the rate limits can tell."""
    return {"X-Forwarded-For": address}


def _a_code_that_will_last(totp):
    """The code now, with a few seconds of its step still to run, so a test
    that uses it more than once does not cross into the next step."""
    left = totp.interval - time.time() % totp.interval
    if left < 5:
        time.sleep(left + 0.1)
    return totp.now()


@pytest.mark.integration
class TestEveryWayOutEndsTheSetupCookie:
    """For ten minutes the setup cookie is all it takes — no code — to bind an
    authenticator to the account and be signed in. Leaving the attempt, by
    signing out or by someone signing in on the same browser, ends it."""

    def test_signing_out(self, unauth_client, db):
        admin = _account(db)
        assert _sign_in(unauth_client).json()["requires_2fa_setup"] is True
        assert unauth_client.post("/auth/logout").status_code == 200
        assert unauth_client.cookies.get("pre_mfa_token") is None
        assert unauth_client.post(START).status_code == 401
        db.refresh(admin)
        assert admin.totp_secret is None

    def test_someone_else_signing_in_on_the_same_browser(self, unauth_client, db):
        admin = _account(db)
        _account(db, username="clerk", role="staff")
        assert _sign_in(unauth_client).json()["requires_2fa_setup"] is True
        # Not _sign_in, which starts from no cookies: the same browser.
        r = unauth_client.post(
            "/auth/login", json={"username": "clerk", "password": PASSWORD}
        )
        assert r.json()["user"]["username"] == "clerk"
        assert unauth_client.cookies.get("pre_mfa_token") is None
        assert unauth_client.post(START).status_code == 401
        db.refresh(admin)
        assert admin.totp_secret is None


@pytest.mark.integration
class TestASecondFactorInUseIsNotReplacedFromASession:
    """The session routes once wrote a new secret over the one in use before any
    code from it came back: the owner's authenticator stopped working, and a
    session left open somewhere could bind the account to another phone."""

    def test_setting_up_again_is_refused_and_the_one_in_use_still_works(
        self, unauth_client, db
    ):
        admin, totp = _with_two_factor(db)
        in_use = admin.totp_secret
        r = _as(unauth_client, _cookies(admin)).post("/auth/setup-2fa")
        assert r.status_code == 409
        assert "another admin" in r.json()["detail"]
        db.refresh(admin)
        assert admin.totp_secret == in_use and admin.totp_enabled
        assert _sign_in(unauth_client).json() == {"requires_2fa": True}
        r = unauth_client.post("/auth/verify-2fa", json={"code": totp.now()})
        assert r.status_code == 200

    def test_confirming_is_refused_too(self, unauth_client, db):
        admin, totp = _with_two_factor(db)
        r = _as(unauth_client, _cookies(admin)).post(
            "/auth/confirm-2fa", json={"code": totp.now()}
        )
        assert r.status_code == 409
        db.refresh(admin)
        assert admin.totp_enabled


@pytest.mark.integration
class TestWrongCodesCountAgainstTheAccount:
    """The limit per address is walked round by changing address, and the right
    password is no longer the end of it while a code is still to come: five
    wrong codes lock the account as five wrong passwords do."""

    def _wrong_code(self, client, address, totp):
        client.cookies.clear()
        r = client.post(
            "/auth/login",
            json={"username": "person", "password": PASSWORD},
            headers=_from(address),
        )
        assert r.json() == {"requires_2fa": True}
        r = client.post(
            "/auth/verify-2fa",
            json={"code": _not(totp.now())},
            headers=_from(address),
        )
        assert r.status_code == 401

    def test_five_lock_it_from_however_many_addresses(self, unauth_client, db):
        admin, totp = _with_two_factor(db)
        for i in range(MAX_FAILED_LOGINS):
            self._wrong_code(unauth_client, f"203.0.113.{i}", totp)
        # The last sign-in's cookie was issued before the lock: it still holds,
        # the account does not let it in.
        r = unauth_client.post(
            "/auth/verify-2fa",
            json={"code": totp.now()},
            headers=_from("203.0.113.50"),
        )
        assert r.status_code == 429 and LOCKED in r.json()["detail"]
        assert unauth_client.cookies.get("access_token") is None
        unauth_client.cookies.clear()
        r = unauth_client.post(
            "/auth/login",
            json={"username": "person", "password": PASSWORD},
            headers=_from("203.0.113.51"),
        )
        assert r.status_code == 429 and LOCKED in r.json()["detail"]
        db.refresh(admin)
        assert admin.locked_until is not None and admin.last_login is None

    def test_fewer_and_the_right_code_signs_in_and_clears_them(self, unauth_client, db):
        admin, totp = _with_two_factor(db)
        for i in range(MAX_FAILED_LOGINS - 1):
            self._wrong_code(unauth_client, f"198.51.100.{i}", totp)
        db.refresh(admin)
        # The right password between them did not clear them.
        assert admin.failed_login_count == MAX_FAILED_LOGINS - 1
        unauth_client.cookies.clear()
        here = _from("198.51.100.99")
        r = unauth_client.post(
            "/auth/login",
            json={"username": "person", "password": PASSWORD},
            headers=here,
        )
        assert r.json() == {"requires_2fa": True}
        r = unauth_client.post(
            "/auth/verify-2fa", json={"code": totp.now()}, headers=here
        )
        assert r.status_code == 200
        db.refresh(admin)
        assert admin.failed_login_count == 0 and admin.locked_until is None


@pytest.mark.integration
class TestACodeIsGoodOnce:
    """RFC 6238 5.2: a code that has let someone in does not let anyone in again,
    though its 30 seconds have not run out."""

    def test_the_same_code_signs_in_once(self, unauth_client, db):
        _, totp = _with_two_factor(db)
        code = _a_code_that_will_last(totp)
        _sign_in(unauth_client)
        assert (
            unauth_client.post("/auth/verify-2fa", json={"code": code}).status_code
            == 200
        )
        _sign_in(unauth_client)
        r = unauth_client.post("/auth/verify-2fa", json={"code": code})
        assert r.status_code == 401
        assert unauth_client.cookies.get("access_token") is None

    def test_a_new_secret_starts_with_no_code_used(self, unauth_client, db):
        # A step claimed under the old secret is no reason to refuse a code from
        # the new one, though both fall in the same 30 seconds.
        admin = _account(db, totp_last_step=2**31 - 1)
        _sign_in(unauth_client)
        totp = pyotp.TOTP(unauth_client.post(START).json()["secret"])
        r = unauth_client.post(CONFIRM, json={"code": totp.now()})
        assert r.status_code == 200, r.text
        db.refresh(admin)
        assert admin.totp_last_step is not None

    def test_clearing_the_second_factor_clears_the_code_used(self, unauth_client, db):
        boss, _ = _with_two_factor(db, username="boss")
        one, _ = _with_two_factor(db, username="one", totp_last_step=1)
        two, _ = _with_two_factor(db, username="two", totp_last_step=1)
        _as(unauth_client, _cookies(boss))
        assert unauth_client.post(f"/users/{one.id}/reset-2fa").status_code == 200
        r = unauth_client.post(
            f"/users/{two.id}/reset-password",
            json={"new_password": "Another1pw", "clear_2fa": True},
        )
        assert r.status_code == 200
        db.refresh(one)
        db.refresh(two)
        assert one.totp_last_step is None and two.totp_last_step is None
