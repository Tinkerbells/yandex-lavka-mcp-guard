import os
import time

import pytest

from lavka_guard import approvals


def _path(tmp_path):
    return tmp_path / "approvals.json"


def test_grant_then_consume_matches_total_and_version(tmp_path):
    path = _path(tmp_path)
    approvals.grant(1234.5, 42, path=path)

    assert approvals.consume(1234.5, 42, path=path)["total"] == 1234.5
    # single use
    assert approvals.consume(1234.5, 42, path=path) is None


def test_wrong_total_or_version_matches_nothing(tmp_path):
    path = _path(tmp_path)
    approvals.grant(100.0, 7, path=path)

    assert approvals.consume(100.5, 7, path=path) is None
    assert approvals.consume(100.0, 8, path=path) is None
    assert approvals.consume(100.0, None, path=path)["cart_version"] == 7


def test_expired_approval_is_pruned_not_consumed(tmp_path):
    path = _path(tmp_path)
    approvals.grant(50.0, 1, ttl=-1, path=path)

    assert approvals.pending(path=path) == []
    assert approvals.consume(50.0, 1, path=path) is None


def test_file_is_owner_only(tmp_path):
    path = _path(tmp_path)
    approvals.grant(10.0, 1, path=path)

    assert path.stat().st_mode & 0o777 == 0o600


def test_pending_reports_unexpired_only(tmp_path):
    path = _path(tmp_path)
    approvals.grant(10.0, 1, path=path)
    approvals.grant(20.0, 2, ttl=-1, path=path)

    (item,) = approvals.pending(path=path)
    assert item["total"] == 10.0
    assert item["expires_at"] > time.time()


def test_corrupt_file_reads_as_empty(tmp_path):
    path = _path(tmp_path)
    path.write_text("{not json", encoding="utf-8")

    assert approvals.pending(path=path) == []
    assert approvals.consume(1.0, 1, path=path) is None


def test_approval_file_default_is_under_data(monkeypatch):
    monkeypatch.delenv("LAVKA_APPROVAL_FILE", raising=False)
    assert str(approvals.approval_file()) == os.path.join("/data", "approvals.json")
