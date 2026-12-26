# Proxy Soxy Reseller

**English** · [Русский](README.ru.md) · [Download v2.2.0](https://github.com/ProxySoxy/proxy-soxy-store/releases/tag/v2.2.0) · [MIT](LICENSE)

Start a branded proxy shop or add proxy sales to an existing app. Customers pay your business. You set the retail prices. Proxy Soxy charges the wholesale cost to your approved account.

## Choose a starting point

| I want to… | What's included | Guide |
| --- | --- | --- |
| **Launch a Telegram store** | Ready-to-run bot, hosted storefront, 12 designs, owner dashboard, payments and delivery | [Standalone](docs/STANDALONE.md) · [client.zip](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/client.zip) |
| **Sell in an existing app** | Responsive storefront for a website or bot. Keep your login, payments and customer balances | [Embed](docs/EMBED.md) · [embed.zip](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/embed.zip) |
| **Build with the API and SDK** | Run the order service without a storefront. Use HTTP from any language or the Python SDK | [API / SDK](docs/API.md) · [OpenAPI](soxy_store/openapi.yaml) · [Python](https://github.com/ProxySoxy/proxy-soxy-store/releases/download/v2.2.0/proxy_soxy_embed-2.2.0-py3-none-any.whl) |

<p align="center">
  <img src="docs/screens/catalog-en.png" width="30%" alt="Static proxy and UDP">
  <img src="docs/screens/rotation-en.png" width="30%" alt="Rotating plans">
  <img src="docs/screens/design-en.png" width="30%" alt="Store branding">
</p>

## Run your Telegram shop

1. Create a bot with [@BotFather](https://t.me/BotFather). Download [client.zip](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/client.zip) and its [checksum](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/SHA256SUMS).
2. Use Python 3.12 on your hosting panel or VPS. Extract the archive, install `requirements.txt` and start `python main.py`. Enter the token at the private prompt.
3. Claim ownership using the private link in `.reseller/activate.txt`. Connect [your Proxy Soxy account](https://t.me/ProxySoxyBot/proxies?startapp=stores) in the dashboard. Set your spending limits, logo, catalog, prices and payment methods.

[Owner's guide](docs/STANDALONE.md) · [BHost and other hosting panels](docs/HOSTING.md) · [Screenshots](docs/screens)

## Sell in an existing app

<img src="docs/widget.png" align="right" width="218" alt="Embeddable country, duration and UDP selector">

Run the service on your domain. Keep your Telegram updates, website accounts, local products and checkout. Send each signed-in customer a temporary [widget session](docs/EMBED.md) or build your own interface using the [API](docs/API.md).

- [Flask website](examples/website.py) · [aiogram 3 router](examples/telegram_bot.py)
- [Customer wallet](examples/wallet.py) · [Payment provider adapter](examples/checkout.py)
- [Mixed catalog](examples/catalog.py) · [Prices and branding](docs/CUSTOMIZE.md)
- [Python SDK](examples/sdk_order.py) · [HTTP requests](examples/http.sh)

The store service and worker share a ledger. Only the merchant backend can report a verified payment. The worker keeps the operation ID and reuses the original request key after a network failure.

<br clear="all">

## Capabilities

| Feature | Standalone | Embed and API |
| --- | --- | --- |
| Static HTTP and SOCKS5, renewal, UDP | Yes | Yes |
| Rotating plans | Subject to catalog | [Opt in](docs/API.md#rotation) if your key has eligible plans |
| Storefront hosting | Proxy Soxy | Your server or app |
| Payments | Eligible methods in the dashboard | Your wallet or payment provider through an adapter |
| Telegram bot | Required | Optional |

Embed and API require a standard Proxy Soxy key, a Russian account with a RUB balance and separate spending consent. A quote expires and does not reserve inventory. Review late payments or uncertain outcomes. Reporting a verified payment can trigger a real purchase.

## Deployment and updates

Owners manage Sigstore-signed Telegram client updates in Updates. Keep the current profile and replace code once by hand when upgrading from 1.x, 2.0.0 or 2.1.0.

[Docker Compose](docs/DOCKER.md) · [Upgrades and migration](docs/MIGRATION.md) · [Architecture and extensions](docs/CUSTOMIZE.md) · [Community](https://t.me/ProxySoxyAPI)

The open components are licensed under MIT. Modify the code, brand your UI and host it on your own domain. Proxy Soxy provides the proxy network, wholesale fulfillment and hosted store platform.
