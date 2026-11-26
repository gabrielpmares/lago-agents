#!/usr/bin/env bash
# Install or update the Lago sync server. Run as root on the server, from the folder
# holding lago_sync/, requirements.txt and deploy/ (see sync-server/README.md).
set -euo pipefail
umask 022  # the service runs as lagosync and must read /opt/lago-sync
cd "$(dirname "$0")/.."

id lagosync >/dev/null 2>&1 || useradd --system --home /var/lib/lago-sync --shell /usr/sbin/nologin lagosync
install -d -o lagosync -g lagosync -m 700 /var/lib/lago-sync
install -d -m 755 /opt/lago-sync
rm -rf /opt/lago-sync/lago_sync
cp -r lago_sync requirements.txt /opt/lago-sync/
[ -d /opt/lago-sync/.venv ] || python3 -m venv /opt/lago-sync/.venv
/opt/lago-sync/.venv/bin/pip install -q --upgrade pip
/opt/lago-sync/.venv/bin/pip install -q -r /opt/lago-sync/requirements.txt

if [ ! -f /etc/lago-sync.env ]; then
    cat > /etc/lago-sync.env <<'ENV'
LAGO_SYNC_DATA=/var/lib/lago-sync
LAGO_SYNC_PORT=8011
LAGO_SYNC_MAIL_FROM=Lago Agents <signin@example.com>
RESEND_API_KEY=
ENV
    chmod 600 /etc/lago-sync.env
    echo "Created /etc/lago-sync.env: set LAGO_SYNC_MAIL_FROM and RESEND_API_KEY, then: systemctl restart lago-sync"
fi

cp deploy/lago-sync.service /etc/systemd/system/lago-sync.service
systemctl daemon-reload
systemctl enable --now lago-sync
systemctl restart lago-sync

# Cloudflare's addresses, for nginx-lago-sync.conf: only they may connect, and only their
# CF-Connecting-IP is believed. Kept as they were if Cloudflare can't be reached.
ranges=$(curl -fsS --max-time 20 https://www.cloudflare.com/ips-v4 && echo && curl -fsS --max-time 20 https://www.cloudflare.com/ips-v6) || ranges=""
ranges=$(printf '%s\n' "$ranges" | grep -E '^[0-9a-fA-F:.]+/[0-9]+$' || true)
if [ "$(printf '%s\n' "$ranges" | grep -c /)" -ge 10 ]; then
    printf '%s\n' "$ranges" | sed 's/.*/& 1;/' > /etc/nginx/cloudflare-geo.conf
    printf '%s\n' "$ranges" | sed 's/.*/set_real_ip_from &;/' > /etc/nginx/cloudflare-realip.conf
elif [ ! -f /etc/nginx/cloudflare-geo.conf ]; then
    echo "Couldn't get Cloudflare's addresses from cloudflare.com/ips; run this again." >&2
    exit 1
fi

cp deploy/nginx-lago-sync.conf /etc/nginx/sites-available/lago-sync
ln -sf /etc/nginx/sites-available/lago-sync /etc/nginx/sites-enabled/lago-sync
nginx -t
systemctl reload nginx

for _ in $(seq 20); do  # it takes a few seconds to start
    curl -fsS http://127.0.0.1:8011/health 2>/dev/null && echo " <- lago-sync is up" && exit 0
    sleep 1
done
echo "lago-sync didn't answer: journalctl -u lago-sync" >&2
exit 1
