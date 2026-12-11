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


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"0" * 32


def test_sniff_format_recognizes_common_web_images():
    assert guard._sniff_format(PNG) == "png"
    assert guard._sniff_format(JPEG) == "jpeg"
    assert guard._sniff_format(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "webp"
    with pytest.raises(ValueError):
        guard._sniff_format(b"GIF89a")


def _photo_env(monkeypatch, product, payload=PNG, tmp_path=None):
    async def fake_with_client(fn, **kwargs):
        return product

    async def fake_fetch(url):
        fake_fetch.url = url
        return payload

    monkeypatch.setattr(guard.upstream, "_with_client", fake_with_client)
    monkeypatch.setattr(guard, "_fetch_image", fake_fetch)
    if tmp_path is not None:
        monkeypatch.setattr(guard, "_MEDIA_DIR", tmp_path)
        monkeypatch.setattr(guard, "_MEDIA_AGENT_DIR", "/data/OpenBot/Shared/Lavka")
    return fake_fetch


def test_product_photo_saves_real_bytes_for_the_agent(monkeypatch, tmp_path):
    """The attachment must be an image, not base64 text named .png."""
    seen = _photo_env(monkeypatch, {
        "image": "https://img/x/600x600", "title": "Молоко", "price": 99.0, "quantity_label": "900 мл",
    }, tmp_path=tmp_path)
    out = asyncio.run(guard.product_photo("pid1"))
    assert out["ok"] is True and out["mime_type"] == "image/png"
    assert out["file"].startswith("/data/OpenBot/Shared/Lavka/pid1_600.png")
    saved = tmp_path / "pid1_600.png"
    assert saved.read_bytes() == PNG, "the file must hold the image itself"
    assert out["title"] == "Молоко" and out["price"] == 99.0
    assert seen.url == "https://img/x/600x600"


def test_product_photo_inline_returns_image_content(monkeypatch, tmp_path):
    _photo_env(monkeypatch, {"image": "https://img/x/600x600", "title": "T", "price": 1.0}, tmp_path=tmp_path)
    out = asyncio.run(guard.product_photo("pid", inline=True))
    assert isinstance(out, list) and len(out) == 2
    assert out[0].to_image_content().mimeType == "image/png"
    assert not list(tmp_path.iterdir()), "inline mode must not leave a file"


def test_product_photo_clamps_size(monkeypatch, tmp_path):
    seen = _photo_env(
        monkeypatch, {"image": "https://img/x/600x600", "title": "T", "price": 1.0}, tmp_path=tmp_path
    )
    out = asyncio.run(guard.product_photo("pid", size=5000))
    assert seen.url == "https://img/x/1200x1200"
    assert out["file"].endswith("_1200.png")


def test_product_photo_without_photo_is_a_clear_refusal(monkeypatch):
    _photo_env(monkeypatch, {"title": "T"})
    out = asyncio.run(guard.product_photo("pid"))
    assert out["ok"] is False and "no photo" in out["error"]


def test_photo_request_prefers_universally_supported_formats():
    assert "image/png" in guard._IMAGE_UA["Accept"]
    assert "webp" not in guard._IMAGE_UA["Accept"]
