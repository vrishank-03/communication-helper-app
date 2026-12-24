#!/usr/bin/env python
# scripts/manage_admins.py
"""
Administrator account management CLI (Phase 0.3A).

Supports:
  - create          Create a named administrator (prompts securely for password via getpass)
  - disable         Disable an administrator and immediately revoke active sessions
  - enable          Re-enable a disabled administrator
  - reset-password  Reset an administrator's password and revoke active sessions
  - list            List all administrator accounts (never prints password hashes)

Examples:
  python scripts/manage_admins.py create --email admin@oll.co --name "Master Trainer" --role SUPERADMIN
  python scripts/manage_admins.py list
  python scripts/manage_admins.py disable --email reviewer@oll.co --reason "Offboarded"
  python scripts/manage_admins.py enable --email reviewer@oll.co
  python scripts/manage_admins.py reset-password --email admin@oll.co
"""

import argparse
from datetime import datetime
import getpass
import os
from pathlib import Path
import sys

# Ensure repository root is on sys.path when invoked directly as `python scripts/manage_admins.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import ADMIN_ROLES
from core.database import SchemaVersionError, verify_db_schema
from services.admin_auth import (
    AdminAuthError,
    MIN_PASSWORD_LENGTH,
    create_admin,
    list_admins,
    reset_admin_password,
    set_admin_status,
)


def _read_password(args: argparse.Namespace, *, prompt_label: str = "Password") -> str:
    """
    Read a password securely without ever accepting plaintext passwords in CLI argv.
    Priority: `--password-stdin` -> `--password-env` -> interactive `getpass`.
    """
    if getattr(args, "password_stdin", False):
        pw = sys.stdin.readline().rstrip("\r\n")
        if not pw:
            raise ValueError("No password received on stdin.")
        return pw

    env_var = getattr(args, "password_env", None)
    if env_var:
        pw = os.environ.get(env_var, "")
        if not pw:
            raise ValueError(f"Environment variable '{env_var}' is unset or empty.")
        return pw

    pw1 = getpass.getpass(f"{prompt_label} (min {MIN_PASSWORD_LENGTH} chars): ")
    pw2 = getpass.getpass(f"Confirm {prompt_label.lower()}: ")
    if pw1 != pw2:
        raise ValueError("Passwords do not match.")
    return pw1


def _add_password_source_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from a single line on standard input (for non-interactive automation).",
    )
    group.add_argument(
        "--password-env",
        metavar="ENV_VAR",
        help="Read the password from the specified environment variable.",
    )


def _fmt_ts(val) -> str:
    if isinstance(val, datetime):
        return val.astimezone().strftime("%Y-%m-%d %H:%M")
    return str(val)[:16] if val else "-"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="manage_admins.py",
        description="Manage named administrator accounts for OLL Educator Evaluation System.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # create
    p_create = sub.add_parser("create", help="Create a new administrator account.")
    p_create.add_argument("--email", required=True, help="Administrator email (unique).")
    p_create.add_argument("--name", required=True, help="Administrator full name.")
    p_create.add_argument(
        "--role",
        default="REVIEWER",
        choices=ADMIN_ROLES,
        type=str.upper,
        help=f"Role to assign (default: REVIEWER; choices: {', '.join(ADMIN_ROLES)}).",
    )
    p_create.add_argument("--reason", default=None, help="Optional audit log note.")
    _add_password_source_args(p_create)

    # disable
    p_disable = sub.add_parser(
        "disable",
        help="Disable an administrator account and revoke active sessions.",
    )
    p_disable.add_argument("--email", required=True, help="Administrator email.")
    p_disable.add_argument(
        "--reason",
        default="Disabled via manage_admins CLI",
        help="Audit reason for disabling the account.",
    )

    # enable
    p_enable = sub.add_parser("enable", help="Re-enable a disabled administrator account.")
    p_enable.add_argument("--email", required=True, help="Administrator email.")
    p_enable.add_argument(
        "--reason",
        default="Enabled via manage_admins CLI",
        help="Audit reason for enabling the account.",
    )

    # reset-password
    p_reset = sub.add_parser(
        "reset-password",
        help="Reset an administrator's password and revoke active sessions.",
    )
    p_reset.add_argument("--email", required=True, help="Administrator email.")
    p_reset.add_argument(
        "--reason",
        default="Password reset via manage_admins CLI",
        help="Audit reason for the password reset.",
    )
    _add_password_source_args(p_reset)

    # list
    sub.add_parser("list", help="List all administrator accounts.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        verify_db_schema()
    except SchemaVersionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    try:
        if args.command == "create":
            pw = _read_password(args, prompt_label="Password")
            created = create_admin(
                name=args.name,
                email=args.email,
                password=pw,
                role=args.role,
                status="ACTIVE",
                actor_email="cli:manage_admins",
                reason=args.reason,
            )
            print(
                f"Created admin: {created['email']} | name={created['name']} "
                f"| role={created['role']} | status={created['status']} | id={created['id']}"
            )
            return 0

        if args.command == "disable":
            updated = set_admin_status(
                args.email,
                "DISABLED",
                actor_email="cli:manage_admins",
                reason=args.reason,
            )
            print(f"Disabled admin: {updated['email']} (status={updated['status']})")
            return 0

        if args.command == "enable":
            updated = set_admin_status(
                args.email,
                "ACTIVE",
                actor_email="cli:manage_admins",
                reason=args.reason,
            )
            print(f"Enabled admin: {updated['email']} (status={updated['status']})")
            return 0

        if args.command == "reset-password":
            new_pw = _read_password(args, prompt_label="New password")
            updated = reset_admin_password(
                args.email,
                new_pw,
                actor_email="cli:manage_admins",
                reason=args.reason,
                revoke_existing_sessions=True,
            )
            print(f"Password reset complete for admin: {updated['email']} (active sessions revoked)")
            return 0

        if args.command == "list":
            admins = list_admins()
            if not admins:
                print("No administrator accounts found.")
                return 0

            header = f"{'EMAIL':<30} {'NAME':<24} {'ROLE':<16} {'STATUS':<10} {'LAST LOGIN':<17} {'ID'}"
            print(header)
            print("-" * len(header))
            for a in admins:
                print(
                    f"{a['email']:<30} {a['name'][:24]:<24} {a['role']:<16} "
                    f"{a['status']:<10} {_fmt_ts(a.get('last_login_at')):<17} {a['id']}"
                )
            return 0

    except (AdminAuthError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
