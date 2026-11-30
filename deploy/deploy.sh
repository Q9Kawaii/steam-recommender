#!/usr/bin/env bash
# Run on the VM from the uploaded project dir:  sudo bash deploy/deploy.sh
# Idempotent. Does not touch other nginx sites, iptables, or other containers.
set -euo pipefail

APP=steam-recommender
OPT=/opt/steam-recommender
PORT=8010
DOMAIN=steam.yashdingar.in
CONF_SRC="$(cd "$(dirname "$0")" && pwd)/nginx-steam.conf"
cd "$(dirname "$0")/.."

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo."; exit 1; }
[ -f "$OPT/.env" ] || { echo "Missing $OPT/.env (see deploy/README.md)."; exit 1; }
chmod 600 "$OPT/.env"

echo "==> Building image"
docker build -t "$APP" .

echo "==> Preparing data dir (uid 10001 = container user)"
mkdir -p "$OPT/data"
chown -R 10001:10001 "$OPT/data"

echo "==> Replacing container"
docker rm -f "$APP" >/dev/null 2>&1 || true
docker run -d --name "$APP" --restart unless-stopped \
  -p 127.0.0.1:$PORT:8000 \
  --env-file "$OPT/.env" \
  -v "$OPT/data:/app/backend/data" \
  --memory 256m \
  "$APP"

echo "==> Waiting for health"
ok=0
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" -ne 1 ]; then
  echo "App did not become healthy. Logs:"; docker logs --tail 50 "$APP"; exit 1
fi
echo "App healthy on 127.0.0.1:$PORT"

echo "==> nginx site"
if [ ! -e /etc/nginx/sites-available/$DOMAIN ]; then
  cp "$CONF_SRC" /etc/nginx/sites-available/$DOMAIN
  echo "Installed /etc/nginx/sites-available/$DOMAIN"
else
  echo "Site config already present, leaving it alone (certbot may have edited it)."
fi
[ -e /etc/nginx/sites-enabled/$DOMAIN ] || ln -s /etc/nginx/sites-available/$DOMAIN /etc/nginx/sites-enabled/$DOMAIN

if nginx -t; then
  systemctl reload nginx
  echo "nginx reloaded."
else
  echo "nginx -t FAILED; not reloading. Fix the config, then reload manually."
  exit 1
fi

cat <<MSG

Done. Next (first time only, after DNS A record for $DOMAIN points here):
  sudo certbot --nginx -d $DOMAIN
Then open https://$DOMAIN
MSG
