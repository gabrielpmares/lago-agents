"""The Lago account: sign in with an emailed code, and the same Lago on every computer.

Signed in, this computer and the sync server (sync-server/, at SERVER) trade records: a key,
some JSON and when it changed. The newest change of each key wins. What becomes a record:

    settings:<name>         config.json's shared settings (SETTINGS_KEYS); teams and agents
                            without their project folders (LOCAL_FIELDS), which differ per computer
    memory:<path>           Lago's memory: about-you.md, threads.md, sessions.md, days/<date>.md
    agent:<id>/agent.md     a swarm agent (catalog/agents/<id>.md), with agent:<id>/tests.json
    agent:<name>/claude.md  a Claude Code agent definition (claude-agents/<name>.md)
    skill:<name>            a skill installed from git: its link (.source.json); each computer
                            installs it from there, at the same commit
    skill:<name>/<path>     a skill of your own: its text files (pictures and big files stay put)

Conversations, run logs, backups, voice models, the Claude accounts and secrets never leave
the computer. The sign-in token is kept in the keyring (vault.py's backend).

A sync pulls what changed elsewhere, then pushes what changed here. A local change newer than
the incoming one is kept and pushed instead. Append-only files (sessions.md and the days) are
merged line by line, so two computers writing the same day keep both. The server may make a
record wait (a full account, too many agents or skills): it stays here and goes later.

state (STATE_FILE): email, device id, cursor, the hash of each record as last synced, which
kinds sync, what waits and why, and the last result.
"""

import hashlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import config_store
import filelock

log = logging.getLogger("lago.account_sync")

SERVER = (os.environ.get("LAGO_SYNC_URL") or "https://lago.satspipe.com").rstrip("/")
STATE_FILE = config_store.STATE_DIR / "account-sync.json"
LOCK_PATH = config_store.STATE_DIR / "account-sync.lock"
TOKEN_NAME = TOKEN_SLOT = "lago-account"
SYNC_SECONDS = 300            # how often it syncs while signed in
ACCOUNT_FRESH = 60            # how long the computers list and space are kept before asking again
SKILL_RETRY_SECONDS = 6 * 3600  # a skill that wouldn't install is tried again after this
RECORD_LIMIT = 256 * 1024     # the server's; bigger files aren't sent
PUSH_BATCH = 500
KINDS = ("settings", "memory", "agent", "skill")
KIND_LABELS = {"settings": "Settings", "memory": "Lago's memory", "agent": "Agents", "skill": "Skills"}
SETTINGS_KEYS = ("user_name", "defaults", "swarm", "orchestrator", "voice", "calls", "appearance",
                 "features", "characters", "teams", "agents")
LOCAL_FIELDS = ("cwd",)       # per computer: kept out of teams and agents
MEMORY_FILES = ("about-you.md", "threads.md", "sessions.md")
APPEND_ONLY = re.compile(r"^memory:(sessions\.md|days/[^/]+\.md)$")
_PART = r"[A-Za-z0-9_-][A-Za-z0-9._-]{0,99}"
_KEY = re.compile(rf"^(settings|memory|agent|skill):({_PART})((?:/{_PART}){{0,8}})$")
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")

_run_lock = threading.Lock()
_account_cache = {"at": 0, "data": None}


class SyncError(Exception):
    pass


# ---------------------------------------------------------------- where things are

def _memory_dir():
    return config_store.ORCHESTRATOR_DIR / "memory"


def _catalog_dir():
    return config_store.DATA_DIR / "catalog"


def _claude_agents_dir():
    return config_store.DATA_DIR / "claude-agents"


def _skills_dir():
    return config_store.DATA_DIR / "claude-skills"


def _link_dir(kind):
    return Path.home() / ".claude" / ("agents" if kind == "agent" else "skills")


# ---------------------------------------------------------------- state and token

def _state():
    try:
        state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    state.setdefault("known", {})
    state.setdefault("cursor", 0)
    state.setdefault("kinds", {kind: True for kind in KINDS})
    state.setdefault("waiting", [])
    state.setdefault("problems", {})
    return state


def _save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
    os.replace(tmp, STATE_FILE)


def _token():
    try:
        import vault
        return vault.backend().lookup(TOKEN_NAME, TOKEN_SLOT) or None
    except Exception:
        return None


def _store_token(token):
    import vault
    vault.backend().store(TOKEN_NAME, TOKEN_SLOT, token)


def _clear_token():
    try:
        import vault
        vault.backend().clear(TOKEN_NAME, TOKEN_SLOT)
    except Exception:
        pass  # nothing kept, or the keyring is unavailable


def device_name():
    system = {"Darwin": "Mac", "Windows": "Windows", "Linux": "Linux"}.get(platform.system(), platform.system())
    try:
        import desktop
        if desktop.IS_WSL:
            system = "Windows"
    except Exception:
        pass
    return f"{platform.node() or 'A computer'} ({system})"[:80]


# ---------------------------------------------------------------- the server

def _call(method, path, body=None, token=None, timeout=30):
    request = urllib.request.Request(
        SERVER + path, method=method, data=None if body is None else json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": "lago-agents",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        try:
            detail = json.loads(error.read()).get("detail")
        except Exception:
            detail = None
        if error.code == 401 and token:
            _signed_out_elsewhere()
        raise SyncError(detail if isinstance(detail, str) else f"The sync server answered {error.code}.") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise SyncError("Can't reach the sync server. Check the internet connection.") from error


def _signed_out_elsewhere():
    """Our token was refused: another computer signed this one out, or the account went."""
    _clear_token()
    state = _state()
    for field in ("email", "device"):
        state.pop(field, None)
    state["last_error"] = "This computer was signed out. Sign in again to keep syncing."
    _save_state(state)


# ---------------------------------------------------------------- signing in and out

def start(email):
    email = (email or "").strip().lower()
    if not _EMAIL.match(email):
        raise SyncError("That doesn't look like an email address.")
    _call("POST", "/auth/start", {"email": email})
    return {"sent": True, "email": email}


def verify(email, code):
    answer = _call("POST", "/auth/verify", {"email": (email or "").strip().lower(),
                                            "code": "".join((code or "").split()), "device": device_name()})
    _store_token(answer["token"])
    state = _state()
    if state.get("email") != answer["email"]:  # another account than last time: start afresh
        state.update(known={}, cursor=0, waiting=[], problems={})
    state.update(email=answer["email"], device=answer["device"], server=SERVER, last_error=None, last_sync=None)
    _save_state(state)
    _account_cache["at"] = 0
    return {"email": answer["email"], "has_data": answer.get("has_data", False)}


def sign_out():
    token = _token()
    if token:
        try:
            _call("POST", "/auth/signout", token=token, timeout=10)
        except SyncError:
            pass  # offline: the token is forgotten here either way
    _clear_token()
    state = _state()
    for field in ("email", "device", "last_error", "last_sync"):
        state.pop(field, None)
    _save_state(state)
    _account_cache["at"] = 0


def sign_out_device(device_id):
    _call("POST", f"/account/devices/{device_id}/signout", token=_need_token())
    _account_cache["at"] = 0


def delete_account(email):
    _call("POST", "/account/delete", {"email": email}, token=_need_token())
    _clear_token()
    STATE_FILE.unlink(missing_ok=True)
    _account_cache["at"] = 0


def set_kinds(kinds):
    """Which kinds sync. One switched on starts again from the beginning, to catch up."""
    state = _state()
    turned_on = [k for k in KINDS if kinds.get(k) and not state["kinds"].get(k)]
    state["kinds"] = {k: bool(kinds.get(k, state["kinds"].get(k, True))) for k in KINDS}
    if turned_on:
        state["cursor"] = 0
    _save_state(state)


def _need_token():
    token = _token()
    if not token:
        raise SyncError("Sign in first.")
    return token


def status(refresh=False):
    """For the Lago Account page: who's signed in, the computers, space, and the last sync."""
    state = _state()
    signed_in = bool(state.get("email") and _token())
    out = {"signed_in": signed_in, "email": state.get("email"), "server": SERVER, "device": device_name(),
           "kinds": state["kinds"], "kind_labels": KIND_LABELS, "last_sync": state.get("last_sync"),
           "last_error": state.get("last_error"), "waiting": state["waiting"][:50],
           "waiting_count": len(state["waiting"]), "problems": [
               {"key": k, **v} for k, v in sorted(state["problems"].items())][:20],
           "syncing": _run_lock.locked(), "account": None}
    if signed_in:
        now = time.time()
        if refresh or now - _account_cache["at"] > ACCOUNT_FRESH:
            try:
                _account_cache.update(at=now, data=_call("GET", "/account", token=_token(), timeout=15))
            except SyncError as error:
                out["account_error"] = str(error)
                if not _token():  # we were signed out meanwhile
                    return status()
        account = _account_cache["data"]
        if account:
            account = {**account, "devices": [{**d, "this": d["id"] == state.get("device")} for d in account["devices"]]}
        out["account"] = account
    return out


# ---------------------------------------------------------------- what's here

def _digest(data):
    return None if data is None else hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _text(path):
    """A file's text, if it's a text file small enough to sync."""
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > RECORD_LIMIT - 1024:
            return None
        raw = path.read_bytes()
        if b"\0" in raw:
            return None
        return raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _valid(key):
    return len(key) <= 300 and _KEY.match(key) is not None


def _shared_settings(config):
    out = {}
    for name in SETTINGS_KEYS:
        if name not in config:
            continue
        value = json.loads(json.dumps(config[name]))
        if name in ("teams", "agents") and isinstance(value, dict):
            for entry in value.values():
                if isinstance(entry, dict):
                    for field in LOCAL_FIELDS:
                        entry.pop(field, None)
        out[name] = value
    return out


def scan(kinds=KINDS):
    """{key: (data, changed_at)} for everything here that syncs."""
    found = {}
    if "settings" in kinds:
        config = config_store.without_swarm(config_store.load())
        changed = _mtime(config_store.CONFIG_PATH)
        for name, value in _shared_settings(config).items():
            found[f"settings:{name}"] = (value, changed)
    if "memory" in kinds:
        folder = _memory_dir()
        paths = [folder / name for name in MEMORY_FILES] + sorted((folder / "days").glob("*.md"))
        for path in paths:
            text = _text(path)
            key = "memory:" + path.relative_to(folder).as_posix()
            if text is not None and _valid(key):
                found[key] = (text, _mtime(path))
    if "agent" in kinds:
        for folder, suffix, name in ((_catalog_dir() / "agents", ".md", "agent.md"),
                                     (_catalog_dir() / "tests", ".json", "tests.json"),
                                     (_claude_agents_dir(), ".md", "claude.md")):
            for path in sorted(folder.glob(f"*{suffix}")) if folder.is_dir() else ():
                key = f"agent:{path.stem}/{name}"
                text = _text(path)
                if text is not None and _valid(key):
                    found[key] = (text, _mtime(path))
    if "skill" in kinds and _skills_dir().is_dir():
        for skill in sorted(_skills_dir().iterdir()):
            if not skill.is_dir() or skill.is_symlink() or not _valid(f"skill:{skill.name}"):
                continue
            source = skill / ".source.json"
            if source.is_file():
                try:
                    link = json.loads(source.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    link = None
                if isinstance(link, dict) and str(link.get("repo", "")).startswith("https://"):
                    found[f"skill:{skill.name}"] = ({"source": {k: link.get(k, "") for k in ("repo", "commit", "path")}},
                                                     _mtime(source))
                    continue
            for path in sorted(skill.rglob("*")):
                relative = path.relative_to(skill).as_posix()
                key = f"skill:{skill.name}/{relative}"
                if not path.is_file() or not _valid(key):
                    continue  # folders, hidden files, odd names
                text = _text(path)
                if text is not None:
                    found[key] = (text, _mtime(path))
    return found


# ---------------------------------------------------------------- applying what came in

def _path_of(key):
    """The local file a file record lands in, or None for settings and skill links."""
    kind, rest = key.split(":", 1)
    parts = rest.split("/")
    if kind == "memory":
        return _memory_dir().joinpath(*parts)
    if kind == "agent" and len(parts) == 2:
        folder, suffix = {"agent.md": (_catalog_dir() / "agents", ".md"), "tests.json": (_catalog_dir() / "tests", ".json"),
                          "claude.md": (_claude_agents_dir(), ".md")}.get(parts[1], (None, None))
        return folder / f"{parts[0]}{suffix}" if folder else None
    if kind == "skill" and len(parts) > 1:
        return _skills_dir().joinpath(*parts)
    return None


def _inside(path, root):
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".sync")
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as file:
        file.write(text)
    os.replace(tmp, path)


def _link_in(kind, name, target):
    """Claude Code finds agents and skills in ~/.claude, linked there as install.sh does."""
    import desktop
    link = _link_dir(kind) / name
    if link.exists() or link.is_symlink():
        return
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        desktop.link(link, target)
    except OSError as error:
        log.warning("couldn't link %s into %s: %s", name, link.parent, error)


def _apply_file(key, data):
    path = _path_of(key)
    if path is None:
        return
    root = config_store.DATA_DIR if not key.startswith("memory:") else _memory_dir()
    if not _inside(path, root):
        raise SyncError(f"{key} would land outside its folder")
    kind = key.split(":", 1)[0]
    if data is None:
        path.unlink(missing_ok=True)
        if kind == "skill":
            skill = _skills_dir() / key.split(":", 1)[1].split("/")[0]
            if skill.is_dir() and not any(p.is_file() for p in skill.rglob("*")):
                shutil.rmtree(skill, ignore_errors=True)
                _unlink(_link_dir("skill") / skill.name)
        return
    if not isinstance(data, str):
        raise SyncError(f"{key} isn't text")
    if kind == "memory":
        lock_path = _memory_dir() / ".lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "w") as lock:
            filelock.lock(lock)  # memory.py writes under the same lock
            _write(path, data)
    else:
        _write(path, data)
    if key.endswith("/claude.md"):
        _link_in("agent", path.name, path)
    elif kind == "skill":
        _link_in("skill", path.relative_to(_skills_dir()).parts[0], _skills_dir() / path.relative_to(_skills_dir()).parts[0])


def _unlink(link):
    try:
        if link.is_symlink() or link.is_file():
            link.unlink()
        elif link.is_dir():  # a junction on Windows
            os.rmdir(link)
    except OSError:
        pass


def _apply_settings(changes):
    """Settings that came in, in one save. Teams and agents keep this computer's folders."""
    config = config_store.without_swarm(config_store.load())
    for name, value in changes.items():
        if value is None:
            config.pop(name, None)
            continue
        if name in ("teams", "agents") and isinstance(value, dict):
            mine = config.get(name) or {}
            value = json.loads(json.dumps(value))
            for entry_id, entry in value.items():
                if isinstance(entry, dict) and isinstance(mine.get(entry_id), dict):
                    for field in LOCAL_FIELDS:
                        if field in mine[entry_id]:
                            entry[field] = mine[entry_id][field]
        config[name] = value
    config_store.save(config, source="Lago account sync")


def _install_skill(name, link):
    """Install a skill from its link, at the same commit as on the other computer."""
    import skill_sources
    source = (link or {}).get("source") or {}
    repo, commit, sub = source.get("repo", ""), source.get("commit", ""), source.get("path", "")
    if not (repo.startswith("https://") and skill_sources.URL.match(repo) and re.fullmatch(r"[0-9a-f]{7,40}", commit)):
        raise SyncError("its link isn't an https repository at a commit")
    if sub and (sub.startswith("/") or ".." in sub.split("/")):
        raise SyncError("its path in the repository isn't safe")
    target = _skills_dir() / name
    if target.exists():
        try:
            if json.loads((target / ".source.json").read_text()).get("commit") == commit:
                return  # already here at that commit
        except (OSError, ValueError):
            raise SyncError(f"there's already a skill called {name} of your own here")
        shutil.rmtree(target)  # another commit of it: replaced by this one
        _unlink(_link_dir("skill") / name)
    git = shutil.which("git")
    if not git:
        raise SyncError("git isn't installed")
    extra = {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}
    with tempfile.TemporaryDirectory(prefix="lago-skill-") as folder:
        for args in (["init", "-q"], ["fetch", "-q", "--depth", "1", repo, commit], ["checkout", "-q", "FETCH_HEAD"]):
            proc = subprocess.run([git, *args], cwd=folder, capture_output=True, text=True, timeout=180,
                                  env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, **extra)
            if proc.returncode:
                raise SyncError(f"git {args[0]} failed: {(proc.stderr or proc.stdout).strip()[:200]}")
        installed = skill_sources.install_from(Path(folder) / sub if sub else Path(folder), repo, commit, sub)
    if installed != name:
        shutil.rmtree(_skills_dir() / installed, ignore_errors=True)
        _unlink(_link_dir("skill") / installed)
        raise SyncError(f"the repository's skill is called {installed}, not {name}")


def _merge_lines(mine, theirs):
    """Both computers' lines, ours first, theirs that we lack after (sessions.md, days)."""
    have = set(mine.splitlines())
    extra = [line for line in theirs.splitlines() if line not in have]
    if not extra:
        return mine
    return mine.rstrip("\n") + "\n" + "\n".join(extra) + "\n"


# ---------------------------------------------------------------- syncing

def sync_if_due():
    state = _state()
    if not state.get("email") or not _token():
        return None
    if time.time() - (state.get("last_sync") or 0) < SYNC_SECONDS:
        return None
    return sync()


def sync():
    """Pull, then push. Returns the page's status. One sync at a time, across processes too."""
    if not _run_lock.acquire(blocking=False):
        return status()
    try:
        LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOCK_PATH, "w") as handle:
            try:
                filelock.lock(handle, wait=False)
            except BlockingIOError:
                return status()  # the app and the scheduler service both try: one is enough
            _sync_locked()
    finally:
        _run_lock.release()
    return status()


def _sync_locked():
    token = _need_token()
    state = _state()
    kinds = [k for k in KINDS if state["kinds"].get(k)]
    known = state["known"]
    try:
        local = scan(kinds)
        settings_in = {}
        retry_at = time.time() - SKILL_RETRY_SECONDS
        # 1. Pull what changed elsewhere.
        while True:
            page = _call("GET", f"/sync/pull?since={int(state['cursor'])}", token=token)
            for record in page["records"]:
                key, data = record["key"], record["data"]
                kind = key.split(":", 1)[0]
                if kind not in kinds or not _valid(key):
                    continue
                theirs = _digest(data)
                mine = _digest(local[key][0]) if key in local else None
                if mine == theirs:
                    known[key] = theirs
                    continue
                # Changed here since the last sync. A record this computer never synced isn't:
                # on a first sign-in the account's copy wins (a fresh computer's defaults are new
                # but aren't what you want), and append-only files are merged.
                changed_here = key in known and mine != known[key]
                if changed_here and key in local and local[key][1] > record["updated"]:
                    if APPEND_ONLY.match(key) and isinstance(data, str):
                        merged = _merge_lines(local[key][0], data)
                        _apply_file(key, merged)
                        local[key] = (merged, time.time())
                    continue  # ours is newer: it goes up below
                if changed_here and key not in local and known.get(key):
                    continue  # deleted here since: the deletion goes up below
                if APPEND_ONLY.match(key) and isinstance(data, str) and key in local:
                    data = _merge_lines(local[key][0], data)
                if kind == "settings":
                    settings_in[key.split(":", 1)[1]] = data
                    known[key] = theirs
                    if data is None:
                        local.pop(key, None)
                    else:
                        local[key] = (data, time.time())
                    continue
                if kind == "skill" and "/" not in key:
                    name = key.split(":", 1)[1]
                    try:
                        if data is None:
                            shutil.rmtree(_skills_dir() / name, ignore_errors=True)
                            _unlink(_link_dir("skill") / name)
                        elif state["problems"].get(key, {}).get("at", 0) > retry_at:
                            continue  # failed lately: tried again later
                        else:
                            _install_skill(name, data)
                        state["problems"].pop(key, None)
                    except Exception as error:
                        state["problems"][key] = {"error": str(error)[:300], "at": time.time()}
                        log.warning("couldn't install the skill %s: %s", name, error)
                        continue
                else:
                    _apply_file(key, data)
                known[key] = theirs  # a merged file differs from it, so it goes up below
                if data is None:
                    local.pop(key, None)
                else:
                    local[key] = (data, time.time())
            state["cursor"] = page["cursor"]
            if not page.get("more"):
                break
        if settings_in:
            _apply_settings(settings_in)
            local.update(scan(["settings"]))
        # 2. Push what changed here.
        changes = []
        for key, (data, changed) in local.items():
            if _digest(data) != known.get(key):
                changes.append({"key": key, "data": data, "updated": changed, "device": state.get("device", "")})
        for key, digest in list(known.items()):
            if digest is not None and key not in local and key.split(":", 1)[0] in kinds:
                changes.append({"key": key, "data": None, "updated": time.time(), "device": state.get("device", "")})
        waiting, usage = [], None
        for at in range(0, len(changes), PUSH_BATCH):
            batch = changes[at:at + PUSH_BATCH]
            answer = _call("POST", "/sync/push", {"records": batch}, token=token, timeout=60)
            held = {w["key"] for w in answer["waiting"]} | set(answer["refused"]) | set(answer["stale"])
            for record in batch:
                if record["key"] not in held:
                    known[record["key"]] = _digest(record["data"])
            waiting += answer["waiting"] + [{"key": k, "reason": "refused"} for k in answer["refused"]]
            usage = {k: answer[k] for k in ("used", "quota", "counts")}
        for key in [k for k, v in known.items() if v is None]:
            del known[key]
        state.update(waiting=waiting, last_sync=time.time(), last_error=None)
        if usage and _account_cache["data"]:
            _account_cache["data"].update(usage)
    except SyncError as error:
        state["last_error"] = str(error)
        raise
    finally:
        current = _state()
        if current.get("email"):  # not signed out meanwhile
            state["kinds"] = current["kinds"]  # switches changed during the sync win
            _save_state(state)
