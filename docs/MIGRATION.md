# Upgrades and migration

[Русский](MIGRATION.ru.md) · [Overview](../README.md)

[Proxy Soxy Reseller](https://github.com/ProxySoxy/proxy-soxy-store) retains the Telegram entry point, HTTP `/v1`, `from soxy_store import Client`, the `soxy-store` command and the `proxy-soxy-embed` distribution name. Version 2.2.0 speaks the original API protocol.

## Upgrade a Telegram shop from 1.x, 2.0.0 or 2.1.0

1. Keep the old directory and archive. Prepare the new [client.zip and SHA256SUMS](https://github.com/ProxySoxy/proxy-soxy-store/releases/tag/v2.2.0) in a separate directory. SHA256SUMS still covers just the client. Verify with `sha256sum -c SHA256SUMS`, extract and install dependencies per the [guide](STANDALONE.md).
2. Stop the old process. Back up `.reseller/`, `.env` and panel settings privately. Retain the same profile, file permissions, owner and token for the new installation. Run one instance per bot. Keep its saved registration.
3. Start `python main.py`. Check `/start`, store, dashboard, order history and `/update`. For rollback use the old code with the **current** profile. Restoring stale offsets may cause Telegram events to be handled again.

The owner chooses a mode in **Updates** or via `/update`. **Stable** installs compatible updates in the same major version, **Patch** stays on the same major and minor, **Notify** asks you to install and **Manual** leaves checks to you. You can change your choice later. Until you confirm, the client stays on its current code.

On a signed installation the bot checks the platform cache every 5 to 15 minutes in background modes. Distribution is gradual. The client verifies the Sigstore signature from this project’s GitHub Actions workflow locally, version, compatibility and archive contents, finishes work in progress and tries the update. A failed start brings back the previous code with the current profile. If the update service is offline, the store keeps running. Modified installations, unsigned source builds and restricted hosts require a manual upgrade. The API, SDK and embedded checkout stay on the versions you deploy.

## Move from proxy-soxy-embed 1.0.0 or store service 2.0.0

1. Preserve the old directory, environment and credentials. Download the new release from the main repository into a fresh directory. Leave both repositories' history intact. Embed runs independently of the Telegram client.
2. Pause new invoices. Allow pending payments to finish. Keep the gateway's receipt queue and unresolved payments. Arrange durable callback redelivery during the maintenance window.
3. Stop the web service and worker. Take a protected snapshot with the SQLite backup API. Keep the same **absolute** `SOXY_DATABASE` path and original database, owner, tokens, buyer IDs, limits and receipt identifiers. An empty database loses prior order associations. Ledger schema version 1 stays in place.
4. Install `python -m pip install '.[server]'` in the new environment. Use `SOXY_WIDGET=1` for customer links. With `SOXY_WIDGET=0` only the server API remains accessible, and past orders persist.
5. Run `soxy-store check`. Start `soxy-store worker` and `soxy-store serve` as separate processes. Check `worker_ready` in the SDK, read a known order, verify delivery and review the queue before reopening payments.

**Rotation in Embed and API.** Upgrade the API, worker and SDK to 2.2.0. New rotation orders default to off. [Enable them separately](API.md#rotation) if your key has eligible plans. To stop new rotation orders, set `SOXY_ROTATION=0` on both processes and restart them. Keep a compatible worker for paid orders and a compatible API for existing access. Embed and API versions 1.0.0 and 2.0.0 cannot service rotating plans.

If all orders are compatible with the previous version, stop both processes to roll back and run the previous environment with the current ledger. Review prices and branding before resuming checkout. Reconcile all later transactions before restoring any stale backup. Keep Docker volumes intact during upgrades. Never run `docker compose down -v` on a live installation.

## Verify the source

Use a fresh Python 3.12 virtual environment. Tests run with temporary databases, local HTTP and simulated services.

```bash
python -m pip install -r requirements.txt '.[server,telegram]' playwright openapi-spec-validator
python -m playwright install chromium webkit
python -m unittest discover -s tests -p 'test_*.py'
python tests/browser_widget.py
PW_BROWSER=webkit python tests/browser_widget.py
openapi-spec-validator soxy_store/openapi.yaml
```

The HTTP example requires Bash, curl and jq. Check your gateway separately in its provider sandbox. Avoid live charges when testing an installation.
