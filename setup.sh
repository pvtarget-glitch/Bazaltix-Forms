#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
if [ ! -e .env ]; then
  password=$(openssl rand -hex 16)
  (set -C; printf 'ADMIN_PASSWORD=%s\nCRM_URL=\nCRM_KEY=\n' "$password" > .env)
  printf 'Пароль администратора (сохранён в .env)  %s\n' "$password"
fi
if grep -q "^CRM_NETWORK=." .env; then
  docker compose -f compose.yaml -f compose.crm.yaml up -d --build
else
  docker compose up -d --build
fi
