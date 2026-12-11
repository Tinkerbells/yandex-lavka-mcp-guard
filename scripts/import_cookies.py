#!/usr/bin/env python3
"""Import a Yandex session into the Lavka MCP config.

    # from the DevTools "Cookie:" request header (pasted or piped)
    docker compose run --rm -T --no-deps --entrypoint python lavka-mcp \\
      /app/scripts/import_cookies.py --header -

Cookies go to $YANDEX_LAVKA_MCP_CONFIG_DIR/config.json (0600) in the volume;
nothing is printed except how many cookies landed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
    "Referer": "https://lavka.yandex.ru/",
}


def config_path() -> Path:
    base = os.environ.get("YANDEX_LAVKA_MCP_CONFIG_DIR")
    if base:
        return Path(base) / "config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "yandex-lavka-mcp" / "config.json"


def parse_cookie_header(header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in header.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        name, value = part.split("=", 1)
        if name.strip():
            cookies[name.strip()] = value.strip()
    return cookies


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--header", help="Cookie header, or - to read it from stdin")
    source.add_argument("--json", help="File with {name: value}")
    args = parser.parse_args()

    if args.header == "-":
        header = sys.stdin.read()
    elif args.header:
        header = args.header
    else:
        header = ""
    if args.header and not header.strip():
        print("Пустой Cookie header.", file=sys.stderr)
        return 1

    cookies = parse_cookie_header(header) if args.header else json.loads(Path(args.json).read_text())
    if not isinstance(cookies, dict) or not cookies:
        print("Не разобрал печеньки.", file=sys.stderr)
        return 1

    path = config_path()
    existing: dict = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            existing = {}
    existing["cookies"] = cookies
    existing.setdefault("headers", {})
    for name, value in DEFAULT_HEADERS.items():
        existing["headers"].setdefault(name, value)

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(existing, fh, ensure_ascii=False, indent=2)
    os.chmod(path, 0o600)

    has_session = bool(cookies.get("Session_id") or cookies.get("Session_id2"))
    print(f"Записал {len(cookies)} cookies в {path}; Session_id: {'есть' if has_session else 'НЕТ'}")
    return 0 if has_session else 1


if __name__ == "__main__":
    raise SystemExit(main())
