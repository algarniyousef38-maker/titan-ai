#!/usr/bin/env bash
# TITAN CAPITAL AI — fresh Ubuntu/Debian VPS installer (PAPER mode only).
#
#   curl -fsSL https://raw.githubusercontent.com/algarniyousef38-maker/titan-ai/main/scripts/install-vps.sh | sudo bash -s -- your-domain.com
#
# Installs Docker (Docker's official get.docker.com script) and git if missing, opens 80/443
# when ufw is active, clones/updates the repo into /opt/titan-ai, then runs scripts/deploy.sh:
# random secrets in .env (mode 600), app + PostgreSQL + Redis + Caddy (automatic HTTPS),
# waits for health and prints the owner token once (first run only).
# Re-running updates the code (fast-forward only) and keeps .env and all data.
# Env overrides: TITAN_REF (default main), TITAN_DIR (default /opt/titan-ai), TITAN_REPO.
set -euo pipefail

DOMAIN="${1:-}"
REF="${TITAN_REF:-main}"
DIR="${TITAN_DIR:-/opt/titan-ai}"
REPO="${TITAN_REPO:-https://github.com/algarniyousef38-maker/titan-ai.git}"

die() { echo "ERROR: $*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "run as root: ... | sudo bash -s -- your-domain.com"
if [ ! -f "$DIR/.env" ]; then
  [ -n "$DOMAIN" ] || die "usage: install-vps.sh <your-domain>  (its DNS A record must point to this server)"
  echo "$DOMAIN" | grep -Eq '^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,}$' \
    || die "'$DOMAIN' is not a valid domain name"
fi

echo "==> Docker"
if ! command -v docker >/dev/null 2>&1; then
  command -v curl >/dev/null 2>&1 || { apt-get update -qq && apt-get install -y -qq curl; }
  curl -fsSL https://get.docker.com | sh
fi
systemctl enable --now docker >/dev/null 2>&1 || true
docker compose version >/dev/null 2>&1 || die "docker compose plugin missing (install docker-compose-plugin)"

echo "==> git"
command -v git >/dev/null 2>&1 || { apt-get update -qq && apt-get install -y -qq git; }

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "==> ufw: allowing 80/tcp and 443/tcp (HTTPS certificate + site)"
  ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
fi

echo "==> code ($REF) in $DIR"
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" diff --quiet && git -C "$DIR" diff --cached --quiet \
    || die "$DIR has local changes; not overwriting them"
  git -C "$DIR" fetch --quiet origin
  git -C "$DIR" checkout --quiet "$REF"
  git -C "$DIR" pull --quiet --ff-only origin "$REF" 2>/dev/null || true   # tags/commits: nothing to pull
else
  git clone --quiet "$REPO" "$DIR"
  git -C "$DIR" checkout --quiet "$REF"
fi
echo "    at $(git -C "$DIR" log --oneline -1)"

if [ -n "$DOMAIN" ] && command -v getent >/dev/null 2>&1; then
  ME="$(curl -fsS -m 5 https://api.ipify.org 2>/dev/null || true)"
  DNS="$( (getent ahostsv4 "$DOMAIN" 2>/dev/null || true) | awk 'NR==1{print $1}')"
  if [ -n "$ME" ] && [ "$DNS" != "$ME" ]; then
    echo "WARNING: $DOMAIN resolves to '${DNS:-nothing}', this server is $ME."
    echo "         HTTPS certificates will fail until the DNS A record points here (Caddy keeps retrying)."
  fi
fi

echo "==> deploy"
cd "$DIR"
./scripts/deploy.sh "$DOMAIN"
echo "Secrets are in $DIR/.env (root only). Update later: rerun this same command."
