# Prices, branding and extensions

[Русский](CUSTOMIZE.ru.md) · [Overview](../README.md)

## Settings

**Standalone.** Open the owner dashboard. In Branding, upload your logo, set contacts and select one of 12 designs. In Prices, set rates and check each rental period. Edit Telegram commands in [src/bot.py](../src/bot.py). Proxy Soxy maintains the hosted storefront and dashboard.

**Embed and API.** Both modes share a service, catalog, ledger and worker. Configure both processes and restart them with the updated environment. Existing orders keep their quoted totals.

| Variable | Example | Effect |
| --- | --- | --- |
| `SOXY_TITLE` | `Northline Proxy` | Name up to 80 characters |
| `SOXY_ACCENT` | `#2676D8` | Widget accent. Quote it in environment files |
| `SOXY_LOGO_URL` | `https://proxy.example.org/brand/logo.png` | PNG, WebP or JPEG. Serve the file on the same HTTPS origin |
| `SOXY_ROTATION` | `1` | [Rotating plans](API.md#rotation) where available. Off by default |
| `SOXY_COUNTRIES` | `RU,NL,DE` | Filter countries for new static purchases. Leave empty to show all countries |
| `SOXY_PRICES` | `{"RU/30":3500,"RU/30+udp":4900}` | Per-IP prices for static proxies in kopecks, including a separate UDP bundle price |
| `SOXY_MARKUP_PURCHASE` | `2000` | 20% markup on static proxies, UDP bundles and rotating plans |
| `SOXY_MARKUP_RENEW` | `1500` | 15% markup on renewal |
| `SOXY_MARKUP_UDP` | `1000` | 10% markup on adding or extending UDP |

All markups default to 20%. An exact fixed price takes precedence. If only a base price is set, the bundle still uses the purchase markup. Totals round up to a kopeck. Below-cost orders are rejected. Show the final price returned by order creation before payment.

Local wholesale limits in kopecks default to 100000 per order (`SOXY_ORDER_LIMIT`), 300000 per customer per day (`SOXY_BUYER_LIMIT`) and 1000000 per store per day (`SOXY_DAILY_LIMIT`). These account for open invoices, pending obligations and issued sales paid today in UTC. Coordinate other uses of the same upstream account separately. Keep each merchant's data isolated.

The rotation catalog only lists plans within all three wholesale caps. With `SOXY_ORDER_LIMIT=100000`, plans costing more than 1,000 ₽ wholesale are hidden. Fixed prices by country and term apply only to static proxies.

## Extend the project

- **Products.** In the [mixed catalog](../examples/catalog.py), pass `Catalog(shop, local_items, local_checkout)`. Return local rows with `sku, title, price_minor, max_count`. The merchant checkout receives the customer ID, SKU, quantity and saved UUID. It checks pricing and availability. Store each UUID with the buyer and selected item before calling. Local products do not trigger proxy purchases.
- **Payments.** Implement `Gateway.issue` and `Gateway.fetch` in the [adapter example](../examples/checkout.py). Bind invoices to merchant accounts and orders in your database. Process notifications on your own backend. Follow the [same receipt rules](EMBED.md) for your wallet and gateway.
- **Pricing.** Supply a Python function `policy(selection, cost_minor, suggested_minor)` to `Store(..., pricing=policy)`. Return the final integer number of kopecks. The policy runs on catalog unit prices and final orders. To deploy custom code, set the policy in `soxy_store/server.py` and rebuild your package.
- **UI.** Edit the [widget](../soxy_store/static/) and reinstall the package, or build against the [API](API.md). Derive identity from your trusted login. Never put the merchant token in the browser.

## Structure

`src/` handles Telegram and the hosted store. `soxy_store/server.py` separates buyer and merchant capabilities. `store.py` holds pricing, orders, receipt validation, recovery and delivery. `provider.py` connects to Proxy Soxy. `client.py` connects your backend to the store. They share `transport.py` with separate response policies. The package excludes the private hosted backend, credentials and upstream infrastructure.
