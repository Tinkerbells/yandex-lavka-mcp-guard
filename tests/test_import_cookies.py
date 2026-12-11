import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "import_cookies.py"


def load():
    spec = importlib.util.spec_from_file_location("import_cookies", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_header_is_split_into_named_cookies():
    cookies = load().parse_cookie_header(" Session_id=abc; yandexuid=42; L=; =junk; bad ")
    assert cookies == {"Session_id": "abc", "yandexuid": "42", "L": ""}


def test_values_may_contain_equals():
    assert load().parse_cookie_header("token=a=b; x=1") == {"token": "a=b", "x": "1"}


def test_session_cookies_are_written_owner_only(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("YANDEX_LAVKA_MCP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["import_cookies", "--header", "Session_id=s1; yandexuid=7"])
    assert load().main() == 0

    path = tmp_path / "config.json"
    data = json.loads(path.read_text())
    assert data["cookies"] == {"Session_id": "s1", "yandexuid": "7"}
    assert "User-Agent" in data["headers"]
    assert path.stat().st_mode & 0o777 == 0o600


def test_header_without_session_is_reported_as_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("YANDEX_LAVKA_MCP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["import_cookies", "--header", "yandexuid=7"])
    assert load().main() == 1


def test_existing_config_keeps_location_and_headers(tmp_path, monkeypatch):
    (tmp_path / "config.json").write_text(
        json.dumps({"cookies": {"old": "1"}, "location": {"lat": 59.9, "lon": 30.3}, "headers": {"X-Test": "1"}})
    )
    monkeypatch.setenv("YANDEX_LAVKA_MCP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["import_cookies", "--header", "Session_id=new"])
    load().main()

    data = json.loads((tmp_path / "config.json").read_text())
    assert data["cookies"] == {"Session_id": "new"}
    assert data["location"]["lat"] == 59.9
    assert data["headers"]["X-Test"] == "1"
    assert "User-Agent" in data["headers"]
