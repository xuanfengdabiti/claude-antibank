from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

from server.license_core import DEFAULT_FEATURES, generate_keypair, init_db, issue_license, open_db


def main() -> int:
    parser = argparse.ArgumentParser(prog="claude-env-license-admin")
    sub = parser.add_subparsers(dest="command", required=True)
    base = Path(__file__).resolve().parent.parent / "server_data"

    init = sub.add_parser("init")
    init.add_argument("--data-dir", type=Path, default=base)

    issue = sub.add_parser("issue")
    issue.add_argument("--db", type=Path, default=base / "licenses.db")
    issue.add_argument("--customer", required=True)
    issue.add_argument("--days", type=int, default=365)
    issue.add_argument("--max-devices", type=int, default=1)
    issue.add_argument("--features", nargs="*", default=DEFAULT_FEATURES)

    revoke = sub.add_parser("revoke")
    revoke.add_argument("--db", type=Path, default=base / "licenses.db")
    revoke.add_argument("--license-id", required=True)

    listing = sub.add_parser("list")
    listing.add_argument("--db", type=Path, default=base / "licenses.db")
    args = parser.parse_args()

    if args.command == "init":
        args.data_dir.mkdir(parents=True, exist_ok=True)
        init_db(args.data_dir / "licenses.db")
        generate_keypair(args.data_dir / "license_private_key.pem", args.data_dir / "license_public_key.pem")
        print(json.dumps({"ok": True, "dataDir": str(args.data_dir), "publicKey": str(args.data_dir / "license_public_key.pem")}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "issue":
        if args.days <= 0 or args.max_devices <= 0:
            parser.error("days 和 max-devices 必须大于 0。")
        print(json.dumps(issue_license(args.db, args.customer, args.days, args.max_devices, args.features), ensure_ascii=False, indent=2))
        return 0
    if args.command == "revoke":
        with open_db(args.db) as db:
            cursor = db.execute("UPDATE licenses SET revoked=1 WHERE id=?", (args.license_id,))
            revoked = cursor.rowcount == 1
        print(json.dumps({"ok": revoked, "licenseId": args.license_id, "revoked": True}, indent=2))
        return 0 if revoked else 1
    if args.command == "list":
        with open_db(args.db, sqlite3.Row) as db:
            rows = db.execute("SELECT id,customer_id,max_devices,features,expires_at,revoked,created_at FROM licenses ORDER BY created_at DESC").fetchall()
            devices = db.execute("SELECT license_id,COUNT(*) AS count FROM devices GROUP BY license_id").fetchall()
        counts = {row["license_id"]: row["count"] for row in devices}
        output = []
        for row in rows:
            item = dict(row)
            item["features"] = json.loads(item["features"])
            item["deviceCount"] = counts.get(item["id"], 0)
            output.append(item)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
