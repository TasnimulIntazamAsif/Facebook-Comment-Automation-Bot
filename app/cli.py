# app/cli.py
"""
Admin commands:
    python -m app.cli create-admin            # prompts for email, name, password
    python -m app.cli make-admin EMAIL        # promote an existing account to admin
"""
import argparse
import getpass
import sys
from datetime import datetime

from app.database import get_session
from app.models import UserRole, UserStatus
from app.services.audit import audit
from app.services.users import create_user, get_user_by_email


def create_admin() -> int:
    email = input("Admin email: ").strip()
    name = input("Name: ").strip()
    password = getpass.getpass("Password: ")
    if password != getpass.getpass("Repeat password: "):
        print("Passwords do not match")
        return 1
    db = get_session()
    try:
        create_user(db, email, name, password, role=UserRole.ADMIN, status=UserStatus.ACTIVE)
        db.commit()
        print(f"Admin created: {email}")
        return 0
    except ValueError as e:
        print(f"Error: {e}")
        return 1
    finally:
        db.close()


def make_admin(email: str) -> int:
    db = get_session()
    try:
        user = get_user_by_email(db, email)
        if not user:
            print(f"No account with email {email}")
            return 1
        user.role = UserRole.ADMIN
        if user.status != UserStatus.ACTIVE:
            user.status = UserStatus.ACTIVE
            user.approved_at = datetime.now()
        audit(db, None, "user.make_admin", "user", user.id, email)
        db.commit()
        print(f"{email} is now an admin")
        return 0
    finally:
        db.close()


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("create-admin", help="Create a new admin account")
    p = sub.add_parser("make-admin", help="Promote an existing account to admin")
    p.add_argument("email")
    args = parser.parse_args()
    if args.command == "create-admin":
        return create_admin()
    return make_admin(args.email)


if __name__ == "__main__":
    sys.exit(main())
