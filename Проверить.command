#!/bin/bash
set -e
cd "$(dirname "$0")"
tmpdir="$(mktemp -d)"
trap 'rm -rf "$tmpdir"' EXIT
python3 -m venv "$tmpdir/env"
"$tmpdir/env/bin/pip" install -q -r requirements.txt
"$tmpdir/env/bin/python" -B preview.py
read -r -p "Нажмите Enter для выхода."
