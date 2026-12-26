#!/usr/bin/env python
# scripts/manage_educators.py
"""
Educator roster management & LMS SSO simulator CLI (Phase 0.4).

Subcommands:
  add            Add or update a roster educator (new educators start as INVITED)
  import         Import a roster CSV (id,name,email,lms_id,phone,cohort,first_time)
  list           List roster educators
  suspend        Suspend an educator and revoke all of their live sessions
  unsuspend      Restore a suspended educator to ACTIVE
  mint-sso-link  Sign a real HS256 LMS SSO JWT and print a ready-to-open launch URL

Examples:
  python scripts/manage_educators.py add --id EMP-104 --name "Asha Rao" --email asha@oll.co --lms-id 9001
  python scripts/manage_educators.py import roster.csv --dry-run
  python scripts/manage_educators.py suspend --id EMP-104 --reason "Conduct review"
  python scripts/manage_educators.py mint-sso-link --lms-id 9001 --name "Asha Rao" --email asha@oll.co
"""

import argparse
from pathlib import Path
import sys
from urllib.parse import urlencode

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.database import SchemaVersionError, verify_db_schema  # noqa: E402
from services.educator_auth import (  # noqa: E402
    EducatorAuthError,
    build_lms_sso_claims,
    import_educators_from_csv,
    list_educators,
    sign_lms_sso_token,
    suspend_educator,
    unsuspend_educator,
    upsert_educator,
)


def _cmd_add(args) -> int:
    action, ed = upsert_educator(
        args.id,
        args.name,
        email=args.email,
        external_lms_id=args.lms_id,
        phone=args.phone,
        cohort=args.cohort,
        first_time_educator=True if args.first_time else None,
    )
    print(f"{action.upper()}: {ed['id']} | {ed['name']} | status={ed['status']}"
          f" | email={ed['email'] or '-'} | lms_id={ed['external_lms_id'] or '-'}"
          f" | cohort={ed['cohort_name'] or '-'}")
    return 0


def _cmd_import(args) -> int:
    summary = import_educators_from_csv(args.csv_path, dry_run=args.dry_run)
    prefix = "DRY RUN (no changes saved): " if args.dry_run else ""
    print(
        f"{prefix}created={summary['created']} updated={summary['updated']} "
        f"skipped={summary['skipped']} errors={summary['errors']}"
    )
    for detail in summary["error_details"]:
        print(f"  ERROR {detail}")
    return 1 if summary["errors"] else 0


def _cmd_list(_args) -> int:
    rows = list_educators()
    if not rows:
        print("No educators on the roster.")
        return 0
    print(f"{'ID':<24} {'STATUS':<10} {'LMS ID':<16} {'EMAIL':<30} {'COHORT':<16} NAME")
    for ed in rows:
        print(
            f"{ed['id']:<24} {ed['status']:<10} {(ed['external_lms_id'] or '-'):<16} "
            f"{(ed['email'] or '-'):<30} {(ed['cohort_name'] or '-'):<16} {ed['name']}"
        )
    print(f"\n{len(rows)} educator(s).")
    return 0


def _cmd_suspend(args) -> int:
    ed = suspend_educator(args.id, args.reason)
    print(f"SUSPENDED: {ed['id']} (revoked {ed['revoked_sessions']} live session(s)). Reason: {ed['suspension_reason']}")
    return 0


def _cmd_unsuspend(args) -> int:
    ed = unsuspend_educator(args.id)
    print(f"UNSUSPENDED: {ed['id']} -> status={ed['status']}")
    return 0


def _cmd_mint(args) -> int:
    claims = build_lms_sso_claims(
        sub=args.lms_id,
        name=args.name,
        email=args.email,
        educator_id=args.educator_id,
        ttl_seconds=args.ttl,
    )
    token = sign_lms_sso_token(claims, secret=args.secret)
    url = f"{args.base_url.rstrip('/')}/?{urlencode({'sso_token': token})}"
    print(url)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OLL educator roster & LMS SSO simulator CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_add = sub.add_parser("add", help="Add or update a roster educator")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--name", required=True)
    p_add.add_argument("--email")
    p_add.add_argument("--lms-id", dest="lms_id")
    p_add.add_argument("--phone")
    p_add.add_argument("--cohort")
    p_add.add_argument("--first-time", dest="first_time", action="store_true")
    p_add.set_defaults(func=_cmd_add, needs_db=True)

    p_imp = sub.add_parser("import", help="Import a roster CSV")
    p_imp.add_argument("csv_path")
    p_imp.add_argument("--dry-run", dest="dry_run", action="store_true")
    p_imp.set_defaults(func=_cmd_import, needs_db=True)

    p_list = sub.add_parser("list", help="List roster educators")
    p_list.set_defaults(func=_cmd_list, needs_db=True)

    p_sus = sub.add_parser("suspend", help="Suspend an educator and revoke live sessions")
    p_sus.add_argument("--id", required=True)
    p_sus.add_argument("--reason", required=True)
    p_sus.set_defaults(func=_cmd_suspend, needs_db=True)

    p_uns = sub.add_parser("unsuspend", help="Restore a suspended educator")
    p_uns.add_argument("--id", required=True)
    p_uns.set_defaults(func=_cmd_unsuspend, needs_db=True)

    p_mint = sub.add_parser("mint-sso-link", help="Mint a signed LMS SSO launch URL")
    p_mint.add_argument("--lms-id", dest="lms_id", required=True)
    p_mint.add_argument("--name", required=True)
    p_mint.add_argument("--email")
    p_mint.add_argument("--educator-id", dest="educator_id")
    p_mint.add_argument("--ttl", type=int, default=300)
    p_mint.add_argument("--base-url", dest="base_url", default="http://localhost:8501")
    p_mint.add_argument("--secret", help="Override LMS_SSO_SECRET (local testing only)")
    p_mint.set_defaults(func=_cmd_mint, needs_db=False)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.needs_db:
            verify_db_schema()
        return args.func(args)
    except SchemaVersionError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except (EducatorAuthError, ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
