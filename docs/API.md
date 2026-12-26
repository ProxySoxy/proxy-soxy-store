# Proxy Soxy Reseller · Store API

[Русский](API.ru.md) · [Project](../README.md) · [OpenAPI 3.1](../soxy_store/openapi.yaml) · [Widget](EMBED.md) · [Pricing](CUSTOMIZE.md)

Use your own interface, account system and checkout. Your backend calls the Store API on your server. It quotes retail prices, tracks each order and supplies credentials after fulfilment. The worker buys the service from your Proxy Soxy RUB account after your backend records a verified payment.

This guide covers static proxies with HTTP and SOCKS5, optional UDP, renewals and UDP extensions. If your key has rotating plans, [enable them separately](#rotation).

## 1. Install the store service

Use a Russian [Proxy Soxy](https://t.me/ProxySoxyBot) account with a RUB balance. In the bot, open **Управление прокси → Помощь → API-ключ → Выпустить ключ**. Store the key securely. Fund the account and enable **Разрешить расходы API…** when ready to authorize purchases. Checking the balance alone does not confirm spending permission.

On Linux, use an unprivileged user and Python 3.11 or newer. Install one instance per store.

```bash
git clone --branch v2.1.0 --depth 1 https://github.com/ProxySoxy/proxy-soxy-store.git
cd proxy-soxy-store
python3 -m venv .venv
. .venv/bin/activate
python -m pip install '.[server]'
```

Configure both processes in your service manager. Keep secrets out of the repository, command arguments, browser and logs.

| Setting | Purpose |
| --- | --- |
| `SOXY_API_KEY` | Owner's Proxy Soxy key. Only the store service and worker need it. |
| `SOXY_STORE_TOKEN` | Separate random secret shared with your backend. Generate once with Python's `secrets.token_urlsafe(32)` and store in a secret manager. |
| `SOXY_PUBLIC_URL` | Store HTTPS origin without `/v1`, for example `https://proxy.example.org`. Required in both modes. |
| `SOXY_DATABASE` | Persistent local path, for example `/var/lib/shop/store.sqlite3`. Both processes must use the same file. |
| `SOXY_WIDGET` | Set to `0` for backend-only access. Leave enabled for the [embedded storefront](EMBED.md). |
| `SOXY_ROTATION` | Set to `1` to accept new rotation orders. Off by default. |
| `SOXY_CHECKOUT_ORIGINS` | Comma-separated HTTPS origins allowed to host payment pages. Leave empty for your own wallet. |

Run `soxy-store check` to verify access to the upstream profile, balance and static catalog. Check rotation separately with `GET /v1/rotation/catalog`. Start two supervised processes under the same configuration.

| Process | Command |
| --- | --- |
| Fulfilment and recovery | `soxy-store worker` |
| HTTP service | `soxy-store serve --port 8765` |

Forward HTTPS to `127.0.0.1:8765`. Preserve `Authorization` and `Idempotency-Key`. Disable caching and logging of headers, query strings and bodies. For API-only deployments restrict access to your backend. The schema is also available at `/openapi.yaml`.

Monitor `GET /v1/account`. After 30 seconds without a worker heartbeat the service stops opening new orders. You can still submit receipts. Check `worker_ready` again before taking money.

## 2. Try the catalog and an unpaid quote

Run the examples from the project root. Provide only `SOXY_PUBLIC_URL` and `SOXY_STORE_TOKEN` to your application. If it runs in a separate Python environment, install the dependency-free SDK with `python -m pip install 'git+https://github.com/ProxySoxy/proxy-soxy-store.git@v2.1.0'`.

| Example | Read-only command |
| --- | --- |
| [Python SDK](../examples/sdk_order.py) | `python -m examples.sdk_order` |
| [Direct HTTP with Bash, curl and jq](../examples/http.sh) | `bash examples/http.sh` |

To create an **unpaid order**, choose an available country, term, quantity and UDP option. Persist a UUID before the first request. The two examples below share one buyer, key and selection, so the second returns the same order. No payment is submitted. The open quote counts against local spending limits until it expires or is cancelled.

```bash
export SOXY_EXAMPLE_BUYER=web_demo
export SOXY_EXAMPLE_KEY="$(python -c 'import uuid; print(uuid.uuid4())')"
python -m examples.sdk_order quote RU 30 1 --udp
bash examples/http.sh quote RU 30 1 --udp
```

Reuse the key and request body after a timeout. Generate a new UUID only for a new purchase intent. Omit `--udp` from both commands for a base proxy.

### Integrate the SDK

```python
import os
from soxy_store import Client

shop = Client(os.environ["SOXY_PUBLIC_URL"], os.environ["SOXY_STORE_TOKEN"], timeout=60)


def quote(buyer_id, saved_uuid, country, days, count, udp=False):
    return shop.create_order(buyer_id, idempotency_key=saved_uuid,
                             country=country, days=days, count=count, udp=udp)
```

Derive `buyer_id` from your authenticated server session. Use a stable identifier and separate namespaces such as `web_` and `tg_`. Do not trust an ID submitted by a browser. In async code call `await asyncio.to_thread(shop.catalog)` or use the same pattern for any SDK method.

| Service | Arguments to `create_order` after buyer and idempotency key |
| --- | --- |
| Buy | `country="RU", days=30, count=1, udp=True` |
| Renew | `kind="renew", proxy_ids=ids, days=30` |
| Add UDP | `kind="udp", proxy_ids=ids` |
| Extend UDP | `kind="udp", proxy_ids=ids, udp_mode="extend"` |

Use IDs from `shop.proxies(buyer_id)["items"]`. Send 1–100 distinct IDs for the same buyer. Display the final `amount_minor` in RUB kopecks, currency and `expires_at` in Unix seconds. A quote does not reserve upstream inventory.

## 3. Confirm payment and deliver

1. Ask the customer to confirm the final price. Read the order again with `shop.order(order_id, buyer_id)`. Require `awaiting_payment`, an unexpired quote, the agreed amount, a ready worker and enough wholesale balance. Lock each order to one payment method in your database.
2. **Customer balance.** Record the unique debit and a durable delivery task in one transaction. See [wallet.py](../examples/wallet.py). Schedule `wallet.flush(shop)` every few seconds and after restarts. Monitor failed deliveries.
3. **Hosted checkout.** Alternatively, implement the provider and persistence interfaces in [checkout.py](../examples/checkout.py). Bind one expiring invoice using `shop.checkout(...)`. Authenticate the webhook, fetch the captured payment from the provider and verify recipient, invoice, order, amount and currency.
4. Only your trusted backend may call `shop.settle(order_id, buyer_id, reference=receipt_id, amount_minor=paid_minor, currency="RUB")`. **This can spend real funds.** Keep the same unique transaction reference across retries, even for late receipts. A browser redirect cannot prove payment.
5. Poll the order. Deliver only after `issued`. Match its `proxy_ids` to `shop.proxies(buyer_id)["items"]`. Keep credentials private. Never pass the complete merchant order, wholesale costs or account response to the buyer.

| State | Action |
| --- | --- |
| `processing` | The payment was recorded. Let the worker complete or reconcile the original operation. |
| `review` | Investigate `issue`. For `unresolved` after connectivity returns, call `shop.recover(order_id, buyer_id)`. |
| `declined` | Verify the outcome and arrange any necessary refund through the original payment system. |
| `expired`, `cancelled` | Stop checkout. Submit any verified late receipt for review. |

A store status does not prove a refund. Keep payment records and never issue a replacement purchase while the original outcome is uncertain.

## HTTP reference

Use `Authorization: Bearer <merchant token>`, JSON objects for POST and a stable `Idempotency-Key` for order creation. Supply `buyer_id` in the GET query or POST body for a specific customer.

| Path under `/v1` | Action |
| --- | --- |
| `GET /account`, `GET /catalog` | Inspect the account and static offers |
| `GET /rotation/catalog` | List rotating plans and retail prices |
| `POST /rotation/{id}/country` | Change the country on an active plan with a separate `Idempotency-Key` |
| `POST /orders`, `GET /orders/{id}` | Create or inspect a quote |
| `GET /orders` | Newest first, 50 per page. Filter by `buyer_id` or `state` and pass `next` as `after`. |
| `POST /orders/{id}/checkout`, `POST /orders/{id}/settle` | Bind an invoice or record payment |
| `POST /orders/{id}/cancel`, `POST /orders/{id}/recover` | Cancel after ruling out payment or reconcile the original operation |
| `GET /proxies` | Read buyer access, remaining traffic or unlimited plan expiry |

The SDK raises `APIError` with `status` and `code`. For 409 inspect the conflict, for 429 wait before retrying. On 5xx or transport failure verify the original result before any further action. Monitor `shop.orders(state="review")`, declined orders and long-running payments.

To test both examples against a temporary local store and simulated inventory, run `python -m unittest discover -s tests -p test_examples.py`. These tests require no live credentials. Install Bash, curl and jq to include the direct HTTP check.

## Rotation

1. Set `SOXY_ROTATION=1` on both the API and worker. Restart both processes. Check spending permission and store limits separately.
2. Read `shop.rotation_catalog()["items"]`. Display only returned plans. Each item includes a `package_id` and retail `price_minor` in RUB kopecks. The 1, 10 and 50 GB packages use `gb-1`, `gb-10` and `gb-50`. The 30-day unlimited plan uses `unlimited-30`. Hide new rotation purchases if the list is empty. Check configuration, key permissions and [limits](CUSTOMIZE.md).
3. Let the buyer select one package. Save the UUID before sending the first request. Use the same `shop` client as above to create an unpaid order.

```python
def rotation_quote(buyer_id, package_id, saved_uuid):
    return shop.create_rotation(buyer_id, package_id, idempotency_key=saved_uuid)
```

For HTTP, send `POST /v1/orders` with an `Idempotency-Key` and `{"buyer_id":"web_demo","kind":"rotation","package_id":"gb-1"}` if that plan is available. Display the order's final `amount_minor`. Follow the same payment verification, delivery and recovery steps. After a timeout, retry the original request with the same UUID.

**Missing a plan?** The rotation catalog hides packages with wholesale cost above any of the three caps. For example, the default `SOXY_ORDER_LIMIT=100000` kopecks hides plans that cost over 1,000 ₽ wholesale. Daily buyer and store caps also apply. Creating an order rechecks available funds and current obligations.

### Country selection

After delivery, look in `shop.proxies(buyer_id)["items"]` for `kind == "rotation"` and the `id` from the order's `proxy_ids`. If `status == "unavailable"`, refresh later. Show `remaining_bytes` for metered plans or `expires_at` in Unix seconds for unlimited plans. Active plans include `http` and `socks5` credentials.

For buyers with both product types, `GET /v1/proxies` can return a partial result. If `"static_unavailable": true`, display the available rotating plans, indicate that static details are temporarily unavailable and refresh later. Keep existing delivery records.

If both `active` and `editable` are true, offer the countries in `countries` and automatic selection. Save the previous country and a new UUID for this change before the first attempt.

```python
def change_country(buyer_id, row, choice, change_uuid):
    return shop.set_country(buyer_id, row["id"], row["country"], choice,
                            idempotency_key=change_uuid)
```

For `POST /v1/rotation/{id}/country`, send `buyer_id`, the current `expected_country` and the desired `country`. Automatic selection uses JSON `null` or Python `None`. Refresh the access record on conflict. Static renewals and UDP do not apply to rotating plans.
