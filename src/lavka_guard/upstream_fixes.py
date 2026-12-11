"""Fixes for the upstream client that are not about money safety.

Yandex reworked its CSRF scheme: the web app now sends two tokens, taken from
different fields of the homepage JSON.

    x-csrf-token      <- page props ``authProxyCsrfToken``
    x-csrf-token-bff  <- page props ``csrfToken``

``yandex-lavka-mcp`` 0.1.6 reads the first ``"csrfToken"`` it finds (the BFF one)
and sends it as ``x-csrf-token``, with no ``x-csrf-token-bff`` at all, so every
API call answers ``401 {"message":"[Csrf] Successful blocking"}``.
"""

from __future__ import annotations

import re
from typing import Any

from yandex_lavka_mcp.client import LavkaClient
from yandex_lavka_mcp.errors import LavkaAuthError

_CSRF_FIELD = re.compile(r'"(authProxyCsrfToken|csrfToken)"\s*:\s*"([^"]+)"')


def csrf_tokens(html: str) -> tuple[str | None, str | None]:
    """Return (auth_proxy_token, bff_token) from the homepage JSON."""
    found: dict[str, str] = {}
    for name, value in _CSRF_FIELD.findall(html):
        found.setdefault(name, value)
    return found.get("authProxyCsrfToken"), found.get("csrfToken")


async def _ensure_csrf(self: LavkaClient, *, force: bool = False) -> None:
    if getattr(self, "_csrf_bff", None) and not force:
        return
    assert self._client is not None
    resp = await self._client.get("/")
    if resp.status_code in (401, 403):
        raise LavkaAuthError(
            f"Lavka session is not authorized (HTTP {resp.status_code}). "
            "Re-capture your Yandex cookies."
        )
    auth_proxy, bff = csrf_tokens(resp.text)
    if auth_proxy:
        self._csrf_token = auth_proxy
    if bff:
        self._csrf_bff = bff


def _lavka_headers(self: LavkaClient) -> dict[str, str]:
    headers: dict[str, Any] = {
        "X-Requested-With": "XMLHttpRequest",
        "X-Lavka-Web-Locale": str(self._ctx("locale", "ru-RU")),
        "X-Lavka-Web-City": str(self._ctx("webCity", "213")),
        "X-Captcha-Service": "lavka",
        "X-Captcha-Language": "ru",
        # The web app sends it on every data call of a signed-in session.
        "X-Grocery-Trusted-User": "true",
    }
    if getattr(self, "_csrf_token", None):
        headers["X-CSRF-Token"] = self._csrf_token
    if getattr(self, "_csrf_bff", None):
        headers["X-CSRF-Token-Bff"] = self._csrf_bff
    return headers


def apply() -> None:
    LavkaClient._ensure_csrf = _ensure_csrf
    LavkaClient._lavka_headers = _lavka_headers
    _patch_add_to_cart()
    _patch_trim_product()


# --- add_to_cart: the API now requires a numeric price for NEW items --------
#
# Lavka rejects a cart write whose item has no price: the body carries
# ``"price": ""`` and the API answers 400 ``items[0].price is a required
# field``. Upstream only looked the price up in the current cart, so adding an
# item that is not in the cart yet always failed unless the caller passed
# ``price``. Resolve it from the product card instead.

_original_add_to_cart = LavkaClient.add_to_cart


async def _add_to_cart(self: LavkaClient, product_id: str, quantity: int = 1, *, price=None):
    if price is None:
        cart = await self._get_cart_raw()
        price = self._price_of(cart, product_id)
    if price is None:
        product = await self.get_product(product_id)
        price = product.get("price") if isinstance(product, dict) else None
    return await _original_add_to_cart(self, product_id, quantity, price=price)


_add_to_cart.__lavka_patched__ = True


def _patch_add_to_cart() -> None:
    if getattr(LavkaClient.add_to_cart, "__lavka_patched__", False):
        return
    LavkaClient.add_to_cart = _add_to_cart


# --- product images --------------------------------------------------------
#
# The product payload carries `snippetImage.url` / `imageUrlTemplates` with a
# `{w}x{h}` placeholder, but `_trim_product` drops them, so agents had no way to
# show a photo. Keep a ready-to-use URL in every trimmed product.

_original_trim_product = LavkaClient._trim_product


def _image_url(product: dict[str, Any], size: int = 600) -> str | None:
    if not isinstance(product, dict):
        return None
    snippet = product.get("snippetImage")
    if isinstance(snippet, dict) and isinstance(snippet.get("url"), str):
        return snippet["url"].replace("{w}x{h}", f"{size}x{size}")
    templates = product.get("imageUrlTemplates")
    if isinstance(templates, list) and templates and isinstance(templates[0], str):
        return templates[0].replace("{w}x{h}", f"{size}x{size}")
    return None


def _trim_product(item: dict[str, Any]):
    # Upstream declares it a staticmethod, so the patch must accept one argument.
    detail = _original_trim_product(item)
    if isinstance(detail, dict):
        url = _image_url(item)
        if url:
            detail["image"] = url
    return detail


_trim_product.__lavka_patched__ = True


def _patch_trim_product() -> None:
    if getattr(LavkaClient._trim_product, "__lavka_patched__", False):
        return
    LavkaClient._trim_product = staticmethod(_trim_product)
