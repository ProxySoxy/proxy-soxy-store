# Proxy Soxy Reseller with Docker Compose

[Русский](DOCKER.ru.md) · [Store setup](../README.md)

Use the full v2.2.0 source directory with Docker Engine and Compose v2 on Linux. Run the commands from the directory containing `compose.yaml`. Choose the mode that matches your business.

| Use case | Compose profile | Persistent local volume |
| --- | --- | --- |
| New Telegram bot | `standalone` starts `bot` | `bot_state` at `/app/.reseller` |
| Existing bot or website | `store` starts `api` and `worker` | `ledger` at `/var/lib/soxy-store` |
| API only | `store` with `SOXY_WIDGET=0` | The same `ledger` |

Keep one Compose project name per installation. Changing directories can change the default project name and attach empty volumes. If you already run this store, read [Updates and recovery](#updates-and-recovery) first.

## New Telegram bot

Create a dedicated bot in [BotFather](https://t.me/BotFather). In a private, unrecorded terminal run the following commands.

```sh
docker compose run --rm --build setup
docker compose --profile standalone up -d --build
docker compose exec bot cat /app/.reseller/activate.txt
```

1. At the hidden prompt enter only the BotFather token. The one-time setup runs offline and saves it in the private bot volume. Use a fresh project without a pre-existing `BOT_TOKEN` or `OWNER_ID` in the environment or Compose `.env`. Those settings override saved input.
2. Wait for the bot to start before the last command. Open the private link from your own Telegram account within ten minutes. Check the bot name and tap **Start → Confirm ownership → Manage store**. Keep the link private. The file disappears after use.
3. Continue in the [owner dashboard](STANDALONE.md#connect-your-store). Configure the store and authorize purchases there. The bot runs `python main.py` and needs outbound HTTPS only. Keep one process per bot.

**Hosting panel.** If the host supplies `BOT_TOKEN` as a private environment variable, skip `setup`. Set `INSTALL_SOURCE=bhost` only for BHost installs. You may set your numeric `OWNER_ID` before first registration if you cannot open the private activation file. In that case use `/start` from that account. For Python hosting without Docker, follow the [hosting guide](HOSTING.md).

## Existing bot, website or API

Run one worker and the API on the same host with the same local SQLite volume. The worker completes orders after your server verifies payment. This profile needs a Proxy Soxy API key and a separate store secret.

**Create a private configuration once.** These commands use OpenSSL and refuse to overwrite an existing file. Run them with shell tracing off.

```sh
umask 077
mkdir -p "$HOME/.config/proxy-soxy"
STORE_ENV="$HOME/.config/proxy-soxy/store.env"
( set -C; key=$(openssl rand -hex 32) && printf 'SOXY_STORE_TOKEN=%s\n' "$key" > "$STORE_ENV" )
```

In a private editor append the following settings. Fill in the API key and replace the example domains. Keep the file outside the repository with mode `0600`. Keep both secrets on the server. Docker administrators can inspect container environments.

```dotenv
SOXY_API_KEY=
SOXY_PUBLIC_URL=https://store.example.com
SOXY_TITLE=Northline Proxy
SOXY_WIDGET=1
SOXY_ROTATION=0
SOXY_EMBED_ORIGINS=https://www.example.com
SOXY_CHECKOUT_ORIGINS=https://pay.example.com
```

- To sell rotating proxies, set `SOXY_ROTATION=1` in the same file. Recreate both `api` and `worker` as shown below and check the [available plans](API.md#rotation). During [rollback](MIGRATION.md) retain a compatible version for existing orders.
- Use a dedicated HTTPS origin for `SOXY_PUBLIC_URL`. Configure your trusted reverse proxy on the same host to forward requests to `http://127.0.0.1:8765`, preserving paths and the `Authorization` and `Idempotency-Key` headers. Keep port 8765 private. Exclude credentials, session links, query strings and bodies from logs.
- Allow only exact trusted HTTPS origins, separated by commas, without paths or trailing slashes. Leave unused origin lists empty. For a server integration without the widget set `SOXY_WIDGET=0`.
- Check your settings before launch. The default markups are 2,000 basis points (20%). Spending limits are in kopecks, with defaults of 100,000 per order, 300,000 per buyer per day and 1,000,000 per store per day. Override them through the corresponding `SOXY_MARKUP_*` and `SOXY_*_LIMIT` variables in [compose.yaml](../compose.yaml).

You can also set `SOXY_ACCENT='#3478FF'`, `SOXY_LOGO_URL=https://store.example.com/logo.png`, `SOXY_COUNTRIES=RU,DE` and `SOXY_PRICES='{"RU/30":3500}'`. These settings default to empty. Host the logo on the same HTTPS origin. The example fixes the retail price of a 30-day Russian proxy at 35 ₽. See [Store API](API.md) for key issuance and spending permissions.

First check the account. The check reads the live catalog and balance and binds the local database to this supplier account. It places no order. Keep the same account for this volume.

```sh
docker compose --env-file "$STORE_ENV" --profile store build
docker compose --env-file "$STORE_ENV" run --rm --no-deps api soxy-store check
```

After a successful check start both processes.

```sh
docker compose --env-file "$STORE_ENV" --profile store up -d --wait
docker compose --env-file "$STORE_ENV" --profile store ps
```

The API runs `soxy-store serve` inside the container. Compose publishes it on the host's loopback interface only. Its health check reads the local API schema. The worker health check reads its last heartbeat from SQLite. Verify the public HTTPS endpoint and check `worker_ready` in `/v1/account` from your backend before accepting payment. Your backend creates buyer sessions and verifies each payment against the original order before reporting settlement. A widget checkout event only requests payment. See the [API specification](../soxy_store/openapi.yaml) and [examples](../examples/).

## Updates and recovery

Pause new checkouts and reconcile pending payments. Stop the selected profile with `docker compose --profile standalone stop` or `docker compose --env-file "$STORE_ENV" --profile store stop`. Back up the entire stopped volume and private settings to encrypted storage. Keep the previous source and images.

Rebuild and start the same profile with `up -d --build` under the same project name. Check the bot owner, order history and worker status as applicable. To roll back, use the previous compatible source with the current data. Restoring an older ledger can lose payments or replay events. Never run `down -v` or remove a volume during an update.

If migrating from an existing process, stop it before copying data. Move the entire `.reseller/` directory or the complete SQLite directory, including any WAL files, into the corresponding private volume. The container runs as UID and GID `10001`. Preserve private permissions and supply the original environment settings. Stop if a previously registered bot asks you to claim it again.

## Telegram bot upgrades

The container reports available updates. Code ships in the image. Keep the same Compose project, `bot_state` volume and environment. Stage the verified source separately and retain the old image. Set the original project name with `-p` to reuse its volume. Build before stopping the bot.

```sh
docker compose -p "${COMPOSE_PROJECT_NAME:?}" --profile standalone build bot
docker compose -p "$COMPOSE_PROJECT_NAME" --profile standalone up -d --no-deps bot
```

Check `/update`, the owner and existing orders. For rollback rebuild the previous version with the same volume. Never delete the volume or run two copies.
