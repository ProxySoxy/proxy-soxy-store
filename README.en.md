# Proxy Soxy Reseller — Open Source Proxy Store

[English](README.md) · [Русский](README.ru.md)

Run a Telegram proxy store under your own brand. Choose which proxies to sell, set your prices and connect your payment methods. Customers can buy and renew proxies in your bot.

You host the MIT-licensed Python bot. Proxy Soxy hosts the storefront and seller dashboard, processes orders and delivers proxies. To start selling, link a Proxy Soxy account and fund its balance. Customers pay you, and Proxy Soxy deducts the wholesale cost of each purchase from your balance.

**[Download the latest client](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest/download/client.zip)** · **[Run on your server](#quick-start)** · **[Add to a hosting panel](docs/HOSTING.md)**

<p align="center">
  <a href="docs/screens/rotation-en.png"><img src="docs/screens/rotation-en.png" width="32%" alt="Choosing a 10 GB rotating plan in the Orbit layout"></a>
  <a href="docs/screens/catalog-en.png"><img src="docs/screens/catalog-en.png" width="32%" alt="Static proxy with an optional UDP add-on priced separately"></a>
  <a href="docs/screens/design-en.png"><img src="docs/screens/design-en.png" width="32%" alt="The store owner can pick one of twelve layouts"></a>
</p>

<p align="center"><sub>Rotating plans · Static proxies with UDP · Seller dashboard<br>Sample store, customer and prices. Select a screen to enlarge it.</sub></p>

## Inside your store

| You control | What that looks like |
| --- | --- |
| Branding | Pick one of 12 layouts. Upload a logo and set colors, welcome text and support contacts. |
| Products | Enable individual plans, choose locations from the catalog and offer static or rotating proxies. Customers can select HTTP or SOCKS5, copy credentials and export TXT files. |
| Pricing | Set a markup or a fixed unit price. Price renewals and UDP separately. Customers can add UDP to eligible static proxies at checkout or later. |
| Payments | Use Telegram Stars or connect an eligible payment provider in **Payments**. The store shows methods available for the channel and order. Provider approval and fees vary. |
| Spending | Limit purchases per order, per customer and per day. Review orders, payments, costs and refunds in the dashboard. |

If a plan costs you ₽100 and you set a 20% markup, the retail price is ₽120. The difference is ₽20 before payment fees, discounts and other expenses. The client is free to use. Hosting, proxy purchases and payment processing can cost money.

<a id="self-hosting"></a>
<a id="самостоятельная-установка"></a>

## Quick start

Create a dedicated bot with `/newbot` in [@BotFather](https://t.me/BotFather). Keep its token private. Use a regular user on a Linux server with Python 3.12, venv, pip, curl and sha256sum. You need a private writable directory and outbound HTTPS. No incoming port is required.

The following commands install [v1.0.1](https://github.com/ProxySoxy/proxy-soxy-store/releases/tag/v1.0.1) in a new directory. Stop if the checksum fails.

```sh
set -eu
umask 077
mkdir proxy-soxy-store
cd proxy-soxy-store
base=https://github.com/ProxySoxy/proxy-soxy-store/releases/download/v1.0.1
curl -fLsS "$base/client.zip" -o client.zip
curl -fLsS "$base/SHA256SUMS" -o SHA256SUMS
sha256sum -c SHA256SUMS
python3.12 -m zipfile -e client.zip .
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python main.py
```

Enter **only the bot token** at the hidden terminal prompt. For unattended startup, use a private `BOT_TOKEN` setting or a `.env` file with mode `0600` beside `main.py`. See [.env.example](.env.example). Never paste your token into a command, chat or support request.

### Confirm ownership

1. Keep the bot running. In your private file manager, open `.reseller/activate.txt` beside `main.py`. On a server, open the file in a second private terminal with session recording disabled.
2. Follow the link on your own Telegram account. Check the bot name, tap **Start → Confirm ownership** and open **Manage store**. The bot saves your owner ID automatically.
3. Return with `/start` whenever you like. One bot serves both roles. Customers see the store, and the owner also sees the dashboard.

> Treat the link like a password. It works once for up to ten minutes. The file disappears when the bot receives the link. If you miss the confirmation, wait for a fresh file or restart before claiming the bot. A regular `/start` never grants ownership.

### Connect your store

**Starting the bot does not open sales.** Follow the dashboard checklist. You can close it and return later.

1. **Verify the bot.** Choose **Request connection in chat**, then open the same bot. Within 150 seconds, check its username and tap **Send token** only if you initiated the request. Return and tap **Check connection**. This gives Proxy Soxy control of the bot for verification, payments, reconciliation and refunds.
2. **Link Proxy Soxy.** In **Settings**, follow the connection prompt to [@ProxySoxyBot](https://t.me/ProxySoxyBot) with the same Telegram account. Check the store name, services and limits before approving. If asked for a purchase code, enter the fresh code only in your store dashboard. Permission to view prices does not authorize spending.
3. **Choose products and prices.** Enable at least one plan under **Pricing**. A fixed price overrides the markup for that plan across rental periods. Check the result for each period. Under **Branding**, set your support link, store details and policies. Save and preview.
4. **Set up payments.** Choose an available channel under **Payments**. For Stars, set your store rate in rubles per Star. If you only accept web payments, connect and verify that method first and set the Stars rate to zero. Check the customer total and your fees.
5. **Authorize purchases.** Fund the linked account. Under **Settings → Sales and limits**, enter the support contact and three spending limits. Review the permissions in Proxy Soxy, select **Authorize purchases** and save.
6. **Check the storefront.** Send `/start` and tap **Open store**. Review a plan and its price without submitting payment. After a sale the customer finds the order in **Orders** and access details in **My proxies**. Check **Sales** in your dashboard.

## Keeping the bot online

Run one instance per bot. Use a process manager or a panel to restart the client after a reboot. Point it to the directory containing `main.py` and the Python interpreter in your virtual environment. Keep `.reseller/` on persistent private storage. See the [hosting guide](docs/HOSTING.md) for a systemd example and shutdown instructions.

## Client updates

Version 1.0.1 uses manual updates. Send `/update` as the verified owner to see your version and get the [latest release](https://github.com/ProxySoxy/proxy-soxy-store/releases/latest). This build cannot install code automatically.

1. Download `client.zip` and `SHA256SUMS` from the same release. Verify them in a separate directory and keep the previous installer.
2. Stop the old process. Back up `.reseller/`, `.env` if present and your hosting settings to encrypted storage. Keep the newest state intact when replacing the code. Install the new dependencies and start a single copy.
3. Confirm `/start`, the store name and order history. If startup fails, stop it and restore the previous code and dependencies with the latest state. Never overwrite newer event positions. Orders remain on the platform.

When moving servers, stop the old copy before you transfer the private files. If local data is lost, restore the latest matching backup with the original bot. Never start a fresh registration as a workaround for damaged state.

## Data and access

The client stores its installation credential, owner ID and event positions in `.reseller/`. A token entered at the terminal is also saved there. Environment variables take precedence over `.env` and saved input. Local files are private but unencrypted. Restrict access to your operating system user.

Registration sends the bot ID and username, owner ID, installation source and installation credential to Proxy Soxy. **Token sharing requires separate approval.** The platform stores the token encrypted. Order handling uses payment references, buyer IDs, currency and amounts. Notifications use chat IDs, event types, order references and language. Version checks report client, Python and API versions, update mode and recent update results. The client does not forward private chat messages to Proxy Soxy.

## Troubleshooting

| Symptom | Next step |
| --- | --- |
| No activation file | Show hidden files, check write permissions and confirm the process is running. An existing owner needs only `/start`. If the host hides private files, see [Find your Telegram ID](#find-your-telegram-id). |
| Telegram conflict | Stop any other instance and use a bot without a webhook. The client preserves existing webhooks. |
| Token changed | Update the token for the same bot in your panel or `.env` and restart. Approve the replacement in the dashboard. Restarting alone never shares a token. |
| No plans or sales | Reopen the checklist. Check account access, catalog, balance, payment method and spending limits. If the connection request expired, request a new one. |
| A paid order is pending | Check the original order in **Sales** before taking another payment. Customers can send `/paysupport` and quote the order number. |

### Find your Telegram ID

Only if the host cannot display a private activation file, send `/id` to your own running bot in a private chat. Set your own numeric `OWNER_ID` in the panel and restart before registration. The command displays your ID and grants no permissions.

## Developers and hosting providers

Adapt messages, menus and deployment under the [MIT license](LICENSE). The client uses Telegram long polling. Proxy Soxy runs the dashboard, catalog, checkout and fulfillment. The package does not include a standalone server or a general-purpose API for a different website or bot.

For a source installation, clone the [public repository](https://github.com/ProxySoxy/proxy-soxy-store) at tag `v1.0.1`, enter its root and follow Quick start from the virtual environment step. Run `python -m unittest discover -s tests -v` in the source tree. Contributions are welcome via pull request with offline tests and a short description. Keep credentials, private state and customer data out of issues and commits.

[Hosting integration](docs/HOSTING.md) · [Proxy Soxy](https://t.me/ProxySoxyBot) · [Community](https://t.me/ProxySoxyAPI) · [MIT license](LICENSE)
