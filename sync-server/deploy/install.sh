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

cp deploy/nginx-lago-sync.conf /etc/nginx/sites-available/lago-sync
ln -sf /etc/nginx/sites-available/lago-sync /etc/nginx/sites-enabled/lago-sync
nginx -t
systemctl reload nginx

sleep 1
curl -fsS http://127.0.0.1:8011/health && echo " <- lago-sync is up"
