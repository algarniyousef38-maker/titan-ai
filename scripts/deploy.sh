#!/usr/bin/env sh
# TITAN CAPITAL AI — one-step production deploy on a Linux server with Docker (PAPER mode only).
#   ./scripts/deploy.sh titan.example.com
# Creates .env on first run (random passwords + owner token), then starts
# app + PostgreSQL + Redis + Caddy (automatic HTTPS). Re-running keeps .env and data.
set -eu
DOMAIN="${1:-}"
cd "$(dirname "$0")/.."
command -v docker >/dev/null || { echo "Docker is required: https://docs.docker.com/engine/install/"; exit 1; }
rand() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "$1"; }
if [ ! -f .env ]; then
  [ -n "$DOMAIN" ] || { echo "usage: $0 <your-domain>   (its DNS A record must point to this server)"; exit 1; }
  TOKEN="$(rand 48)"
  sed -e "s/^TITAN_ALLOWED_HOSTS=.*/TITAN_ALLOWED_HOSTS=$DOMAIN/" \
      -e "s/^TITAN_DOMAIN=.*/TITAN_DOMAIN=$DOMAIN/" \
      -e "s/^TITAN_SECRET_OWNER_TOKEN=.*/TITAN_SECRET_OWNER_TOKEN=$TOKEN/" \
      -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$(rand 40)/" \
      -e "s/^REDIS_PASSWORD=.*/REDIS_PASSWORD=$(rand 40)/" .env.example > .env
  chmod 600 .env
  echo "Created .env (mode 600). Owner token — store it in your password manager, it is shown only now:"
  echo "  $TOKEN"
fi
docker compose --profile https up -d --build
echo "Waiting for health..."
i=0; until docker compose exec -T app python -c "import urllib.request,json;d=json.load(urllib.request.urlopen('http://127.0.0.1:8766/api/health',timeout=4));raise SystemExit(0 if d['ok'] else 1)" 2>/dev/null; do
  i=$((i+1)); [ $i -lt 60 ] || { echo "not healthy; see: docker compose logs app"; exit 1; }; sleep 3; done
echo "TITAN is up (PAPER mode): https://$(sed -n 's/^TITAN_DOMAIN=//p' .env)/"
