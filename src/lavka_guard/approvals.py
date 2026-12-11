"""Out-of-band approval for charging an order.

The agent can call every Lavka tool on its own, including ``confirm_order``, so
the preview/confirm contract of the upstream server (matching total and cart
version) is a guard against mistakes, not against a model that decides on its
own. This module adds the missing half: a record that can only be written by a
human at a terminal in the MCP container (``lavka-approve``).

An approval is bound to the exact cart version and total that the human saw, is
consumed by the first ``confirm_order`` that matches it, and expires.
"""

from __future__ import annotations

import fcntl
import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any

TOLERANCE = 0.01
DEFAULT_TTL_SECONDS = 300


def approval_file() -> Path:
    return Path(os.environ.get("LAVKA_APPROVAL_FILE", "/data/approvals.json"))


@contextmanager
def _locked(path: Path):
    """Serialize the CLI and the server: both rewrite the same file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = path.with_name(path.name + ".lock")
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "[]")
    except (FileNotFoundError, ValueError):
        return []
    return [item for item in data if isinstance(item, dict)]


def _write(path: Path, items: list[dict[str, Any]]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(items, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _live(items: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    return [item for item in items if float(item.get("expires_at") or 0) > now]


def grant(
    total: float,
    cart_version: Any,
    *,
    ttl: float = DEFAULT_TTL_SECONDS,
    summary: dict[str, Any] | None = None,
    path: Path | None = None,
) -> dict[str, Any]:
    """Record a human approval for one cart at one total."""
    path = path or approval_file()
    now = time.time()
    with _locked(path):
        items = _live(_read(path), now)
        item = {
            "nonce": uuid.uuid4().hex,
            "total": round(float(total), 2),
            "cart_version": cart_version,
            "created_at": now,
            "expires_at": now + ttl,
            "summary": summary or {},
        }
        items.append(item)
        _write(path, items)
    return item


def pending(path: Path | None = None) -> list[dict[str, Any]]:
    """Unexpired approvals, for a read-only tool result. Prunes the file."""
    path = path or approval_file()
    now = time.time()
    with _locked(path):
        items = _read(path)
        live = _live(items, now)
        if len(live) != len(items):
            _write(path, live)
    return live


def consume(
    total: float,
    cart_version: Any,
    *,
    path: Path | None = None,
    tolerance: float = TOLERANCE,
) -> dict[str, Any] | None:
    """Take the approval that matches this total and cart version, if any.

    The approval is removed first, so a charge that then fails cannot be retried
    with the same approval — the human approves again.
    """
    path = path or approval_file()
    now = time.time()
    with _locked(path):
        items = _read(path)
        live = _live(items, now)
        match: dict[str, Any] | None = None
        for item in live:
            if abs(float(item.get("total") or 0) - float(total)) > tolerance:
                continue
            approved_version = item.get("cart_version")
            if cart_version is not None and approved_version is not None:
                if int(approved_version) != int(cart_version):
                    continue
            match = item
            break
        _write(path, [item for item in live if item is not match])
    return match
