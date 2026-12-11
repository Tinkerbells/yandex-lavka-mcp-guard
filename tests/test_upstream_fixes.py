from lavka_guard.upstream_fixes import csrf_tokens

PAGE = (
    '{"csrfToken":"bff-value:1","pageData":{},"sessionId":"x",'
    '"authProxyCsrfToken":"proxy-value:2"}'
)


def test_both_tokens_are_read_from_the_page_props():
    assert csrf_tokens(PAGE) == ("proxy-value:2", "bff-value:1")


def test_missing_fields_are_none():
    assert csrf_tokens('<script>{"csrfToken":"only-bff"}</script>') == (None, "only-bff")
    assert csrf_tokens("<html></html>") == (None, None)


def test_a_page_that_sets_the_same_field_twice_uses_the_first():
    page = '{"csrfToken":"first","csrfToken":"second"}'
    assert csrf_tokens(page) == (None, "first")


class _FakeClient:
    def __init__(self, cart_items, product_price=None):
        self._cart_items = cart_items
        self._product_price = product_price
        self.product_lookups = 0

    async def _get_cart_raw(self):
        return {"items": self._cart_items}

    async def get_product(self, product_id):
        self.product_lookups += 1
        return {"id": product_id, "price": self._product_price}


async def _run(fake, explicit_price=None, quantity=1):
    from lavka_guard import upstream_fixes as uf
    sent = {}

    class Recorder:
        async def original(self, client, product_id, quantity=1, *, price=None):
            sent["price"] = price
            return {"items": []}

    uf._original_add_to_cart = Recorder().original
    fake._price_of = lambda cart, pid: next(
        (it.get("price") for it in cart["items"] if it.get("id") == pid), None
    )
    await uf._add_to_cart(fake, "pid-1", quantity, price=explicit_price)
    return sent["price"]


import asyncio


def test_new_item_price_is_taken_from_the_product_card():
    fake = _FakeClient([], product_price=99.0)
    assert asyncio.run(_run(fake)) == 99.0
    assert fake.product_lookups == 1


def test_explicit_price_wins_and_skips_the_lookup():
    fake = _FakeClient([], product_price=99.0)
    assert asyncio.run(_run(fake, explicit_price=42.5)) == 42.5
    assert fake.product_lookups == 0


def test_item_already_in_the_cart_keeps_its_price():
    fake = _FakeClient([{"id": "pid-1", "price": 7.5}], product_price=99.0)
    assert asyncio.run(_run(fake)) == 7.5
    assert fake.product_lookups == 0


def test_apply_is_idempotent():
    from lavka_guard import upstream_fixes as uf
    from yandex_lavka_mcp.client import LavkaClient

    uf.apply()
    patched = LavkaClient.add_to_cart
    if not getattr(patched, "__lavka_patched__", False):
        uf.apply()  # first apply may have been skipped if already wrapped elsewhere
        patched = LavkaClient.add_to_cart
    uf.apply()
    assert LavkaClient.add_to_cart is patched


def test_real_trim_product_gains_an_image_url():
    from yandex_lavka_mcp.client import LavkaClient
    from lavka_guard import upstream_fixes as uf

    uf.apply()
    raw = {
        "id": "pid-1",
        "title": "Молоко",
        "price": 99.0,
        "snippetImage": {"url": "https://img/get-grocery-goods/x/{w}x{h}"},
    }
    # Upstream's _trim_product is a staticmethod: the patch must keep that shape.
    trimmed = LavkaClient._trim_product(raw)
    assert trimmed["image"] == "https://img/get-grocery-goods/x/600x600"


def test_image_url_falls_back_to_templates_and_ignores_missing():
    from lavka_guard import upstream_fixes as uf

    assert uf._image_url({"imageUrlTemplates": ["https://t/{w}x{h}"]}) == "https://t/600x600"
    assert uf._image_url({"imageUrlTemplates": ["https://t/{w}x{h}"]}, size=300) == "https://t/300x300"
    assert uf._image_url({}) is None
    assert uf._image_url({"snippetImage": "nope"}) is None
