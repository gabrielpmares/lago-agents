# Lago sync server

Signing in with a **Lago account** keeps the same Lago on every computer: Windows, Mac and
Linux. This server holds the part that follows you between them.

- **Sign-in** is by email. The app asks for a 6-digit code, the server emails it through
  [Resend](https://resend.com), and the code is swapped for a token that stays on that
  computer. Codes last 15 minutes and allow 5 tries. You can ask for 5 an hour per email
  and 20 an hour per address. After 10 wrong codes in a day the email can't sign in on a
  new computer until the day is over (computers already signed in carry on), so a code
  can't be guessed. Only Cloudflare can reach the server, so the address isn't made up. An account can have up to 20 computers, and any of them can
  sign out another (a lost laptop).
- **What syncs** is text, as records: a key, JSON and when it changed. The newest change of
  each record wins.

  | Key | What |
  |---|---|
  | `settings:<name>` | the app's settings, except project folders (paths differ per computer) |
  | `memory:<file>` | Lago's memory: about you, where things stand, days |
  | `agent:<id>[/<file>]` | an agent's definition and tests |
  | `skill:<name>[/<path>]` | a skill: a link to where it came from (GitHub), or its text files |

  Conversations, run logs, backups, voice models and **secrets never come here**: each
  computer asks for its own keys.

## Space

Many people share one fixed-size server, so each account has limits:

- **5 MB** in all (`LAGO_SYNC_FREE_QUOTA_MB`). That's 25 GB spare on the VPS ÷ 5,000
  accounts, the same as Spine. A heavy real setup (60 agents, 112 skills as text, Lago's
  memory and settings) takes 1.4 MB.
- **256 KB** per record, so pictures and big files never come up. Skills installed from
  GitHub sync as a link, and each computer downloads them itself.
- **300 agents** and **200 skills**.
- When an account is full, **settings and memory keep syncing** (they may go 1 MB past,
  `LAGO_SYNC_CORE_EXTRA_MB`). New agents and skills wait on the computer that has them.
  A push answers each record as accepted, stale (pull the newer one) or waiting with a
  reason (`too_large`, `full`, `too_many_agents`, `too_many_skills`, `server_full`).
- To make room, the app asks the server to forget an agent or skill (`POST /sync/forget`).
  Every computer keeps it; it just stops syncing.
- Whatever the quotas, nothing grows once the disk has less than 5 GB free
  (`LAGO_SYNC_DISK_RESERVE_GB`), so the other services on the box never run out.

## API

| | |
|---|---|
| `POST /auth/start {email}` | email a code |
| `POST /auth/verify {email, code, device}` | → `{token, device, has_data}` |
| `POST /auth/signout` | sign this computer out |
| `GET /account` | email, computers, space used, counts and limits |
| `POST /account/devices/{id}/signout` | sign out another computer |
| `POST /account/delete {email}` | delete the account and everything in it |
| `POST /sync/push {records: [{key, data, updated, device}]}` | up to 500 at a time; `data: null` deletes |
| `GET /sync/pull?since=<cursor>` | changes since the cursor, 500 at a time |
| `POST /sync/forget {keys, groups}` | drop records to free space, without deleting elsewhere |

Everything except `/auth/start`, `/auth/verify` and `/health` takes `Authorization: Bearer <token>`.

## Run it

```bash
pip install -r requirements.txt
LAGO_SYNC_DEV_CODES=1 LAGO_SYNC_DATA=./data python -m lago_sync.app   # codes go to the log
python -m unittest discover -s tests                                  # needs httpx too
```

## Deploy

It runs beside Spine on the satspipe-api VPS, as its own service and user, on
127.0.0.1:8011 behind nginx and Cloudflare at `lago.satspipe.com`:

```bash
rsync -a --delete sync-server/ satspipe-api:/root/lago-sync-src/
ssh satspipe-api 'bash /root/lago-sync-src/deploy/install.sh'
```

The first install writes `/etc/lago-sync.env` (root only): set `LAGO_SYNC_MAIL_FROM` and
`RESEND_API_KEY` there, then `systemctl restart lago-sync`. To look after accounts:

```bash
cd /opt/lago-sync && sudo -u lagosync LAGO_SYNC_DATA=/var/lib/lago-sync \
    .venv/bin/python -m lago_sync.admin usage    # or: quota EMAIL 20MB, quota EMAIL free, capacity
```
