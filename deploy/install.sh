#!/usr/bin/env bash
set -euo pipefail

APP_DIR=/opt/yinglei
ENV_DIR=/etc/yinglei

id -u yinglei >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin yinglei
mkdir -p "$APP_DIR/runs" "$ENV_DIR"
chown -R yinglei:yinglei "$APP_DIR"

if [ ! -f "$ENV_DIR/yinglei.env" ]; then
  umask 077
  printf 'YL_ADMIN_TOKEN=%s\n' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')" > "$ENV_DIR/yinglei.env"
fi

install -m 0644 deploy/yinglei.service /etc/systemd/system/yinglei.service
install -m 0644 deploy/nginx.conf /etc/nginx/sites-available/yinglei.conf
ln -sfn /etc/nginx/sites-available/yinglei.conf /etc/nginx/sites-enabled/yinglei.conf
rm -f /etc/nginx/sites-enabled/default
systemctl daemon-reload
systemctl enable yinglei
systemctl enable nginx
nginx -t
systemctl restart yinglei
systemctl restart nginx
