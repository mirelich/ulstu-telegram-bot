#!/bin/bash
set -euo pipefail
restore_archive=""
restore_key=""
if [ "${1:-}" = "--restore" ]; then
    if [ "$#" -ne 3 ]; then echo "Использование: sudo bash install.sh --restore АРХИВ КЛЮЧ"; exit 1; fi
    restore_archive="$(realpath "$2")"
    restore_key="$(realpath "$3")"
elif [ "$#" -ne 0 ]; then
    echo "Неизвестные аргументы"; exit 1
fi
cd "$(dirname "$0")"
if [ "$(id -u)" -ne 0 ]; then echo "Запустите sudo bash install.sh"; exit 1; fi
apt-get update
apt-get install -y python3-venv ca-certificates
if ! id ulstubot >/dev/null 2>&1; then
    useradd --system --create-home --home-dir /var/lib/ulstubot --shell /usr/sbin/nologin ulstubot
fi
install -d -m 755 /opt/ulstubot
install -m 644 bot.py requirements.txt requirements-migration.txt migration.py /opt/ulstubot/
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
if [ -n "$restore_archive" ]; then
    env/bin/pip install -r /opt/ulstubot/requirements-migration.txt
    env/bin/python migration.py restore --archive "$restore_archive" --key "$restore_key" --data /var/lib/ulstubot/.ulstu-bot
    chown -R ulstubot:ulstubot /var/lib/ulstubot/.ulstu-bot
else
    runuser -u ulstubot -- env HOME=/var/lib/ulstubot /opt/ulstubot/env/bin/python bot.py setup
fi
systemctl enable --now ulstubot.service
systemctl is-active ulstubot.service
