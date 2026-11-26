"""Lago sync server: email-code sign-in, and the small part of a Lago Agents that follows you
between computers (Windows, Mac and Linux).

What syncs is text, as records: a key, some JSON and the time it changed. The newest change
of each key wins, and computers ask for everything changed since a cursor. Keys say what a
record is:

    settings:<name>              the app's settings (no project folders: paths differ per computer)
    memory:<file>                Lago's memory (about you, where things stand, days)
    agent:<id>[/<file>]          an agent: its definition and tests
    skill:<name>[/<path>]        a skill: a link to where it came from, or its text files

Conversations, run logs, backups, voice models and secrets never come here.

Space is shared by many people on one fixed-size server, so each account has limits:
SYNC_SPACE (5 MB) in all, RECORD_LIMIT (256 KB) per record, MAX_AGENTS and MAX_SKILLS. Settings
and memory may go CORE_EXTRA past a full account, so they keep syncing when agents and skills
can't. A record that doesn't fit isn't an error: the push answers which records wait and why,
and they stay on the computer until there's room.

Settings, from the environment:
    LAGO_SYNC_DATA            folder for the database (default ./data)
    LAGO_SYNC_HOST/PORT       where to listen (default 127.0.0.1:8011)
    RESEND_API_KEY            key for emailing sign-in codes through Resend
    LAGO_SYNC_MAIL_FROM       sender, e.g. "Lago Agents <signin@example.com>"
    LAGO_SYNC_DEV_CODES       "1" to log codes instead of emailing them (testing only)
    LAGO_SYNC_FREE_QUOTA_MB   space each account gets unless given more (default 5)
    LAGO_SYNC_CORE_EXTRA_MB   how far settings and memory may go past it (default 1)
    LAGO_SYNC_DISK_RESERVE_GB refuse to grow once the disk has less than this free (default 5)
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import urllib.request
from collections import defaultdict, deque
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

log = logging.getLogger("lago_sync")

MB = 1024 * 1024
CODE_LIFETIME = 15 * 60
CODE_ATTEMPTS = 5
WRONG_CODES_PER_DAY = 10  # then the email can't sign in anywhere new until the day is over
CODES_PER_EMAIL_PER_HOUR = 5
CODES_PER_IP_PER_HOUR = 20
PUSHES_PER_ACCOUNT_PER_HOUR = 1200
RECORD_LIMIT = 256 * 1024
MAX_AGENTS = 300
MAX_SKILLS = 200
MAX_DEVICES = 20          # signing in a 21st computer signs out the one unused the longest
PUSH_BATCH = 500
PULL_PAGE = 500
CLOCK_SLACK = 300         # a change dated further ahead than this is dated now, so a wrong clock can't win forever
CORE_KINDS = ("settings", "memory")
LIMITED_KINDS = {"agent": MAX_AGENTS, "skill": MAX_SKILLS}
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
_PART = r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}"  # no leading dot: no "..", no hidden files
_KEY = re.compile(rf"^(settings|memory|agent|skill):({_PART})((?:/{_PART}){{0,8}})$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    created REAL NOT NULL,
    quota_bytes INTEGER      -- NULL: the free amount, LAGO_SYNC_FREE_QUOTA_MB.
);
CREATE TABLE IF NOT EXISTS codes (
    email TEXT PRIMARY KEY,
    code_hash TEXT NOT NULL,
    expires REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS wrong_codes (
    email TEXT PRIMARY KEY,  -- wrong codes typed for it, counted across codes: a new code
    since REAL NOT NULL,     -- doesn't start the count again, and a restart doesn't forgive
    count INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,     -- shown to the account, to sign one computer out
    token_hash TEXT NOT NULL UNIQUE,
    account_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    created REAL NOT NULL,
    last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS records (
    account_id INTEGER NOT NULL,
    key TEXT NOT NULL,
    kind TEXT NOT NULL,      -- settings, memory, agent or skill
    grp TEXT NOT NULL,       -- the agent id or skill name, for counting them
    data TEXT,               -- JSON, or NULL when deleted
    size INTEGER NOT NULL,   -- bytes it takes from the account's space
    updated REAL NOT NULL,   -- when the computer changed it
    device TEXT NOT NULL,    -- breaks ties between changes at the same moment
    seq INTEGER NOT NULL,    -- order the server took it in, for pulling changes
    PRIMARY KEY (account_id, key)
);
CREATE INDEX IF NOT EXISTS records_by_seq ON records (account_id, seq);
CREATE INDEX IF NOT EXISTS records_by_group ON records (account_id, kind, grp);
CREATE INDEX IF NOT EXISTS devices_by_account ON devices (account_id);
CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
"""


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _env_size(name: str, default: str, unit: int) -> int:
    return int(float(os.environ.get(name, default)) * unit)


def free_quota() -> int:
    return _env_size("LAGO_SYNC_FREE_QUOTA_MB", "5", MB)


def core_extra() -> int:
    return _env_size("LAGO_SYNC_CORE_EXTRA_MB", "1", MB)


def disk_reserve() -> int:
    return _env_size("LAGO_SYNC_DISK_RESERVE_GB", "5", 1024 * MB)


def parse_size(text: str) -> int:
    """'500KB', '20MB', '1.5 gb' or a plain number of bytes."""
    match = re.fullmatch(r"\s*([\d.]+)\s*([KMGT]?B?)\s*", text.upper())
    if not match:
        raise ValueError(f"Not a size: {text}")
    unit = {"": 1, "B": 1, "K": 1024, "KB": 1024, "M": MB, "MB": MB, "G": 1024 * MB, "GB": 1024 * MB,
            "T": 1024 ** 4, "TB": 1024 ** 4}[match.group(2)]
    return int(float(match.group(1)) * unit)


def split_key(key: str) -> tuple[str, str] | None:
    """(kind, group) for a valid key, else None."""
    match = _KEY.match(key) if len(key) <= 300 else None
    return (match.group(1), match.group(2)) if match else None


class Database:
    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(folder / "sync.sqlite3", check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)

    @contextmanager
    def transaction(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def next_seq(self, db) -> int:
        db.execute("INSERT INTO counters VALUES ('seq', 1) ON CONFLICT (name) DO UPDATE SET value = value + 1")
        return db.execute("SELECT value FROM counters WHERE name = 'seq'").fetchone()[0]


def locked_out(db, email: str) -> bool:
    """Too many wrong codes for this email in the last day: no sign-ins until it's over."""
    row = db.execute("SELECT since, count FROM wrong_codes WHERE email = ?", (email,)).fetchone()
    return row is not None and row["since"] > time.time() - 86400 and row["count"] >= WRONG_CODES_PER_DAY


def count_wrong_code(db, email: str) -> None:
    now = time.time()
    db.execute("INSERT INTO wrong_codes VALUES (?, ?, 1) ON CONFLICT (email) DO UPDATE SET"
               " count = CASE WHEN since > ? THEN count + 1 ELSE 1 END,"
               " since = CASE WHEN since > ? THEN since ELSE ? END",
               (email, now, now - 86400, now - 86400, now))


LOCKED_OUT = "Too many wrong codes for this email today. Try again tomorrow."


def quota_of(db, account_id: int) -> int:
    row = db.execute("SELECT quota_bytes FROM accounts WHERE id = ?", (account_id,)).fetchone()
    return row["quota_bytes"] if row and row["quota_bytes"] is not None else free_quota()


def used_bytes(db, account_id: int) -> int:
    return db.execute("SELECT COALESCE(SUM(size), 0) FROM records WHERE account_id = ?", (account_id,)).fetchone()[0]


def group_counts(db, account_id: int) -> dict:
    """How many agents and skills the account holds (ones with something not deleted)."""
    counts = {kind: 0 for kind in LIMITED_KINDS}
    for row in db.execute("SELECT kind, COUNT(DISTINCT grp) AS n FROM records WHERE account_id = ?"
                          " AND data IS NOT NULL GROUP BY kind", (account_id,)):
        if row["kind"] in counts:
            counts[row["kind"]] = row["n"]
    return counts


class RateLimiter:
    """At most `limit` events per key in the last hour. Kept in memory: a restart forgives."""

    def __init__(self, limit: int):
        self.limit = limit
        self._events: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.time()
        with self._lock:
            events = self._events[key]
            while events and events[0] < now - 3600:
                events.popleft()
            if len(events) >= self.limit:
                return False
            events.append(now)
            return True


def send_code(email: str, code: str) -> None:
    if os.environ.get("LAGO_SYNC_DEV_CODES") == "1":
        log.warning("Sign-in code for %s: %s", email, code)
        return
    key = os.environ.get("RESEND_API_KEY", "")
    if not key:
        raise HTTPException(503, "This server can't send email yet.")
    body = {
        "from": os.environ.get("LAGO_SYNC_MAIL_FROM", "Lago Agents <onboarding@resend.dev>"),
        "to": [email],
        "subject": f"{code} is your Lago Agents sign-in code",
        "text": (f"Your Lago Agents sign-in code is {code}\n\nType it into Lago Agents to sign in on this "
                 "computer. It works for 15 minutes.\n\nIf you didn't ask for it, you can ignore this email."),
    }
    request = urllib.request.Request(
        "https://api.resend.com/emails", data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "lago-sync"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20):
            pass
    except Exception as exc:
        log.error("Couldn't send a sign-in code: %s", exc)
        raise HTTPException(502, "The sign-in email couldn't be sent. Try again shortly.") from exc


# --- API ---------------------------------------------------------------------------------

class StartBody(BaseModel):
    email: str = Field(max_length=254)


class VerifyBody(BaseModel):
    email: str = Field(max_length=254)
    code: str = Field(max_length=12)
    device: str = Field(default="A computer", max_length=80)


class Record(BaseModel):
    key: str = Field(max_length=300)
    data: Any = None         # any JSON; None (null) is a deletion
    updated: float
    device: str = Field(default="", max_length=64)


class PushBody(BaseModel):
    records: list[Record] = Field(max_length=PUSH_BATCH)


class DeleteBody(BaseModel):
    email: str = Field(max_length=254)


class ForgetBody(BaseModel):
    keys: list[str] = Field(default_factory=list, max_length=5000)
    groups: list[str] = Field(default_factory=list, max_length=500)  # "agent:<id>", "skill:<name>"


def create_app(folder: Path | None = None) -> FastAPI:
    database = Database(Path(folder or os.environ.get("LAGO_SYNC_DATA", "data")))
    per_email, per_ip = RateLimiter(CODES_PER_EMAIL_PER_HOUR), RateLimiter(CODES_PER_IP_PER_HOUR)
    per_account = RateLimiter(PUSHES_PER_ACCOUNT_PER_HOUR)
    app = FastAPI(title="Lago sync", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.database = database

    def client_ip(request: Request) -> str:
        # nginx sets X-Real-IP to the visitor's address, taking it from Cloudflare's header only
        # when the connection really comes from Cloudflare (deploy/nginx-lago-sync.conf).
        return request.headers.get("x-real-ip") or (request.client.host if request.client else "unknown")

    def device(authorization: str = Header(default="")) -> dict:
        """The signed-in computer: {"id", "account_id"}."""
        token = authorization.removeprefix("Bearer ").strip()
        if not token:
            raise HTTPException(401, "Sign in first.")
        with database.transaction() as db:
            row = db.execute("SELECT id, account_id FROM devices WHERE token_hash = ?", (_hash(token),)).fetchone()
            if row is None:
                raise HTTPException(401, "This computer was signed out. Sign in again.")
            db.execute("UPDATE devices SET last_seen = ? WHERE id = ?", (time.time(), row["id"]))
        return dict(row)

    def account(me: dict = Depends(device)) -> int:
        return me["account_id"]

    @app.get("/health")
    def health():
        return {"ok": True, "version": 1}

    @app.get("/")
    def home():
        return {"service": "Lago Agents sync", "about": "https://github.com/gabrielpmares/lago-agents"}

    @app.post("/auth/start")
    def start(body: StartBody, request: Request):
        email = body.email.strip().lower()
        if not _EMAIL.match(email):
            raise HTTPException(400, "That doesn't look like an email address.")
        if not per_ip.allow(client_ip(request)) or not per_email.allow(email):
            raise HTTPException(429, "Too many codes asked for. Wait a while and try again.")
        code = f"{secrets.randbelow(1_000_000):06d}"
        with database.transaction() as db:
            if locked_out(db, email):
                raise HTTPException(429, LOCKED_OUT)
            db.execute("DELETE FROM codes WHERE expires < ?", (time.time(),))
            db.execute("DELETE FROM wrong_codes WHERE since < ?", (time.time() - 86400,))
            db.execute("INSERT OR REPLACE INTO codes VALUES (?, ?, ?, 0)",
                       (email, _hash(f"{email}:{code}"), time.time() + CODE_LIFETIME))
        send_code(email, code)
        return {"sent": True}

    @app.post("/auth/verify")
    def verify(body: VerifyBody):
        email, code = body.email.strip().lower(), "".join(body.code.split())
        with database.transaction() as db:
            if locked_out(db, email):
                raise HTTPException(429, LOCKED_OUT)
            row = db.execute("SELECT * FROM codes WHERE email = ?", (email,)).fetchone()
            if row is None or row["expires"] < time.time() or row["attempts"] >= CODE_ATTEMPTS:
                raise HTTPException(400, "That code has expired. Ask for a new one.")
            right = hmac.compare_digest(row["code_hash"], _hash(f"{email}:{code}"))
            if not right:
                # Counted before refusing: an error inside the transaction would roll it back.
                db.execute("UPDATE codes SET attempts = attempts + 1 WHERE email = ?", (email,))
                count_wrong_code(db, email)
                if locked_out(db, email):
                    db.execute("DELETE FROM codes WHERE email = ?", (email,))
                    right = None  # that was the last guess today
        if right is None:
            raise HTTPException(429, LOCKED_OUT)
        if not right:
            raise HTTPException(400, "That code isn't right. Check the email and try again.")
        with database.transaction() as db:
            if db.execute("DELETE FROM codes WHERE email = ? AND code_hash = ?", (email, row["code_hash"])).rowcount == 0:
                raise HTTPException(400, "That code has expired. Ask for a new one.")
            db.execute("DELETE FROM wrong_codes WHERE email = ?", (email,))
            db.execute("INSERT OR IGNORE INTO accounts (email, created) VALUES (?, ?)", (email, time.time()))
            account_id = db.execute("SELECT id FROM accounts WHERE email = ?", (email,)).fetchone()["id"]
            has_data = db.execute("SELECT 1 FROM records WHERE account_id = ? AND data IS NOT NULL LIMIT 1",
                                  (account_id,)).fetchone() is not None
            stale = db.execute("SELECT id FROM devices WHERE account_id = ? ORDER BY last_seen DESC LIMIT -1 OFFSET ?",
                               (account_id, MAX_DEVICES - 1)).fetchall()
            db.executemany("DELETE FROM devices WHERE id = ?", [(r["id"],) for r in stale])
            token, device_id, now = secrets.token_urlsafe(32), secrets.token_hex(6), time.time()
            db.execute("INSERT INTO devices VALUES (?, ?, ?, ?, ?, ?)",
                       (device_id, _hash(token), account_id, body.device.strip() or "A computer", now, now))
        return {"token": token, "email": email, "device": device_id, "has_data": has_data}

    @app.post("/auth/signout")
    def sign_out(me: dict = Depends(device)):
        with database.transaction() as db:
            db.execute("DELETE FROM devices WHERE id = ?", (me["id"],))
        return {"signed_out": True}

    @app.get("/account")
    def whoami(me: dict = Depends(device)):
        account_id = me["account_id"]
        with database.transaction() as db:
            email = db.execute("SELECT email FROM accounts WHERE id = ?", (account_id,)).fetchone()["email"]
            devices = [{**dict(row), "this": row["id"] == me["id"]} for row in db.execute(
                "SELECT id, name, created, last_seen FROM devices WHERE account_id = ? ORDER BY last_seen DESC",
                (account_id,))]
            return {"email": email, "devices": devices, "used": used_bytes(db, account_id),
                    "quota": quota_of(db, account_id), "counts": group_counts(db, account_id),
                    "limits": {"agent": MAX_AGENTS, "skill": MAX_SKILLS, "record": RECORD_LIMIT}}

    @app.post("/account/devices/{device_id}/signout")
    def sign_out_device(device_id: str, account_id: int = Depends(account)):
        """Sign out another computer (one that was lost, sold or wiped)."""
        with database.transaction() as db:
            gone = db.execute("DELETE FROM devices WHERE id = ? AND account_id = ?", (device_id, account_id)).rowcount
        if not gone:
            raise HTTPException(404, "No such computer on this account.")
        return {"signed_out": True}

    @app.post("/account/delete")
    def delete_account(body: DeleteBody, account_id: int = Depends(account)):
        """Delete the account and everything it holds. The email typed again must match."""
        with database.transaction() as db:
            email = db.execute("SELECT email FROM accounts WHERE id = ?", (account_id,)).fetchone()["email"]
            if body.email.strip().lower() != email:
                raise HTTPException(400, "Type your account's email to confirm.")
            for table, column in (("records", "account_id"), ("devices", "account_id"), ("codes", "email"),
                                  ("accounts", "id")):
                db.execute(f"DELETE FROM {table} WHERE {column} = ?", (email if column == "email" else account_id,))
        log.info("Deleted account %s", account_id)
        return {"deleted": True}

    @app.post("/sync/push")
    def push(body: PushBody, account_id: int = Depends(account)):
        """Take what fits. Each record is accepted, stale (a newer change is already here: pull
        it), or waiting with a reason: too_large, full, too_many_agents, too_many_skills,
        server_full. Waiting records stay on the computer and are sent again later."""
        if not per_account.allow(str(account_id)):
            raise HTTPException(429, "Syncing too often. Wait a while and try again.")
        accepted, stale, waiting, refused = 0, [], [], []
        now = time.time()
        disk_free = shutil.disk_usage(database.folder).free - disk_reserve()
        with database.transaction() as db:
            quota, used, counts = quota_of(db, account_id), used_bytes(db, account_id), group_counts(db, account_id)
            for record in body.records:
                parts = split_key(record.key)
                if parts is None:
                    refused.append(record.key[:80])
                    continue
                kind, group = parts
                data = None if record.data is None else json.dumps(record.data, ensure_ascii=False)
                size = len(record.key.encode()) + (len(data.encode()) if data is not None else 0)
                if data is not None and size > RECORD_LIMIT:
                    waiting.append({"key": record.key, "reason": "too_large"})
                    continue
                updated = min(record.updated, now + CLOCK_SLACK)
                current = db.execute("SELECT size, updated, device FROM records WHERE account_id = ? AND key = ?",
                                     (account_id, record.key)).fetchone()
                if current is not None and (current["updated"], current["device"]) >= (updated, record.device):
                    stale.append(record.key)
                    continue
                growth = size - (current["size"] if current else 0)
                if growth > 0 and data is not None:
                    reason = None
                    limit = LIMITED_KINDS.get(kind)
                    is_new_group = limit is not None and db.execute(
                        "SELECT 1 FROM records WHERE account_id = ? AND kind = ? AND grp = ? AND data IS NOT NULL"
                        " LIMIT 1", (account_id, kind, group)).fetchone() is None
                    if growth > disk_free:
                        reason = "server_full"
                    elif is_new_group and counts[kind] >= limit:
                        reason = f"too_many_{kind}s"
                    elif used + growth > quota + (core_extra() if kind in CORE_KINDS else 0):
                        reason = "full"
                    if reason:
                        waiting.append({"key": record.key, "reason": reason})
                        continue
                    if is_new_group:
                        counts[kind] += 1
                    disk_free -= growth
                db.execute("INSERT OR REPLACE INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (account_id, record.key, kind, group, data, size, updated, record.device,
                            database.next_seq(db)))
                used += growth
                accepted += 1
            counts = group_counts(db, account_id)  # deletions may have emptied an agent or skill
        return {"accepted": accepted, "stale": stale, "waiting": waiting, "refused": refused,
                "used": used, "quota": quota, "counts": counts}

    @app.get("/sync/pull")
    def pull(since: int = 0, account_id: int = Depends(account)):
        with database.transaction() as db:
            rows = db.execute(
                "SELECT key, data, updated, device, seq FROM records WHERE account_id = ? AND seq > ?"
                " ORDER BY seq LIMIT ?", (account_id, since, PULL_PAGE)).fetchall()
        records = [{"key": row["key"], "data": None if row["data"] is None else json.loads(row["data"]),
                    "updated": row["updated"], "device": row["device"]} for row in rows]
        cursor = rows[-1]["seq"] if rows else since
        return {"records": records, "cursor": cursor, "more": len(rows) == PULL_PAGE}

    @app.post("/sync/forget")
    def forget(body: ForgetBody, account_id: int = Depends(account)):
        """Drop records outright, freeing their space: single keys, or whole agents and skills
        ("agent:<id>", "skill:<name>"). Unlike a deletion, other computers aren't told: they
        keep their copy and just stop syncing it."""
        with database.transaction() as db:
            gone = 0
            for key in body.keys:
                gone += db.execute("DELETE FROM records WHERE account_id = ? AND key = ?", (account_id, key)).rowcount
            for name in body.groups:
                parts = split_key(name)
                if parts:
                    gone += db.execute("DELETE FROM records WHERE account_id = ? AND kind = ? AND grp = ?",
                                       (account_id, *parts)).rowcount
            used = used_bytes(db, account_id)
        return {"forgotten": gone, "used": used}

    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_app(), host=os.environ.get("LAGO_SYNC_HOST", "127.0.0.1"),
                port=int(os.environ.get("LAGO_SYNC_PORT", "8011")), proxy_headers=True, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
