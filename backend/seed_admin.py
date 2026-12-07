"""
Run once to create the first admin user.

Interactive (local):
    python seed_admin.py

Non-interactive (cloud — no TTY): set these env vars and run the same command:
    ADMIN_USERNAME, ADMIN_EMAIL, ADMIN_PASSWORD   (ADMIN_FULL_NAME optional)
When all three required vars are present the prompts are skipped.

The username and the email must both be ones no account has yet.
"""
import os
import sys
import getpass
from sqlalchemy import func
from app.database import SessionLocal
from app.models.user import User
from app.core.security import MAX_PASSWORD_BYTES, hash_password

def main():
    env_user = os.environ.get("ADMIN_USERNAME")
    env_pass = os.environ.get("ADMIN_PASSWORD")
    if env_user and env_pass:
        # Non-interactive path (cloud deploy / CI)
        username = env_user.strip()
        email = (os.environ.get("ADMIN_EMAIL") or "").strip()
        full_name = (os.environ.get("ADMIN_FULL_NAME") or username).strip()
        password = env_pass
    else:
        username = input("Admin username: ").strip()
        email = input("Admin email: ").strip()
        full_name = input("Full name: ").strip()
        password = getpass.getpass("Password: ").strip()

    # bcrypt reads at most 72 bytes, and from bcrypt 5 refuses a longer
    # password with a traceback instead of quietly ignoring the rest. The
    # sign-in and user forms stop at the same length.
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        print(f"Password must be at most {MAX_PASSWORD_BYTES} bytes.")
        sys.exit(1)

    # Email is unique in the table: an address in use (say, the lost admin's,
    # left in ADMIN_EMAIL when recovering a sole admin) died on the index with
    # a traceback. Compared without case, as the Users screen does.
    if not email:
        print("An email address is required.")
        sys.exit(1)

    db = SessionLocal()
    if db.query(User).filter(User.username == username).first():
        print("Username already exists.")
        sys.exit(1)
    if db.query(User).filter(func.lower(User.email) == func.lower(email)).first():
        print(
            f"The email {email} is already used by another account. Use an "
            "address no account has."
        )
        sys.exit(1)

    user = User(
        username=username,
        email=email,
        full_name=full_name,
        hashed_password=hash_password(password),
        role="admin",
        is_active=True,
    )
    db.add(user)
    db.commit()
    print(
        f"Admin user '{username}' created. Signing in sets up their two-factor "
        "sign-in first."
    )

if __name__ == "__main__":
    main()
