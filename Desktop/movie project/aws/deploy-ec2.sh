#!/usr/bin/env bash
# Movie Magic - Amazon EC2 Deployment Script
# Prerequisites: Attach IAM Instance Profile (MovieMagicEC2Role) to this EC2 instance.
set -euo pipefail

APP_DIR="${APP_DIR:-/opt/moviemagic}"
PYTHON_BIN="${PYTHON_BIN:-python3}"

echo "==> Setting up Movie Magic in ${APP_DIR}"
cd "${APP_DIR}"

if [ ! -d ".venv" ]; then
  ${PYTHON_BIN} -m venv .venv
fi

source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

if [ ! -f ".env" ]; then
  echo "WARNING: .env not found. Copying .env.example — update SNS_TOPIC_ARN and SECRET_KEY!"
  cp .env.example .env
fi

SERVICE_FILE="/etc/systemd/system/moviemagic.service"
echo "==> Creating systemd service at ${SERVICE_FILE}"
sudo tee "${SERVICE_FILE}" > /dev/null <<EOF
[Unit]
Description=Movie Magic Smart Movie Ticket Booking System (Gunicorn)
After=network.target

[Service]
User=${USER}
WorkingDirectory=${APP_DIR}
EnvironmentFile=${APP_DIR}/.env
ExecStart=${APP_DIR}/.venv/bin/gunicorn --workers 3 --bind 0.0.0.0:5000 app:app
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable moviemagic
sudo systemctl restart moviemagic
sudo systemctl status moviemagic --no-pager

echo "==> Movie Magic deployed! Verify health: curl http://127.0.0.1:5000/api/health"
