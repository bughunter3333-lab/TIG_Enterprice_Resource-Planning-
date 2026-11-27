# Admins sign in with two-factor (2026-11-27)

Owner decision 2026-11-27: two-factor sign-in is "Required at next sign-in" for
admins, and nobody may be locked out. Other roles keep it optional.

## Who has to

`TWO_FACTOR_ROLES = ("admin",)` in `backend/app/core/two_factor.py` is the one
place the roles are named; `must_set_up_two_factor(user)` (role in it, no second
factor on) is the one test, and only the sign-in (`routers/auth.py`) reads it.

## Signing in

- **Admin with a second factor:** unchanged. `/auth/login` answers
  `{"requires_2fa": true}` with the 5-minute pre-MFA cookie, and
  `/auth/verify-2fa` takes the code.
- **Admin without one:** the right password answers
  `{"requires_2fa": false, "requires_2fa_setup": true}` and sets the
  `pre_mfa_token` cookie only — no access or refresh cookie, and `last_login` is
  not stamped. The token in it is of type `mfa_setup`, lasts 10 minutes (time
  to install an authenticator app) and carries the account's token version.
  - `POST /auth/setup-2fa-at-sign-in` hands out a new secret and its QR code,
    from the same generator as `/auth/setup-2fa` (`generate_totp_secret`,
    `totp_qr_base64`). The secret is held but not on until a code from it comes
    back; asking again replaces it.
  - `POST /auth/confirm-2fa-at-sign-in` `{"code"}`: the right code turns the
    second factor on, removes the setup cookie and issues the same access and
    refresh cookies as any sign-in (`_issue_tokens`), stamps `last_login`, and
    answers `{"user": …}` as `/auth/verify-2fa` does. A wrong code is a 400 (not
    a 401: the website reads a 401 as signed out) and they may try again while
    the cookie lasts; a code before one was handed out is a 400.
- **Every other role:** unchanged — in on a password, or the code check if they
  turned it on.

### The setup token opens two routes and nothing else

Every gate reads the token's type (`access`, `refresh`, `pre_mfa`); `mfa_setup`
is none of them, and the two setup routes accept nothing else. Proved by
`test_it_reaches_no_other_route`, which puts the setup token in every cookie a
route reads and calls every route the app serves: all answer 401 save the two
setup routes and the ones that answer anybody (sign in, sign out, health). The
code-check token does not open setup, and the setup token does not pass the
code check.

- No cookie: 401 "Sign in first."
- Run out, the wrong type, a token version that has moved (a password or
  two-factor reset part-way), or the account switched off: 401 "Signing in took
  too long. Sign in again to set up two-factor." The screen says so and offers
  "Back to sign in".
- Already set up: 409. Until an admin has a second factor the password is all it
  takes to get this far, so two people may be part-way at once; whoever finishes
  first holds the account and the other's cookie cannot swap its secret. That is
  no weaker than before, when the password alone let them in.

### Rate limits

Per address, as `/auth/login` (10 a minute) and `/auth/verify-2fa` (5 a minute):
`/auth/setup-2fa-at-sign-in` 10 a minute, `/auth/confirm-2fa-at-sign-in` 5 a
minute. The per-account lockout (5 wrong passwords, 15 minutes) stays on the
password, which comes first.

## An admin on a password someone else chose

A new admin, or one whose password was reset by another admin, chooses their own
password first and sets up the second factor after, so no factor is ever bound
to a password two people know (`_require_authenticated` already keeps the
second-factor routes shut until then). Sign-in gives the restricted session as
before (only the change of password and `GET /users/me`); `/auth/change-password`
then answers `requires_2fa_setup: true`, removes the session cookies (its token
version bump has ended them) and sets the setup cookie. The new password alone
is never a session.

The same goes for an admin without a second factor who changes their password
from Settings in a session opened before this change: they are signed out at
their next request and set it up at sign-in.

## Sessions already open

"At next sign-in": a session open when this ships keeps working until it ends
(the refresh token's 7 days); nobody is cut off mid-day. Decision: a person
promoted to admin keeps their session too — the requirement meets them at their
next sign-in, as it meets everyone else.

## SSO

`users.sso_provider` and `sso_subject` are forward declarations with no writer
(`tests/unit/unwritten_columns.json`); there is no SSO sign-in route. Every
sign-in is `/auth/login`, so the requirement applies to every admin whatever
those columns hold. Decision: when an SSO flow is built it decides there — if the
identity provider enforces MFA and says so in what it sends (an `amr` claim),
that path may count it as the second factor and skip this one. Until then there
is nothing to exempt.

## Recovery: nobody is stranded

- **Reset two-factor** — `POST /users/{id}/reset-2fa`, admin only
  (`require_admin`). Clears `totp_enabled` and `totp_secret`, bumps
  `token_version` (their sessions and any sign-in half done end), leaves the
  password alone (a lost phone is not a lost password), and is logged as every
  other change to an account is: `user <name>: second factor reset, by <admin>`.
  Answers the account (`UserOut`). Refused: one's own account (400 — whoever
  holds the session must not be able to strip its second factor), an account
  without one (400), one that does not exist (404). On the Users screen it is a
  "Reset two-factor" button on another account that has it, behind a
  confirmation that says what happens next.
- The existing password reset can also clear the second factor (`clear_2fa`,
  for a lost phone and a lost password together). It is now refused on one's own
  account for the same reason, and the Users screen no longer offers it there.
- An admin so reset sets it up again at their next sign-in; anyone else signs in
  on their password until they turn it on again.

### A sole admin who loses their phone

There is no other admin to reset it, and no public route is added for it. The
existing path: run the **Migrate database** workflow from the GitHub Actions tab
(`.github/workflows/migrate.yml`) with "Also create the first admin user" ticked,
after setting the `ADMIN_USERNAME`, `ADMIN_EMAIL` and `ADMIN_PASSWORD` repository
secrets to a **new** username (`backend/seed_admin.py` refuses one that exists).
That makes a second admin with no second factor and a password of their own
(`must_change_password` is off). Signing in as it sets up its two-factor; from
the Users screen it resets the lost admin's two-factor; the lost admin sets up
again at their next sign-in; the recovery account is then deactivated. With a
terminal and the database URL, `python seed_admin.py` does the same. It needs
someone who can edit the repository's secrets — the protection is who holds
GitHub, not the app. Keeping two admins avoids needing it.

## The screens

- `frontend/src/modules/auth/TwoFactorSetup.jsx`, inside the sign-in card:
  "Set up two-factor sign-in", one line — "Scan with an authenticator app, then
  enter the 6-digit code." — the QR code and the key in fours for typing in
  (both `data-sensitive`, so a crash report's screenshot never shows them), the
  code field and Activate. A wrong code is shown and the field cleared; "Back to
  sign in" starts again. The code to scan is asked for once on arriving (each
  ask makes a new secret, and a second would leave the one on screen not the one
  the server holds).
- `LoginScreen.jsx` goes there on `requires_2fa_setup`; the right code signs the
  person in as a normal sign-in does (`onLogin(user)`). Going back clears the
  password.
- `ChoosePasswordScreen.jsx` goes there when the change of password answers
  `requires_2fa_setup`; going back signs out.

## Tests

- `backend/tests/integration/test_admin_two_factor.py`: an admin without (asked
  to set up, not let in; given the code; the first code signs in; a wrong code
  refused and retried; a code before setup), the setup cookie (absent, run out,
  reset or switched off part-way, the two token types kept apart, every other
  route refused), an admin with one and every other role as before, the
  password-first order, the rate limits, and the reset (by another admin, not
  one's own by either route, not without a second factor, not by any other
  role, not signed out, its log line).
- `backend/tests/unit/test_access_gates.py` lists the two setup routes with the
  sign-in routes that answer before anyone is signed in.
- `frontend/src/__tests__/LoginScreen.test.jsx`,
  `modules/auth/__tests__/ChoosePasswordScreen.test.jsx`,
  `modules/users/__tests__/UsersModule.test.jsx`.

## Left as found

- The authenticated E2E smoke (`frontend/e2e/smoke.spec.js`, `E2E_USERNAME`)
  now needs a non-admin account, or an admin with a second factor (it stops at
  the code check, which the smoke accepts).
- The "Set up two-factor authentication" link on the sign-in card calls
  `/auth/setup-2fa`, which needs a session, so from there it answers "Not
  authenticated".
