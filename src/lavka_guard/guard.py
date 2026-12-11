"""The Lavka MCP as OpenBot sees it: everything upstream, plus an approval gate.

Upstream ships ``checkout_preview`` and ``confirm_order(confirmed_total)`` and
enforces that the confirmed total equals the previewed one and that the live
cart did not drift. An agent can satisfy both by itself, so this module replaces
``confirm_order`` with one that also needs an approval written by a human at a
terminal in this container (``lavka-approve``).
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

import yandex_lavka_mcp.server as upstream

from . import approvals, branding, upstream_fixes

# Both CSRF headers the current frontend sends; upstream 0.1.6 gets 401 without it.
upstream_fixes.apply()

mcp = upstream.mcp
branding.apply_icon(mcp)

# The one charging tool must be ours; a rename upstream would silently leave the
# unguarded tool in place, so fail at import instead.
mcp.remove_tool("confirm_order")


def _refuse(error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": error, **extra}


@mcp.tool()
async def confirm_order(confirmed_total: float) -> dict[str, Any]:
    """Place the order and charge the card. Needs a human approval first.

    Flow: checkout_preview -> show the user the total -> the user runs
    `lavka-approve` in this container on the host (it shows the live cart and
    asks yes/no) -> call this with the previewed total.

    The order is refused unless: a preview was run in the last few minutes,
    confirmed_total equals it, the live cart still matches the previewed cart
    (same version and total), and an unexpired human approval exists for that
    same total and cart version. An approval is single use, so a refused or
    failed charge needs a new one.

    Returns the order id and payment_status. "wait_user_action" means the bank
    requires 3-D Secure — give the user redirect_url to finish paying.
    cancel_order cancels.
    """
    preview = upstream._LAST_PREVIEW
    if not preview:
        return _refuse(
            "No fresh checkout preview. Run checkout_preview first, show the user "
            "the total, and only then ask for approval."
        )
    age = time.time() - float(preview.get("_ts") or 0)
    if age > upstream._PREVIEW_TTL_SECONDS:
        preview.clear()
        return _refuse(
            f"The checkout preview is stale (older than {upstream._PREVIEW_TTL_SECONDS}s). "
            "Re-run checkout_preview and confirm again."
        )
    preview_total = preview.get("total")
    if preview_total is None:
        return _refuse("Preview had no total; re-run checkout_preview.")
    if abs(float(confirmed_total) - float(preview_total)) > upstream._PRICE_TOLERANCE:
        return _refuse(
            f"Confirmed total {confirmed_total} does not match the previewed total "
            f"{preview_total}. Re-run checkout_preview and confirm the current amount."
        )

    approval = approvals.consume(confirmed_total, preview.get("cart_version"))
    if approval is None:
        waiting = approvals.pending()
        hint = (
            f"There is an approval for {waiting[0]['total']:.2f} (cart version "
            f"{waiting[0].get('cart_version')}), which does not match this cart. "
            if waiting
            else ""
        )
        return _refuse(
            "Nothing was charged: this order has no human approval. " + hint +
            "Ask the user to confirm in a terminal on the OpenBot server: "
            "`cd /opt/homelab/openbot && sudo docker compose exec lavka-mcp lavka-approve` "
            "(it shows the live cart and total and asks yes/no), then call "
            "confirm_order again with the previewed total. Do not place the order "
            "without that yes.",
            requires_human_approval=True,
        )

    result = await upstream.confirm_order(float(confirmed_total))
    if isinstance(result, dict):
        result["approved_total"] = approval["total"]
        result["approved_cart_version"] = approval.get("cart_version")
    return result


@mcp.tool()
def order_approval_status() -> dict[str, Any]:
    """Whether a human approval for a charge is waiting right now. Read-only.

    Use it before asking the user to approve: when an approval is waiting, show
    its total and cart version and go straight to confirm_order.
    """
    items = approvals.pending()
    preview = upstream._LAST_PREVIEW
    return {
        "ok": True,
        "approvals": [
            {
                "total": item["total"],
                "cart_version": item.get("cart_version"),
                "expires_in_seconds": round(float(item["expires_at"]) - time.time()),
            }
            for item in items
        ],
        "preview": (
            {
                "total": preview.get("total"),
                "cart_version": preview.get("cart_version"),
                "age_seconds": round(time.time() - float(preview.get("_ts") or 0)),
            }
            if preview
            else None
        ),
    }


# --- product photos -------------------------------------------------------

_IMAGE_UA = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36"
    ),
    # Png/jpeg only: the CDN honours Accept, and some chat renderers skip webp.
    "Accept": "image/png,image/jpeg;q=0.9",
}
_MAX_IMAGE_BYTES = 8 * 1024 * 1024


async def _fetch_image(url: str) -> bytes:
    import httpx

    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0), follow_redirects=True) as client:
        resp = await client.get(url, headers=_IMAGE_UA)
        resp.raise_for_status()
        data = resp.content
    if len(data) > _MAX_IMAGE_BYTES:
        raise ValueError(f"image is {len(data)} bytes, refusing to inline it")
    return data


def _sniff_format(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    raise ValueError("unexpected image format")


# Photos land in a volume the agent container also mounts, so the app attaches
# real bytes by path. Sending only base64 made the model write the payload to a
# file verbatim: the attachment came out as text named *.png and never rendered.
_MEDIA_DIR = Path(os.environ.get("LAVKA_MEDIA_DIR", "/media"))
_MEDIA_AGENT_DIR = os.environ.get("LAVKA_MEDIA_AGENT_DIR", "/data/OpenBot/Shared/Lavka")


def _save_media(data: bytes, name: str) -> str | None:
    """Write the photo for the agent; return the path its container sees."""
    try:
        _MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        path = _MEDIA_DIR / name
        if not path.exists() or path.stat().st_size != len(data):
            path.write_bytes(data)
        return f"{_MEDIA_AGENT_DIR.rstrip('/')}/{name}"
    except OSError:
        return None


@mcp.tool()
async def product_photo(product_id: str, size: int = 600, inline: bool = False) -> Any:
    """Photo of a product, saved to a file you can attach to your reply.

    Pass the product id from search_products / get_product. size is the square
    side in pixels (200–1200, default 600).

    Returns `file` — a real PNG/JPEG on your filesystem, ready to attach as-is —
    plus title, price and a shareable URL. Attach `file` to your answer; never
    write the payload to disk yourself. With inline=true it returns the image as
    MCP image content instead, for clients that render it.

    Read-only, no cart impact.
    """
    size = max(200, min(1200, int(size)))
    try:
        product = await upstream._with_client(
            lambda client: client.get_product(product_id), require_location=False
        )
    except Exception as exc:  # noqa: BLE001 — surface the reason, don't paper over it
        return _refuse(f"Could not load product {product_id}: {exc}")

    url = product.get("image")
    if not url:
        return _refuse(
            f"Product {product_id} has no photo in the catalog.",
            title=product.get("title"),
        )
    url = url.replace("600x600", f"{size}x{size}")
    try:
        data = await _fetch_image(url)
        fmt = _sniff_format(data)
    except Exception as exc:  # noqa: BLE001
        return _refuse(f"Could not fetch the photo: {exc}", image=url, title=product.get("title"))

    from mcp.server.fastmcp import Image

    caption = f"{product.get('title')} — {product.get('price')} ₽ ({product.get('quantity_label') or ''}). {url}"
    if inline:
        return [Image(data=data, format=fmt), caption.strip()]

    safe_id = re.sub(r"[^A-Za-z0-9_-]", "", product_id)[:32] or "product"
    saved = _save_media(data, f"{safe_id}_{size}.{fmt}")
    if saved is None:  # media volume unavailable — still better than nothing
        return [Image(data=data, format=fmt), caption.strip()]
    return {
        "ok": True,
        "file": saved,
        "bytes": len(data),
        "mime_type": f"image/{fmt}",
        "title": product.get("title"),
        "price": product.get("price"),
        "quantity_label": product.get("quantity_label"),
        "url": url,
        "note": "Attach `file` as-is; do not decode or rewrite the bytes.",
    }
