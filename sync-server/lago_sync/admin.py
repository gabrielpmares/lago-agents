"""Look after accounts from the server's shell.

    python -m lago_sync.admin usage              every account, biggest first
    python -m lago_sync.admin usage EMAIL        one account
    python -m lago_sync.admin quota EMAIL 20MB   give an account more space
    python -m lago_sync.admin quota EMAIL free   back to the free amount
    python -m lago_sync.admin capacity           disk space, and how much is promised

It reads LAGO_SYNC_DATA like the server. On the VPS, from /opt/lago-sync:
    sudo -u lagosync LAGO_SYNC_DATA=/var/lib/lago-sync .venv/bin/python -m lago_sync.admin usage
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .app import Database, disk_reserve, free_quota, group_counts, parse_size, quota_of, used_bytes


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _accounts(database: Database, email: str | None):
    with database.transaction() as db:
        query = "SELECT id, email FROM accounts" + (" WHERE email = ?" if email else "")
        rows = db.execute(query, (email.lower(),) if email else ()).fetchall()
        return [{"email": r["email"], "quota": quota_of(db, r["id"]), "used": used_bytes(db, r["id"]),
                 "devices": db.execute("SELECT COUNT(*) FROM devices WHERE account_id = ?", (r["id"],)).fetchone()[0],
                 **group_counts(db, r["id"])} for r in rows]


def main(argv: list[str]) -> int:
    database = Database(Path(os.environ.get("LAGO_SYNC_DATA", "data")))
    command = argv[0] if argv else "usage"
    if command == "usage":
        accounts = sorted(_accounts(database, argv[1] if len(argv) > 1 else None), key=lambda a: -a["used"])
        if not accounts:
            print("No accounts.")
        for a in accounts:
            print(f"{a['email']:40} {_size(a['used']):>9} of {_size(a['quota']):>9}  "
                  f"{a['agent']:3} agents {a['skill']:3} skills {a['devices']:2} computers")
        return 0
    if command == "quota" and len(argv) == 3:
        quota = None if argv[2].lower() == "free" else parse_size(argv[2])
        with database.transaction() as db:
            changed = db.execute("UPDATE accounts SET quota_bytes = ? WHERE email = ?",
                                 (quota, argv[1].lower())).rowcount
        if not changed:
            print(f"No account {argv[1]}.")
            return 1
        print(f"{argv[1]}: {_size(quota) if quota else 'the free amount (' + _size(free_quota()) + ')'}")
        return 0
    if command == "capacity":
        accounts = _accounts(database, None)
        disk = shutil.disk_usage(database.folder)
        print(f"Disk: {_size(disk.free)} free of {_size(disk.total)} (keeping {_size(disk_reserve())} spare)")
        print(f"Accounts: {len(accounts)}, using {_size(sum(a['used'] for a in accounts))},"
              f" promised {_size(sum(a['quota'] for a in accounts))}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
