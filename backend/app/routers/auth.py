from fastapi import APIRouter, Depends, HTTPException, Response, Cookie, Request
from sqlalchemy import or_, update
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field, field_validator
from typing import Optional
from datetime import datetime, timedelta, timezone
import math

from app.database import get_db
from app.core.dependencies import get_current_user
from app.models.user import User
from app.core.security import (
    MAX_PASSWORD_CHARS,
    validate_password_strength,
    verify_password,
    hash_password,
    create_access_token,
    create_refresh_token,
    create_pre_mfa_token,
    create_mfa_setup_token,
    MFA_SETUP_MINUTES,
    decode_token,
    generate_totp_secret,
    totp_step,
    totp_qr_base64,
)
from app.core.limiter import limiter
from app.core.config import settings
from app.core.two_factor import must_set_up_two_factor

router = APIRouter(prefix="/auth", tags=["auth"])

COOKIE_OPTS = dict(httponly=True, samesite="lax", secure=settings.is_production)

# Five wrong passwords lock the account for fifteen minutes. Long enough that
# guessing becomes pointless, short enough that a person who fumbled their own
# password is not stuck waiting for an admin. Wrong two-factor codes count
# toward the same five (/verify-2fa).
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15

# The session routes never replace a second factor that is on: the one in use
# would stop working before a code from the new one came back.
_ALREADY_SET_UP = (
    "Two-factor is already set up on this account. For a new phone, another "
    "admin resets it."
)


def _as_utc(value: Optional[datetime]) -> Optional[datetime]:
    """SQLite hands timezone-aware columns back naive; Postgres does not."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class LoginRequest(BaseModel):
    username: str = Field(max_length=50)
    password: str = Field(max_length=MAX_PASSWORD_CHARS)


class MFAVerifyRequest(BaseModel):
    code: str


class MFASetupConfirmRequest(BaseModel):
    code: str


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(max_length=MAX_PASSWORD_CHARS)
    new_password: str = Field(max_length=MAX_PASSWORD_CHARS)

    @field_validator("new_password")
    @classmethod
    def password_strength(cls, v: str) -> str:
        return validate_password_strength(v)


@router.post("/login")
@limiter.limit("10/minute")
def login(
    request: Request,
    body: LoginRequest,
    response: Response,
    db: Session = Depends(get_db),
):
    user = db.query(User).filter(User.username == body.username).first()
    now = datetime.now(timezone.utc)

    # Checked before the password, so a locked account cannot be guessed at
    # while it is locked: even the right password is refused until it expires.
    _refuse_while_locked(user, now)

    if not user or not verify_password(body.password, user.hashed_password):
        if user:
            _count_failure(db, user, now)
        raise HTTPException(status_code=401, detail="Invalid username or password")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account disabled")

    if user.totp_enabled:
        # Half of it is right. The count of failures stands until the code is
        # right too (/verify-2fa): cleared here, every guess at the code would
        # come after a fresh count, and the lock would never come.
        # Issue short-lived pre-MFA token; full access granted after /verify-2fa
        pre_token = create_pre_mfa_token(user.id, user.token_version or 0)
        response.set_cookie("pre_mfa_token", pre_token, max_age=300, **COOKIE_OPTS)
        return {"requires_2fa": True}

    user.failed_login_count = 0
    user.locked_until = None

    # An admin with no second factor yet is not let in on the password alone:
    # it takes them as far as setting one up. Unless the password is one an
    # admin gave them — then they choose their own first (the tokens below
    # reach nothing else) and the change of it sends them here.
    if must_set_up_two_factor(user) and not user.must_change_password:
        db.commit()
        _start_two_factor_setup(response, user)
        return {"requires_2fa": False, "requires_2fa_setup": True}

    # No 2FA configured — issue full tokens. A setup cookie left on this browser
    # by an admin's half-done sign-in goes: it needs no code to finish theirs.
    response.delete_cookie("pre_mfa_token")
    _issue_tokens(response, user)
    user.last_login = datetime.now(timezone.utc)
    db.commit()
    return {"requires_2fa": False, "user": _user_info(user)}


@router.post("/verify-2fa")
@limiter.limit("5/minute")
def verify_2fa(
    request: Request,
    body: MFAVerifyRequest,
    response: Response,
    pre_mfa_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    if not pre_mfa_token:
        raise HTTPException(status_code=401, detail="No pending MFA session")
    payload = decode_token(pre_mfa_token)
    if not payload or payload.get("type") != "pre_mfa":
        raise HTTPException(status_code=401, detail="Invalid or expired MFA session")

    try:
        user_id = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid or expired MFA session")
    # Under the row's lock, so two codes at once are counted one after the
    # other and neither count is lost. One user row and nothing else.
    user = db.query(User).filter(User.id == user_id).with_for_update().first()
    if not user or not user.totp_secret:
        raise HTTPException(status_code=401, detail="User not found")
    # The same two checks every other token gets. Without them a sign-in begun
    # before a password reset or a deactivation could still be finished.
    if not user.is_active or payload.get("tv", 0) != (user.token_version or 0):
        raise HTTPException(status_code=401, detail="Invalid or expired MFA session")
    # Wrong codes count against the account as wrong passwords do: the limit
    # per address is walked round by changing address. A cookie issued before
    # the lock is still a valid cookie; the locked account does not let it in.
    now = datetime.now(timezone.utc)
    _refuse_while_locked(user, now)
    if not _accept_totp(db, user, body.code):
        _count_failure(db, user, now)
        raise HTTPException(status_code=401, detail="Invalid 2FA code")

    user.failed_login_count = 0
    user.locked_until = None
    response.delete_cookie("pre_mfa_token")
    _issue_tokens(response, user)
    user.last_login = datetime.now(timezone.utc)
    db.commit()
    return {"user": _user_info(user)}


@router.post("/setup-2fa-at-sign-in")
@limiter.limit("10/minute")
def setup_2fa_at_sign_in(
    request: Request,
    pre_mfa_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    """A code to scan, for an admin part-way through signing in who has no
    second factor yet. The same generator as /setup-2fa; only the setup
    cookie from /login (or /change-password) lets anyone this far."""
    user = _setting_up(pre_mfa_token, db)
    secret = generate_totp_secret()
    user.totp_secret = secret
    user.totp_last_step = None
    db.commit()
    return {
        "qr_code": totp_qr_base64(secret, user.username),
        "secret": secret,  # for typing in when the code cannot be scanned
    }


@router.post("/confirm-2fa-at-sign-in")
@limiter.limit("5/minute")
def confirm_2fa_at_sign_in(
    request: Request,
    body: MFASetupConfirmRequest,
    response: Response,
    pre_mfa_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    """The first code from the authenticator: turns the second factor on and
    signs the person in, as a sign-in with a code does."""
    user = _setting_up(pre_mfa_token, db)
    # 400, not 401, for a code that is not right: the attempt is still open,
    # and the website reads a 401 as signed out.
    if not user.totp_secret:
        raise HTTPException(
            status_code=400, detail="Ask for a code to scan first, then enter its code."
        )
    if not _accept_totp(db, user, body.code):
        raise HTTPException(
            status_code=400,
            detail="That code is not right. Enter the code the app shows now.",
        )
    user.totp_enabled = True
    response.delete_cookie("pre_mfa_token")
    _issue_tokens(response, user)
    user.last_login = datetime.now(timezone.utc)
    db.commit()
    return {"user": _user_info(user)}


@router.post("/setup-2fa")
def setup_2fa(
    access_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    """Returns a QR code for the authenticated user to scan in their authenticator app."""
    user = _require_authenticated(access_token, db)
    # Never over one that is on: the secret was written here before any code
    # from the new one came back, so the owner's authenticator stopped working
    # and an open session could move the account to another phone.
    if user.totp_enabled:
        raise HTTPException(status_code=409, detail=_ALREADY_SET_UP)
    secret = generate_totp_secret()
    user.totp_secret = secret
    user.totp_last_step = None
    db.commit()
    return {
        "qr_code": totp_qr_base64(secret, user.username),
        "secret": secret,  # show once so user can enter manually if needed
    }


@router.post("/confirm-2fa")
def confirm_2fa(
    body: MFASetupConfirmRequest,
    access_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    """Verifies the first TOTP code after setup to confirm the user scanned correctly."""
    user = _require_authenticated(access_token, db)
    if user.totp_enabled:
        raise HTTPException(status_code=409, detail=_ALREADY_SET_UP)
    if not user.totp_secret:
        raise HTTPException(status_code=400, detail="Run /setup-2fa first")
    if not _accept_totp(db, user, body.code):
        raise HTTPException(status_code=400, detail="Invalid code — scan QR again")
    user.totp_enabled = True
    db.commit()
    return {"message": "2FA enabled successfully"}


@router.post("/refresh")
def refresh(
    response: Response,
    refresh_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    if not refresh_token:
        raise HTTPException(status_code=401, detail="No refresh token")
    payload = decode_token(refresh_token)
    if not payload or payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    try:
        user_id = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found")
    if payload.get("tv", 0) != user.token_version:
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    access = create_access_token(
        user.id, user.role, mfa_verified=True, token_version=user.token_version
    )
    response.set_cookie("access_token", access, max_age=1800, **COOKIE_OPTS)
    return {"ok": True}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie("access_token")
    response.delete_cookie("refresh_token")
    # The setup cookie too: it needs no code to bind an authenticator and sign
    # in, so it must not outlive leaving the sign-in. The token version is left
    # alone — signing out here does not end the account's other sessions.
    response.delete_cookie("pre_mfa_token")
    return {"ok": True}


@router.post("/change-password")
def change_password(
    body: ChangePasswordRequest,
    response: Response,
    access_token: Optional[str] = Cookie(default=None),
    db: Session = Depends(get_db),
):
    user = _require_authenticated(access_token, db, allow_temporary_password=True)
    if not verify_password(body.current_password, user.hashed_password):
        raise HTTPException(status_code=400, detail="Current password incorrect")
    # Typing the one an admin gave back in would clear the flag below and
    # leave the password still known to two people.
    if verify_password(body.new_password, user.hashed_password):
        raise HTTPException(
            status_code=400,
            detail="The new password has to be different from the current one.",
        )
    user.hashed_password = hash_password(body.new_password)
    user.must_change_password = False
    # Invalidate every previously-issued JWT (e.g. on other devices)...
    user.token_version = (user.token_version or 0) + 1
    db.commit()
    # An admin with no second factor is never given a session: the new
    # password takes them as far as setting one up, as signing in with it
    # would. The cookies they had end with the version bump above.
    if must_set_up_two_factor(user):
        response.delete_cookie("access_token")
        response.delete_cookie("refresh_token")
        _start_two_factor_setup(response, user)
        return {"message": "Password updated", "requires_2fa_setup": True}
    # ...then re-issue fresh tokens so the current session stays signed in.
    _issue_tokens(response, user)
    return {"message": "Password updated"}


# ── helpers ──────────────────────────────────────────────────────────────────


def _issue_tokens(response: Response, user: User):
    from app.core.config import settings

    access = create_access_token(
        user.id, user.role, mfa_verified=True, token_version=user.token_version
    )
    refresh = create_refresh_token(user.id, token_version=user.token_version)
    response.set_cookie(
        "access_token",
        access,
        max_age=settings.ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        **COOKIE_OPTS,
    )
    response.set_cookie(
        "refresh_token",
        refresh,
        max_age=settings.REFRESH_TOKEN_EXPIRE_DAYS * 86400,
        **COOKIE_OPTS,
    )


def _start_two_factor_setup(response: Response, user: User):
    """The cookie between the password and the first code, for an account that
    must set up a second factor. Same cookie name as the code check's; its
    token's type says which of the two it is."""
    token = create_mfa_setup_token(user.id, user.token_version or 0)
    response.set_cookie(
        "pre_mfa_token", token, max_age=MFA_SETUP_MINUTES * 60, **COOKIE_OPTS
    )


def _setting_up(token: Optional[str], db: Session) -> User:
    """The account a setup cookie was issued to, while it still holds."""
    expired = HTTPException(
        status_code=401,
        detail="Signing in took too long. Sign in again to set up two-factor.",
    )
    if not token:
        raise HTTPException(status_code=401, detail="Sign in first.")
    payload = decode_token(token)
    if not payload or payload.get("type") != "mfa_setup":
        raise expired
    try:
        user_id = int(payload["sub"])
    except (ValueError, TypeError):
        raise expired
    # Under the row's lock, held to the commit: a setup and a confirm at once
    # take turns, so the check below is still true when the route writes. Read
    # without it, a setup that read "not on" could write its secret after a
    # confirm committed, leaving the factor on with a secret nobody scanned.
    # One user row and nothing else, so the lock order is not touched.
    user = db.query(User).filter(User.id == user_id).with_for_update().first()
    # A reset or a deactivation part-way through ends the attempt, as it does
    # every other token.
    if not user or not user.is_active:
        raise expired
    if payload.get("tv", 0) != (user.token_version or 0):
        raise expired
    # Until an admin has a second factor the password is all it takes to get
    # here, so two people may be part-way at once. Whoever finished first holds
    # the account: the other's cookie must not swap its secret for theirs.
    if user.totp_enabled:
        raise HTTPException(
            status_code=409,
            detail="Two-factor is already set up on this account. Sign in with its code.",
        )
    return user


def _refuse_while_locked(user: Optional[User], now: datetime) -> None:
    """429 while the account is locked — before the password is checked, and
    before the code is: even the right one is refused until the lock runs out."""
    locked_until = _as_utc(user.locked_until) if user else None
    if locked_until and locked_until > now:
        minutes = math.ceil((locked_until - now).total_seconds() / 60)
        raise HTTPException(
            status_code=429,
            detail=(
                f"Too many failed sign-in attempts. Try again in {minutes} "
                f"minute{'s' if minutes != 1 else ''}, or ask an admin to reset "
                "the password."
            ),
        )


def _count_failure(db: Session, user: User, now: datetime) -> None:
    """One more wrong password or code; the MAX_FAILED_LOGINS-th locks it."""
    user.failed_login_count = (user.failed_login_count or 0) + 1
    if user.failed_login_count >= MAX_FAILED_LOGINS:
        user.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
        user.failed_login_count = 0
    db.commit()


def _accept_totp(db: Session, user: User, code: str) -> bool:
    """The code is right now and its 30-second step not used on this account
    before (RFC 6238 5.2: a code is good once).

    The step is claimed by one conditional UPDATE, so of two requests with the
    same code only the first to write is accepted. The caller commits.
    """
    step = totp_step(user.totp_secret, code) if user.totp_secret else None
    if step is None:
        return False
    claimed = db.execute(
        update(User)
        .where(
            User.id == user.id,
            or_(User.totp_last_step.is_(None), User.totp_last_step < step),
        )
        .values(totp_last_step=step)
    )
    return claimed.rowcount == 1


def _require_authenticated(
    token: Optional[str], db: Session, allow_temporary_password: bool = False
) -> User:
    if not token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    payload = decode_token(token)
    if not payload or payload.get("type") != "access" or not payload.get("mfa"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    try:
        user_id = int(payload["sub"])
    except (ValueError, TypeError):
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = db.query(User).filter(User.id == user_id).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if payload.get("tv", 0) != user.token_version:
        raise HTTPException(status_code=401, detail="Not authenticated")
    # Still on a password an admin chose: only the change of it is open — not
    # least the second factor, or whoever else knows the given password could
    # bind the account to their own authenticator first.
    if user.must_change_password and not allow_temporary_password:
        get_current_user(user)
    return user


def _user_info(user: User) -> dict:
    return {
        "id": user.id,
        "username": user.username,
        "full_name": user.full_name,
        "email": user.email,
        "role": user.role,
        "totp_enabled": user.totp_enabled,
        "must_change_password": user.must_change_password,
    }
