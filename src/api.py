"""Small fixed-destination HTTPS client. No redirect, proxy or plugin support."""

import http.client
import json
import re
import ssl
from dataclasses import dataclass, field

from .config import Config, SetupError

PLATFORM = "reseller.soxydata.com"
STOREFRONT = "app.psnode.me"
TELEGRAM = "api.telegram.org"


class RemoteError(Exception):
    def __init__(self, service, status=0, retry=0, *, revoked=False, missing=False):
        self.service = service
        self.status = status
        self.retry = retry
        self.revoked = revoked
        self.missing = missing
        super().__init__(f"{service}: HTTP {status}" if status else f"{service}: нет ответа")


def request(host, path, body=None, *, key=None, timeout=7):
    service = "Telegram" if host == TELEGRAM else "Proxy Soxy"
    headers = {"Accept": "application/json", "Content-Type": "application/json"}
    if key is not None:
        headers["Authorization"] = "Bearer " + key
    raw = None if body is None else json.dumps(body).encode()
    # Keep certificate and host checks enabled without inheriting SSLKEYLOGFILE.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    client = http.client.HTTPSConnection(host, timeout=timeout, context=context)
    try:
        client.request("GET" if raw is None else "POST", path, raw, headers)
        res = client.getresponse()
        if host == PLATFORM and path == "/v1/updates" and body.get("kind") == "archive" and res.status == 200:
            from .release import MAX_ARCHIVE
            data = res.read(MAX_ARCHIVE + 1)
            if len(data) > MAX_ARCHIVE or res.getheader("Content-Type") != "application/zip":
                raise RemoteError(service)
            return data
        data = res.read(2_000_001)
        if res.status != 200:
            wait = res.getheader("Retry-After", "")
            if res.status == 429 and host == TELEGRAM:
                try:
                    wait = str(json.loads(data)["parameters"]["retry_after"])
                except (KeyError, ValueError, TypeError):
                    pass
            retry = min(int(wait), 3600) if re.fullmatch("[0-9]{1,6}", wait) else 0
            revoked = missing = False
            if host == PLATFORM and res.status in (403, 404) and len(data) <= 4096:
                try:
                    error = json.loads(data)
                    revoked = res.status == 403 and error == {"error": "revoked"}
                    missing = res.status == 404 and error == {"error": "not_found"}
                except (ValueError, RecursionError):
                    pass
            raise RemoteError(service, res.status, retry, revoked=revoked, missing=missing)
        if len(data) > 2_000_000:
            raise RemoteError(service)
        result = json.loads(data)
        if not isinstance(result, dict):
            raise RemoteError(service)
        return result
    except (http.client.HTTPException, OSError, ValueError, RecursionError):
        raise RemoteError(service) from None
    finally:
        client.close()


def contact(value):
    if isinstance(value, str) and re.fullmatch(r"https://t\.me/[A-Za-z0-9_]{3,32}", value):
        return value
    return ""


def copy_text(value, limit):
    """Plain text only. Keep explicit line breaks but reject invisible controls and links."""
    if not isinstance(value, str) or len(value) > limit:
        return ""
    if not all(c.isprintable() or c in "\n\u200d" for c in value):
        return ""
    if re.search(r"(?i)://|(?:^|\s)@|(?:[\w-]+\.)+[a-z]{2,}\b", value):
        return ""
    return value.strip()


@dataclass(frozen=True)
class Shop:
    store: str
    active: bool
    verified: bool
    name: str
    support: str
    pair: str = field(default="", repr=False)
    channel: str = ""
    welcome: str = ""
    description: str = ""
    update_check: bool = False

    def url(self, management=False):
        if management:
            return f"https://{PLATFORM}/s/{self.store}/owner"
        return f"https://{STOREFRONT}/s/{self.store}"


class Telegram:
    def __init__(self, config: Config):
        self.config = config

    def telegram(self, method, params, timeout=7):
        response = request(TELEGRAM, f"/bot{self.config.token}/{method}", params, timeout=timeout)
        if response.get("ok") is not True or "result" not in response:
            raise RemoteError("Telegram")
        return response["result"]

    def identify(self):
        me = self.telegram("getMe", {})
        if (not isinstance(me, dict) or me.get("is_bot") is not True
                or str(me.get("id")) != self.config.token.partition(":")[0]
                or not re.fullmatch("[A-Za-z0-9_]{3,32}", me.get("username") or "")):
            raise SetupError("Telegram не подтвердил бота. Проверьте токен.")
        hook = self.telegram("getWebhookInfo", {})
        if not isinstance(hook, dict) or hook.get("url") != "":
            raise SetupError("У бота подключён webhook. Выберите отдельного бота или отключите webhook.")
        return me["username"]

    def poll(self, offset, *, setup=False):
        result = self.telegram("getUpdates", {
            "offset": offset, "timeout": 2 if setup else 20, "limit": 20,
            "allowed_updates": ["message", "callback_query"] if setup else ["message", "pre_checkout_query", "callback_query"],
        }, timeout=6 if setup else 28)
        if not isinstance(result, list):
            raise RemoteError("Telegram")
        return result


class API(Telegram):
    def __init__(self, config: Config, key: str):
        super().__init__(config)
        self.key = key

    def install(self, username):
        info = request(PLATFORM, "/v1/install", {
            "bot_id": int(self.config.token.partition(":")[0]), "username": username,
            "owner_id": self.config.owner, "source": self.config.source,
        }, key=self.key)
        store, status = info.get("store"), info.get("status")
        verified = info.get("verified", False)
        if (not isinstance(store, str) or not re.fullmatch("[a-f0-9]{32}", store)
                or status not in ("pending", "active") or type(verified) is not bool
                or (status == "active" and "verified" in info and not verified)):
            raise RemoteError("Proxy Soxy")
        name = copy_text(info.get("name"), 70)
        title = name if name and "\n" not in name else username
        pair = info.get("pair", "")
        if not isinstance(pair, str) or not re.fullmatch("[a-f0-9]{32}", pair):
            pair = ""
        return Shop(store, status == "active" and verified, verified, title, contact(info.get("support")), pair,
                    channel=contact(info.get("channel")), welcome=copy_text(info.get("welcome"), 512),
                    description=copy_text(info.get("description"), 512),
                    update_check=info.get("update_check") is True)

    def updates(self, payload):
        return request(PLATFORM, "/v1/updates", payload, key=self.key, timeout=12)

    def fix_owner(self, previous, store, username):
        """Correct a draft with the same installation credential, never a verified store."""
        bot = int(self.config.token.partition(":")[0])
        try:
            result = request(PLATFORM, "/v1/install/owner", {
                "bot_id": bot, "previous_owner_id": previous,
                "owner_id": self.config.owner, "store": store,
            }, key=self.key)
        except RemoteError as error:
            if not store and error.missing:
                # The first registration was never recorded. Use the same key.
                shop = self.install(username)
                if not shop.verified and not shop.active and not shop.pair:
                    return shop.store
            if error.status in (403, 404, 409):
                raise SetupError("OWNER_ID не изменён. Проверьте прежнюю установку. "
                                 "У подтверждённого магазина сменить владельца нельзя.") from None
            raise
        slug = result.get("store")
        if (result.get("ok") is not True or result.get("verified") is not False
                or type(result.get("bot_id")) is not int or result["bot_id"] != bot
                or type(result.get("owner_id")) is not int or result["owner_id"] != self.config.owner
                or not isinstance(slug, str) or not re.fullmatch("[a-f0-9]{32}", slug)
                or (store and store != slug)):
            raise SetupError("Нет подтверждения изменения OWNER_ID. Сохраните каталог .reseller.")
        return slug

    def pair(self, grant):
        # Only the owner's one-time confirmation may reach this method.
        if not isinstance(grant, str) or not re.fullmatch("[a-f0-9]{32}", grant):
            raise RemoteError("Proxy Soxy")
        result = request(PLATFORM, "/v1/pair", {"pair": grant, "token": self.config.token},
                         key=self.key, timeout=16)
        return result.get("ok") is True

    def precheckout(self, query_id, buyer, amount, payload):
        answer = request(PLATFORM, "/v1/precheckout", {
            "query_id": query_id, "buyer_id": buyer, "currency": "XTR", "amount": amount, "payload": payload,
        }, key=self.key, timeout=3)
        return answer.get("ok") is True

    def notifications(self):
        result = request(PLATFORM, "/v1/notifications", key=self.key)
        if not isinstance(result.get("items"), list):
            raise RemoteError("Proxy Soxy")
        return result["items"]

    def ack(self, event_id):
        result = request(PLATFORM, "/v1/notifications/ack", {"id": event_id}, key=self.key)
        if result.get("ok") is not True:
            raise RemoteError("Proxy Soxy")
