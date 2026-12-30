#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -e .env ]; then
  password=$(openssl rand -hex 16)
  (set -C; printf 'ADMIN_PASSWORD=%s\nCRM_URL=\nCRM_KEY=\n' "$password" > .env)
  printf 'Пароль администратора (сохранён в .env)  %s\n' "$password"
fi
if [ "${1:-}" = "--crm" ]; then
  network=${2:-bazaltix-crm_default}
  case "$network" in
    *[!a-zA-Z0-9_.-]*|'') echo "Invalid Docker network" >&2; exit 1 ;;
  esac
  docker network inspect "$network" >/dev/null
  printf '%s\n' "$network" > .forms-network
fi
if [ -s .forms-network ]; then
  CRM_NETWORK=$(cat .forms-network)
  export CRM_NETWORK
  docker compose -f compose.yaml -f compose.crm.yaml up -d --build
elif grep -q "^CRM_NETWORK=." .env; then
  docker compose -f compose.yaml -f compose.crm.yaml up -d --build
else
  docker compose up -d --build
fi
