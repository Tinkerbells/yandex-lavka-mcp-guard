import asyncio
import time

import pytest
import yandex_lavka_mcp.server as upstream

from lavka_guard import approvals, guard


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("LAVKA_APPROVAL_FILE", str(tmp_path / "approvals.json"))
    upstream._LAST_PREVIEW.clear()
    yield tmp_path


def _preview(total=100.0, version=5, age=0.0):
    upstream._LAST_PREVIEW.update(
        {"total": total, "cart_version": version, "_ts": time.time() - age}
    )


def test_charging_tool_is_the_guarded_one():
    names = [tool.name for tool in guard.mcp._tool_manager.list_tools()]
    assert names.count("confirm_order") == 1
    assert guard.confirm_order is not upstream.confirm_order


def test_no_preview_refuses():
    result = asyncio.run(guard.confirm_order(100.0))
    assert result["ok"] is False
    assert "checkout_preview" in result["error"]


def test_stale_preview_refuses():
    _preview(age=upstream._PREVIEW_TTL_SECONDS + 1)
    result = asyncio.run(guard.confirm_order(100.0))
    assert result["ok"] is False
    assert "stale" in result["error"]


def test_total_mismatch_refuses_before_approval_is_touched(tmp_path):
    _preview(total=100.0)
    approvals.grant(100.0, 5)

    result = asyncio.run(guard.confirm_order(99.0))
    assert result["ok"] is False
    assert "does not match" in result["error"]
    # the approval for the real total survives
    assert approvals.consume(100.0, 5) is not None


def test_without_human_approval_nothing_is_charged(monkeypatch):
    _preview()

    async def boom(*_args, **_kwargs):  # pragma: no cover - must never run
        raise AssertionError("upstream confirm_order called without an approval")

    monkeypatch.setattr(upstream, "confirm_order", boom)
    result = asyncio.run(guard.confirm_order(100.0))

    assert result["ok"] is False
    assert result["requires_human_approval"] is True
    assert "lavka-approve" in result["error"]


def test_approval_for_another_cart_version_does_not_charge(monkeypatch):
    _preview(version=6)
    approvals.grant(100.0, 5)

    async def boom(*_args, **_kwargs):  # pragma: no cover
        raise AssertionError("charged with an approval for a different cart")

    monkeypatch.setattr(upstream, "confirm_order", boom)
    result = asyncio.run(guard.confirm_order(100.0))

    assert result["ok"] is False
    assert "does not match this cart" in result["error"]


def test_matching_approval_charges_once(monkeypatch):
    _preview(total=100.0, version=5)
    approvals.grant(100.0, 5)
    calls = []

    async def fake(total):
        calls.append(total)
        return {"ok": True, "order": {"order_id": "abc"}}

    monkeypatch.setattr(upstream, "confirm_order", fake)
    first = asyncio.run(guard.confirm_order(100.0))
    second = asyncio.run(guard.confirm_order(100.0))

    assert first["ok"] is True
    assert first["approved_total"] == 100.0
    assert calls == [100.0]
    assert second["ok"] is False
    assert second["requires_human_approval"] is True


def test_approval_status_lists_waiting_approvals():
    _preview(total=42.0, version=3)
    approvals.grant(42.0, 3)

    status = guard.order_approval_status()
    assert status["approvals"][0]["total"] == 42.0
    assert status["preview"]["cart_version"] == 3


def test_tool_description_tells_the_agent_about_the_approval():
    tool = next(t for t in guard.mcp._tool_manager.list_tools() if t.name == "confirm_order")
    assert "lavka-approve" in (tool.description or "")


def test_approve_cli_applies_the_upstream_fixes():
    # The CLI builds its own client; a missing CSRF patch made it answer 401
    # while the server tools worked.
    from lavka_guard import approve_cli  # noqa: F401
    from yandex_lavka_mcp.client import LavkaClient

    assert getattr(LavkaClient._lavka_headers, "__module__", "") == "lavka_guard.upstream_fixes"


def test_server_advertises_the_lavka_icon():
    icons = guard.mcp._mcp_server.icons
    assert icons and icons[0].mimeType == "image/svg+xml"
    assert icons[0].src.startswith("data:image/svg+xml;base64,")
