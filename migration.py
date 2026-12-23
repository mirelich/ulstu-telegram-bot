"""Encrypt and restore a single student's bot state."""
import argparse
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile


MAGIC = b"ULSTU-BACKUP-1\x00"
STATE_FILES = {
    "config.json", "debts.json", "calendar.json", "history.json",
    "ids.json", "notes.json", "attachments.json", "options.json",
    "next.json", "offset.json", "notifications.json", "pending.json",
    "heartbeat.json", "recover.json"
}


def snapshot(data_dir, group=None):
    state = {}
    for name in sorted(STATE_FILES):
        path = data_dir / name
        if path.is_file():
            state[name] = json.loads(path.read_text(encoding="utf-8"))
    if group:
        state["config.json"]["group"] = group
    return state


def validate(state):
    if not isinstance(state, dict) or set(state) - STATE_FILES:
        raise ValueError("Некорректный архив")
    config = state.get("config.json")
    if not isinstance(config, dict) or not all(config.get(k) for k in ("login", "password", "token", "chat", "group")):
        raise ValueError("В архиве отсутствуют обязательные настройки")


def create_key(path):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key = AESGCM.generate_key(bit_length=256)
    with path.open("xb") as f:
        f.write(key)
    return key


def encrypt(state, archive, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    validate(state)
    nonce = secrets.token_bytes(12)
    payload = json.dumps(state, ensure_ascii=False).encode("utf-8")
    archive.write_bytes(MAGIC + nonce + AESGCM(key).encrypt(nonce, payload, MAGIC))


def decrypt(archive, key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    payload = archive.read_bytes()
    if not payload.startswith(MAGIC):
        raise ValueError("Неизвестный формат архива")
    nonce = payload[len(MAGIC):len(MAGIC)+12]
    state = json.loads(AESGCM(key).decrypt(nonce, payload[len(MAGIC)+12:], MAGIC))
    validate(state)
    return state


def restore(state, destination):
    validate(state)
    if destination.exists():
        if not destination.is_dir() or any(destination.iterdir()):
            raise ValueError("Каталог данных должен быть пустым")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        staging = Path(temp) / "state"
        staging.mkdir(mode=0o700)
        for name, value in state.items():
            (staging / name).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        staging.replace(destination)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("snapshot", "encrypt", "verify", "restore"))
    parser.add_argument("--data", type=Path)
    parser.add_argument("--group", help="Группа для старых установок")
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--key", type=Path)
    args = parser.parse_args()
    if args.action == "snapshot":
        validate(state := snapshot(args.data, args.group))
        json.dump(state, sys.stdout, ensure_ascii=False)
        return
    if not args.archive or not args.key:
        parser.error("Нужны --archive и --key")
    if args.action == "encrypt":
        state = json.load(sys.stdin) if args.data is None else snapshot(args.data, args.group)
        validate(state)
        key = args.key.read_bytes() if args.key.exists() else create_key(args.key)
        encrypt(state, args.archive, key)
    else:
        state = decrypt(args.archive, args.key.read_bytes())
        if args.action == "restore":
            restore(state, args.data)
    print("OK", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Never print configuration or decrypted state in error reports.
        sys.exit("Ошибка переноса: " + type(exc).__name__)
