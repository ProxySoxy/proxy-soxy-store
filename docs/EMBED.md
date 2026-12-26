# Proxy Soxy Reseller · Embedded storefront

[Русский](EMBED.ru.md) · [Project](../README.md) · [Store API](API.md) · [Pricing and branding](CUSTOMIZE.md) · [v2.2.0](https://github.com/ProxySoxy/proxy-soxy-store/releases/tag/v2.2.0)

<img align="right" src="widget.png" width="270" alt="Storefront with country, rental period, quantity and UDP controls">

Add a proxy store to an existing website or Telegram bot. Your application signs in the customer, takes payment and handles support. The storefront displays retail prices, offers static HTTP and SOCKS5 proxies with optional UDP, and shows orders, renewals and access details. Available terms come from the live catalog.

| Your project | Start here |
| --- | --- |
| Website | [Flask routes and payment dialog](../examples/website.py) |
| Telegram bot | [aiogram 3 router](../examples/telegram_bot.py) |
| Customer balance | [Atomic debit and payment queue](../examples/wallet.py) |
| Hosted payment page | [Invoice and provider verification](../examples/checkout.py) |
| Custom interface | [HTTP and Python SDK](API.md) |

<br clear="all">

## Prepare the service

Follow **step 1** of the [Store API guide](API.md) for the Proxy Soxy key, installation, database and two supervised processes. For this integration **leave the widget enabled**. The store runs on your host, alongside your application or on a separate server. The bot token stays with your existing bot.

| Setting | Example | When to set it |
| --- | --- | --- |
| `SOXY_WIDGET` | `1` | Enabled by default. Setting `0` disables the widget and buyer sessions. |
| `SOXY_ROTATION` | `1` | Enable on both API and worker to sell eligible [rotating plans](API.md#rotation). Off by default. |
| `SOXY_PUBLIC_URL` | `https://proxy.example.org` | HTTPS origin serving the widget and Store API |
| `SOXY_TITLE` | `My Proxy Shop` | Name shown to customers |
| `SOXY_EMBED_ORIGINS` | `https://shop.example.org` | Exact website origins, separated by commas. Omit for a direct Telegram launch. |
| `SOXY_CHECKOUT_ORIGINS` | `https://pay.example.org` | HTTPS origins of your hosted checkout pages, if used |

Use origins without paths or trailing slashes. Check that the reverse proxy serves `/widget/`, `/widget/embed.js` and `/v1/` on the same origin. Allow the widget origin in the parent site's script and frame policies. Confirm that `shop.account()["worker_ready"]` is true before opening checkout.

### Check rotating plans

First request `GET /v1/rotation/catalog`. If it returns plans, open a fresh widget session. The catalog shows the available packages with retail prices. Buyers pay through your existing checkout or balance. After delivery they can see remaining traffic or unlimited plan expiry and change country where allowed. Rotation countries are independent of the static country filter. If some plans are missing, check the [spending caps](CUSTOMIZE.md).

## Add it to a website

From the [v2.2.0 source](https://github.com/ProxySoxy/proxy-soxy-store/tree/v2.2.0/examples), copy the example modules you use into your application. Install the SDK in your application's virtual environment from the project root with `python -m pip install .`. The Flask example expects an existing login and a stable `session["user_id"]`.

```python
import os
from soxy_store import Client
from examples.website import attach

shop = Client(os.environ["SOXY_PUBLIC_URL"], os.environ["SOXY_STORE_TOKEN"], timeout=60)


def add_store(app, wallet):
    attach(app, shop, wallet, website_origin="https://shop.example.org",
           store_origin=os.environ["SOXY_PUBLIC_URL"])
```

Call `add_store(app, wallet)` during application setup. The example uses these routes.

- `GET /store` opens a buyer session for the logged-in user and displays the widget.
- `POST /store/pay` checks the origin, CSRF token, order ownership, amount and worker readiness before calling your wallet. Wire it to your actual ledger before taking orders.

### Use another framework

Your backend creates the session with `shop.session(buyer_id, origin="https://shop.example.org", language="en")`. Valid languages are `en` and `ru`. Derive the buyer ID from your authenticated account. Return the temporary URL only to that customer with `Cache-Control: private, no-store`.

```html
<div id="shop"></div>
<script src="https://proxy.example.org/widget/embed.js"></script>
```

```js
function showShop(session, confirmCheckout) {
  return ProxySoxy.mount({
    target: "#shop",
    url: session.url,
    onCheckout({ order_id, amount_minor, currency }) {
      confirmCheckout({ order_id, amount_minor, currency })
    }
  })
}
```

Supply your own confirmation dialog as `confirmCheckout`. The event requests checkout. Your backend must read the authoritative order and verify the payment separately. Call `destroy()` on the returned object before leaving the page or changing users.

**Treat session URLs like credentials.** Anyone with a valid URL can access that buyer's orders and proxy credentials for 15 minutes. Keep it out of analytics, session recordings and logs. Request a fresh link on expiry.

## Add it to an existing Telegram bot

Install the integration dependency with `python -m pip install '.[telegram]'` from the project root in the bot's environment. Copy [telegram_bot.py](../examples/telegram_bot.py) into your application and include the router before any catch-all handler.

```python
import os
from soxy_store import Client
from examples.telegram_bot import router


def add_store(dp, billing):
    shop = Client(os.environ["SOXY_PUBLIC_URL"], os.environ["SOXY_STORE_TOKEN"], timeout=60)
    dp.include_router(router(shop, billing))
```

Call `add_store(dp, billing)` once. Keep your existing polling process or webhook. In private chat, `/proxy` opens a Web App button. After selecting a service the customer returns to the chat and taps **К оплате** or sends `/proxy_pay`. They confirm the amount before any balance debit.

The router creates a session with an empty origin. The examples use `tg_` for Telegram customers and `web_` for website customers. Only merge accounts after verifying they belong to the same person. Use payment methods appropriate for the product and sales channel.

## Connect payments

Choose one payment method per order and keep the binding in your database.

- **Existing balance.** Implement `wallet.debit` for Flask or async `billing.debit_once` for aiogram. The [SQLite example](../examples/wallet.py) supports both and uses your merchant ledger. It does not fund accounts. Save the debit and the task to submit its receipt together. Schedule `wallet.flush(shop)` every few seconds and after a restart. Follow up on failures.
- **Your gateway.** Adapt [checkout.py](../examples/checkout.py) to your provider. Call `prepare` from your authenticated checkout route. Store a unique invoice binding. Authenticate the provider callback and call `verified_event` after server-side checks. Disable balance checkout for that order.

The worker handles procurement after a verified receipt. Follow [payment and recovery steps](API.md) for timeouts, reviews and refunds. Only `issued` confirms delivery.

## Verify the integration

Run `python -m unittest discover -s tests -p test_store.py` from the repository with the server dependencies installed. The tests use a temporary database and simulated payments. For a live read-only check, sign in, open the storefront and check the catalog. Stop before payment confirmation.

| Symptom | Check |
| --- | --- |
| `/widget/` returns 404 | Verify `SOXY_WIDGET` and reverse proxy routes. |
| `origin_denied` | Compare the exact site or payment origin with the corresponding allowlist. |
| Session expired | Create a new session for the same verified customer. |
| No order can be created | Check the worker, wholesale balance, current limits and available products. |
