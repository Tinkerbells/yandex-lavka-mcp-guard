# yandex-lavka-mcp-guard

MCP-сервер [Яндекс Лавки](https://lavka.yandex.ru) для AI-агентов: поиск товаров,
корзина, адреса, история заказов — **и оформление заказа, которое агент не может
провести сам**.

Обёртка над [`Dudude-bit/yandex-lavka-mcp`](https://github.com/Dudude-bit/yandex-lavka-mcp)
(пакет `yandex-lavka-mcp==0.1.6`, статья на
[Хабре](https://habr.com/ru/articles/1062042/)). Все инструменты каталога и
корзины — из upstream; заменены только списание денег и три сломанных места.

Неофициально, к Яндексу отношения не имеет.

## Зачем

В upstream `confirm_order` доверяет сумме, которую передаёт **сам агент**:

```python
async def confirm_order(self, confirmed_total: float):
    if preview and abs(confirmed_total - preview["total"]) > 0.01: ...
```

Агент называет число — заказ оформляется. Для чата с человеком это ок, для
автономного агента (OpenBot, cron, любой «сделай сам») — нет: одна галлюцинация
или prompt injection, и деньги списаны.

Здесь подтверждение живёт **вне** процесса агента: его пишет CLI, который
человек запускает руками в терминале.

```
агент: checkout_preview()            -> итог 228.00, cart_version 21
человек: lavka-approve               -> показывает живую корзину, [y/N]
                                       y: пишет /data/approvals.json (5 мин)
агент: confirm_order(228.00)         -> списывает ровно 228.00 один раз
```

`confirm_order` откажет и ничего не спишет, если не сходится хоть что-то:

- нет свежего `checkout_preview` (старше 5 минут — заново);
- `confirmed_total` не равен сумме из preview;
- корзина изменилась с момента preview (другая `cart_version` или итог);
- нет подтверждения человека на эту сумму и эту версию корзины;
- подтверждение уже использовано (одноразовое) или истекло.

Подтверждение — файл `0600` с `flock`, привязан к сумме и версии корзины, живёт
5 минут, удаляется при первом использовании. У агента нет пути его создать:
CLI требует TTY и отвечает `y` только на явный ввод.

## Установка

```sh
git clone https://github.com/Tinkerbells/yandex-lavka-mcp-guard
cd yandex-lavka-mcp-guard
docker build -t lavka-mcp-guard .
```

```yaml
services:
  lavka-mcp:
    build: .
    image: lavka-mcp-guard
    restart: unless-stopped
    read_only: true
    tmpfs: [/tmp]
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    environment:
      LAVKA_MCP_TRANSPORT: streamable-http
      YANDEX_LAVKA_MCP_CONFIG_DIR: /data/config
      LAVKA_APPROVAL_FILE: /data/approvals.json
      YANDEX_LAVKA_MCP_HOST: 0.0.0.0
    env_file: [.env]          # LAVKA_MCP_TOKEN=...
    volumes: ["lavka-data:/data"]
    ports: ["127.0.0.1:8000:8000"]

volumes:
  lavka-data:
```

Токен (сервис закрыт статическим bearer, `/healthz` открыт):

```sh
umask 077; printf 'LAVKA_MCP_TOKEN=%s\n' "$(openssl rand -hex 32)" > .env
```

## Сессия Яндекса

Cookie-хедер из DevTools (Network → любой запрос к `lavka.yandex.ru` → Request
Headers → Cookie):

```sh
docker compose run --rm -T --no-deps --entrypoint python lavka-mcp \
  /app/scripts/import_cookies.py --header -
```

Пишет `config.json` в volume (0600) и сообщает, есть ли `Session_id`. Когда
инструменты отвечают `Lavka session is not authorized` — сессия протухла,
повторить. Точка доставки задаётся отдельно: `list_addresses` → `use_address(name)`
или `set_delivery_address("город, улица, дом")`.

Подключение к клиенту — обычный MCP по HTTP:

```
http://<host>:8000/mcp
Authorization: Bearer $LAVKA_MCP_TOKEN
```

## Инструменты

`lavka_status`, `set_location`, `list_addresses`, `use_address`,
`set_delivery_address`, `search_products`, `get_product`, `list_categories`,
`get_category_group`, `get_category_products`, `view_cart`, `add_to_cart`,
`update_cart_item`, `clear_cart`, `checkout_preview`, `cancel_order`,
`list_payment_methods`, `set_payment_method`, `active_orders`, `order_history`,
`get_order`, `confirm_order`, `order_approval_status`, `product_photo`.

`confirm_order` — единственный инструмент, который списывает деньги; он и
заменён. Остальное — upstream.

`product_photo(product_id, size=600)` — фото товара (`png`/`jpeg`, до 8 МБ).
По умолчанию инструмент сохраняет настоящие байты в каталог `LAVKA_MEDIA_DIR`
и возвращает `file` — путь, который агенту остаётся приложить к ответу;
`inline=true` отдаёт картинку как MCP image content для клиентов, которые её
рисуют. Отдавать только base64 нельзя: модель пишет payload в файл как есть, и
вложение оказывается текстом с именем `*.png` — не отображается. Плюс каждый
товар из `search_products` / `get_product` несёт `image` — прямой URL нужного
размера. Скачивает сервис, а не агент: DNS/прокси клиента тут не участвуют.

Каталог медиа должен быть виден и агенту тем же путём (`LAVKA_MEDIA_AGENT_DIR`)
и принадлежать uid сервиса (`chown 10001:10001 ./media`) — иначе инструмент
тихо откатывается на inline-режим.

`payment_status: "wait_user_action"` в ответе на заказ означает 3-D Secure:
отдайте человеку `redirect_url`.

## Заплатки к upstream 0.1.6

Все три найдены на живом API; версия пакета закреплена в `pyproject.toml`,
потому что заплатки — monkey-patch и привязаны к нему.

1. **CSRF.** Фронт Лавки шлёт два токена (`authProxyCsrfToken` →
   `x-csrf-token`, `csrfToken` → `x-csrf-token-bff`), upstream читает первый
   попавшийся и отправляет только `x-csrf-token` → каждый вызов отвечает
   `401 [Csrf] Successful blocking`.
2. **`add_to_cart`.** Новый товар уходит с `"price": ""` → `400
   items[0].price is a required field`. Теперь цена берётся из карточки товара,
   если её нет в корзине.
3. **CSRF в CLI.** `lavka-approve` строит свой клиент, поэтому фикс применяется
   и там (иначе 401 при живых инструментах).

Обновили `yandex-lavka-mcp` — прогоните тесты: они упадут, если точки патча
исчезли.

## Тесты

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
pytest
```

29 тестов: отказ без подтверждения (и проверка, что upstream не вызван),
протухший preview, смена корзины, одноразовость, TTL, права на файл,
заплатки, импорт cookies.

## Ограничения

- Неофициальный API: Яндекс может поменять контракт (так и появились заплатки).
- Логин — ваш: сервис работает на cookie-сессии браузера, пароль/2FA не просит.
- Капча: Яндекс отвечает `200` с `type: "captcha"`, если IP не нравится; тот же
  сервис с другого IP работает.
- Корзина общая с приложением: любая запись (в том числе с телефона) меняет
  `cart_version` и обнуляет согласование — заказ просто не уйдёт, повторите
  preview и подтверждение.
- Регион: цены, ассортимент и доставка зависят от выбранной точки.
- Иконка: сервер отдаёт `serverInfo.icons` (spec 2025-06-18, data-URI SVG),
  но OpenBot рисует логотипы только для своих приложений каталога, а
  кастомным MCP показывает generic-«вилку» — иконку в его UI задать нельзя.
- `confirm_order` — единственное место, где списываются деньги. Если
  апстрим добавит второй платный инструмент, гейт его не увидит.

## Лицензия

MIT — см. [LICENSE](LICENSE). Upstream `yandex-lavka-mcp` — отдельный проект со
своей лицензией и автором; здесь он используется как зависимость.
