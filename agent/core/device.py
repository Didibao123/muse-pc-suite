"""Multi-device naming, minimum backend (2026-12-30).

Naming and inventory only: a stable device_id (generated once,
persisted in config) plus a human device_name (default: hostname)
so tokens and health can say WHICH machine they belong to.
No remote orchestration, no cross-device routing."""
import socket, uuid

MAX_DEVICE_NAME = 64


def validate_device_name(name):
    """Cleaned name or None. 1-64 chars after strip, no control
    characters; unicode (e.g. Chinese) names are fine."""
    if not isinstance(name, str):
        return None
    name = name.strip()
    if not name or len(name) > MAX_DEVICE_NAME:
        return None
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        return None
    return name


def default_device_name():
    try:
        host = socket.gethostname().strip()
    except Exception:
        host = ""
    return validate_device_name(host) or "unknown-device"


def new_device_id():
    return uuid.uuid4().hex


def valid_device_id(value):
    return isinstance(value, str) and 8 <= len(value) <= 64 \
        and all(ch.isalnum() or ch == "-" for ch in value)
