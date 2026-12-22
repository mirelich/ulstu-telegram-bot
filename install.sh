#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [ "$(id -u)" -ne 0 ]; then echo "Запустите sudo bash install.sh"; exit 1; fi
apt-get update
apt-get install -y python3-venv ca-certificates
if ! id ulstubot >/dev/null 2>&1; then
    useradd --system --create-home --home-dir /var/lib/ulstubot --shell /usr/sbin/nologin ulstubot
fi
install -d -m 755 /opt/ulstubot
install -m 644 bot.py requirements.txt /opt/ulstubot/
cd /opt/ulstubot
python3 -m venv env
env/bin/pip install -r requirements.txt
cat >/etc/systemd/system/ulstubot.service <<'EOF'
[Unit]
Description=ULSTU Telegram report
Wants=network-online.target
After=network-online.target
[Service]
Type=simple
Restart=always
RestartSec=10
User=ulstubot
WorkingDirectory=/opt/ulstubot
ExecStart=/opt/ulstubot/env/bin/python /opt/ulstubot/bot.py listen
NoNewPrivileges=yes
PrivateTmp=yes
ProtectHome=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/ulstubot
UMask=0077
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
if systemctl cat ulstubot.timer >/dev/null 2>&1; then systemctl disable --now ulstubot.timer; fi
systemctl stop ulstubot.service
runuser -u ulstubot -- env HOME=/var/lib/ulstubot /opt/ulstubot/env/bin/python bot.py setup
systemctl enable --now ulstubot.service
systemctl is-active ulstubot.service
