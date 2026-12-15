#!/usr/bin/env bash
# Установка бота на VPS (Ubuntu 22.04/24.04, Debian 11/12).
# Скопируйте папку с ботом на сервер и запустите из неё:
#   sudo bash deploy/install.sh
set -euo pipefail

APP=/opt/nhatrang-bot
SRC="$(cd "$(dirname "$0")/.." && pwd)"

if [ "$(id -u)" -ne 0 ]; then
  echo "Запустите через sudo: sudo bash deploy/install.sh"
  exit 1
fi

if [ ! -f "$SRC/token.txt" ] && [ -z "${TELEGRAM_BOT_TOKEN:-}" ]; then
  echo "Нет token.txt рядом с bot.py — положите токен или задайте TELEGRAM_BOT_TOKEN"
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3 python3-requests

mkdir -p "$APP"
cp "$SRC/bot.py" "$APP/"
for f in token.txt favorites.json subs.json images_cache.json; do
  if [ -f "$SRC/$f" ]; then cp "$SRC/$f" "$APP/"; fi
done

sed "s#/opt/nhatrang-bot#$APP#g" "$SRC/deploy/nhatrang-bot.service" \
  > /etc/systemd/system/nhatrang-bot.service

systemctl daemon-reload
systemctl enable nhatrang-bot
systemctl restart nhatrang-bot
sleep 3
systemctl --no-pager --full status nhatrang-bot | head -n 20 || true
echo
echo "Лог: journalctl -u nhatrang-bot -f   (или $APP/bot.log)"
