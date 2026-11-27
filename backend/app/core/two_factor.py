"""Which accounts must have a second factor before they are let in.

Owner decision 2026-11-27: an admin signs in with a password and a code from an
authenticator app, and an admin who has no authenticator yet sets one up at
their next sign-in. The other roles may turn it on and need not. The roles are
named here once; the sign-in (routers/auth.py) reads them and nothing else
decides it. Spec: docs/superpowers/specs/2026-11-27-admin-two-factor.md.
"""

from app.models.user import User

TWO_FACTOR_ROLES = ("admin",)


def must_set_up_two_factor(user: User) -> bool:
    """The account's role needs a second factor, and the account has none yet."""
    return user.role in TWO_FACTOR_ROLES and not user.totp_enabled
