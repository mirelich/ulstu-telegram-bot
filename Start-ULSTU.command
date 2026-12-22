#!/bin/bash
if [ -x "$HOME/Library/ULSTUVM/bin/limactl" ]; then
    export LIMA_HOME="$HOME/Library/ULSTUVM/instances"
fi
export PATH="$HOME/Library/ULSTUVM/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
job=io.lima-vm.autostart.ulstu
domain="gui/$(id -u)"
trap 'echo; read -r -p "Нажми Enter, чтобы закрыть окно. " answer || true' EXIT
machine() { limactl shell --workdir / ulstu "$@"; }
echo "Проверяю виртуальную машину УлГТУ…"
if ! machine true 2>/dev/null; then
    if launchctl print "$domain/$job" >/dev/null 2>&1; then
        launchctl kickstart "$domain/$job" || exit 1
    else
        launchctl bootstrap "$domain" "$HOME/Library/LaunchAgents/$job.plist" || exit 1
    fi
    echo "Жду запуска Linux…"
    for i in {1..30}; do
        if machine true 2>/dev/null; then break; fi
        sleep 2
    done
    machine true || { echo "Не удалось подключиться к Linux. Сохрани текст ошибки."; exit 1; }
fi
echo "Виртуальная машина работает."
if ! machine systemctl is-active --quiet ulstubot; then
    machine sudo systemctl start ulstubot || exit 1
    sleep 2
fi
if machine systemctl is-active --quiet ulstubot; then
    echo "Служба бота запущена. Отправь /next в Telegram для проверки связи."
else
    echo "Служба бота не запустилась. Сохрани текст ошибки."
    exit 1
fi
