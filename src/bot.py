"""Private-chat menus and Telegram events. All authority stays on the platform."""

import re
import secrets
from dataclasses import dataclass, replace
from hashlib import sha256
from queue import Full, Queue
from threading import Event, Lock, Thread
from time import monotonic

from . import launcher, updates
from .api import API, RemoteError, Shop
from .config import SetupError, State

COMMANDS = {"/start", "/menu", "/help", "/owner", "/support", "/paysupport", "/terms", "/id"}
NOTICES = {
    "paid": ("✅ Оплата заказа {order} подтверждена. Сообщим, когда он будет готов.",
             "✅ Payment confirmed for order {order}. We'll let you know when it's ready."),
    "renewed": ("✅ Аренда продлена. Новый срок указан в заказе {order}.",
                "✅ Rental extended. See order {order} for the new expiry date."),
    "udp": ("✅ UDP подключён. Срок действия указан в заказе {order}.",
            "✅ UDP is enabled. See order {order} for the expiry date."),
    "expired": ("Срок аренды по заказу {order} истёк. Доступные тарифы есть в магазине.",
                "Your rental for order {order} has expired. Open the store to check available plans."),
    "insufficient_balance": ("На балансе недостаточно средств. Проверьте сумму в магазине.",
                             "Insufficient funds. Check your balance in the store."),
    "promo": ("🎉 Промокод активирован. Подробности доступны в магазине.",
              "🎉 Promo code applied. Open the store for details."),
    "issued": ("✅ Заказ {order} выполнен. Доступы уже в магазине.",
               "✅ Order {order} is ready. Open the store to view your proxies."),
    "refund": ("↩️ Заказ {order}. Возврат подтверждён.", "↩️ Order {order} has been refunded."),
    "credited": ("✅ Средства зачислены на ваш баланс в магазине. Операция {order}.",
                 "✅ Your store balance has been credited. Transaction {order}."),
    "chargeback": ("↩️ Статус зачисления {order} изменился. Проверьте историю операций.",
                   "↩️ The status of credit {order} has changed. Check your transaction history."),
    "review": ("Операция {order} требует сверки. Откройте кабинет владельца.",
               "Transaction {order} needs review. Open your store dashboard."),
    "expiring": ("⏳ Срок аренды по заказу {order} скоро истечёт.",
                 "⏳ Your rental for order {order} is about to expire."),
    "low_balance": ("Закупочный баланс заканчивается. Проверьте остаток в кабинете.",
                    "Your purchasing balance is running low. Check it in the dashboard."),
}


def english(user):
    lang = user.get("language_code", "")
    return bool(lang and not lang.lower().startswith("ru"))


def valid_id(value):
    return type(value) is int and 0 < value < 2**52


def private_sender(message):
    if not isinstance(message, dict):
        return None
    chat, user = message.get("chat"), message.get("from")
    if not isinstance(chat, dict) or not isinstance(user, dict):
        return None
    uid = user.get("id")
    if (chat.get("type") == "private" and valid_id(uid) and valid_id(chat.get("id"))
            and uid == chat["id"] and not user.get("is_bot")
            and not any(k in message for k in ("forward_origin", "forward_from", "sender_chat", "via_bot"))):
        return uid
    return None


def answer_id(telegram, message):
    uid = private_sender(message)
    if uid is not None and message.get("text") == "/id":
        try:
            telegram.telegram("sendMessage", {"chat_id": uid, "parse_mode": "HTML",
                                              "text": f"Telegram ID · <code>{uid}</code>"}, timeout=3)
        except RemoteError as error:
            if error.status not in (400, 403):
                raise


def answer_ids(telegram, offset, stop=None):
    """Reply only to the sender. No ownership, credentials or store access here."""
    for update in telegram.poll(offset, setup=True):
        if stop and stop.is_set():
            break
        answer_id(telegram, update.get("message"))
        offset = max(offset, update["update_id"] + 1)
    return offset


@dataclass(frozen=True, repr=False)
class Confirmation:
    shop: Shop
    message_id: int
    nonce: str
    expires: float


def web_button(label, url):
    return [{"text": label, "web_app": {"url": url}}]


def contacts(shop, en, *, channel=False):
    if not shop.verified:
        return []
    row = []
    if shop.support:
        row.append({"text": "Support" if en else "Поддержка", "url": shop.support})
    if channel and shop.channel and shop.channel != shop.support:
        row.append({"text": "Channel" if en else "Канал", "url": shop.channel})
    return [row] if row else []


def menu(shop, uid, owner, en, command):
    buttons = []
    if shop.verified and (shop.active or uid == owner):
        if uid == owner:
            greeting = ("👋 Open the store to see it as a customer. Manage prices and design in your dashboard."
                        if en else "👋 Посмотрите, как выглядит магазин для покупателей. Цены и оформление можно изменить в кабинете.")
        else:
            greeting = "👋 Welcome!" if en else "👋 Добро пожаловать!"
            if not shop.description:
                greeting += ("\n\nChoose a proxy plan. Your connections and renewals are under My proxies."
                             if en else "\n\nВыберите тариф в каталоге. Доступы и продление — в разделе «Мои прокси».")
        text = shop.welcome or greeting
        if shop.description and shop.description != text:
            text += "\n\n" + shop.description
        buttons.append(web_button("Open store" if en else "Открыть магазин", shop.url()))
    elif shop.verified:
        text = ("New sales are paused. Your orders and proxies are still available."
                if en else "Продажи приостановлены. Ваши заказы и прокси по-прежнему доступны.")
        buttons.append(web_button("My orders and proxies" if en else "Мои заказы и прокси", shop.url()))
    elif uid == owner:
        text = ("Open the dashboard to confirm your store and finish setup."
                if en else "Откройте кабинет, чтобы подтвердить магазин и завершить настройку.")
    else:
        text = "The store is not open yet." if en else "Магазин готовится к открытию."
    if command in {"/help", "/support", "/paysupport"} and shop.verified:
        text = (("Contact the seller with your order number. Telegram support cannot handle store disputes."
                 if en else "Напишите продавцу и укажите номер заказа. Поддержка Telegram не решает споры о покупках.")
                if shop.support else
                ("Open the store for order details and support." if en else "Откройте магазин для связи с продавцом."))
    elif command == "/terms" and shop.active:
        text = ("Review the terms in the store before you pay."
                if en else "Ознакомьтесь с условиями в магазине перед оплатой.")
    elif command == "/id":
        text = f"Telegram ID · {uid}"
    if uid == owner:
        buttons.append(web_button("Manage store" if en else "Кабинет владельца", shop.url(True)))
    buttons.extend(contacts(shop, en, channel=True))
    return f"{shop.name}\n\n{text}", buttons


class Bot:
    def __init__(self, api: API, state: State):
        self.api = api
        self.state = state
        self.owner = api.config.owner
        self.owner_en = False
        self.shop = None
        self.stop = Event()
        self.commands = Queue(maxsize=128)
        self.failure = None
        self.confirmation = None
        self.guard = Lock()
        self.restarting = False
        self.connected = Event()
        self.updater = updates.Updates(self)

    def invalidate_pair(self):
        with self.guard:
            self.confirmation = None
            if self.shop:
                self.shop = replace(self.shop, pair="")

    def refresh(self):
        before = self.shop
        try:
            shop = self.api.install(self.username)
        except RemoteError:
            self.invalidate_pair()
            raise
        previous = self.state.data["store"]
        if previous and shop.store != previous:
            self.invalidate_pair()
            raise SetupError("Установка связана с другим магазином. Проверьте .reseller.")
        if not previous:
            self.state.update(store=shop.store)
        if self.shop is None or shop.active != self.shop.active:
            print("Store open · Магазин открыт." if shop.active else
                  "Send /start to your bot and tap Manage store.\n"
                  "Отправьте /start своему боту и нажмите «Кабинет владельца».", flush=True)
        with self.guard:
            # A pre-pair snapshot must not undo the newer successful confirmation.
            if self.shop is not before and self.shop and self.shop.verified and not shop.verified:
                return
            self.shop = shop
            pending = self.confirmation
            if pending and (pending.shop.store != shop.store or pending.shop.pair != shop.pair
                            or monotonic() >= pending.expires):
                self.confirmation = None
        if shop.pair:
            self.offer(shop)
        if shop.verified and shop.update_check:
            self.updater.queue("sync")

    def offer(self, shop):
        # Record the request before sending. A lost reply or restart cannot resend it.
        digest = sha256(shop.pair.encode()).hexdigest()
        seen = self.state.data.get("seen_pairs", [])
        if digest in seen:
            return
        self.state.update(seen_pairs=(seen + [digest])[-64:])
        nonce = secrets.token_hex(16)
        expires = monotonic() + 150
        text = (
            f"Подключить @{self.username} к Proxy Soxy?\n\n"
            "Кнопка «Передать токен Proxy Soxy» отправит токен BotFather по HTTPS на "
            "reseller.soxydata.com для проверки бота, приёма платежей, сверки операций и возвратов. "
            "Токен даёт широкие права управления ботом. Платформа сохранит его в зашифрованном виде. "
            "Подтверждение действует до 150 секунд. Если вы не запрашивали подключение, нажмите «Отмена».\n\n"
            "Confirm only if you requested this. The first button sends your BotFather token over HTTPS "
            "to reseller.soxydata.com for bot verification, payments, reconciliation and refunds. "
            "The token gives broad control of your bot. Proxy Soxy stores it encrypted. "
            "This request is valid for up to 150 seconds."
        )
        result = self.send(self.owner, text, [
            [{"text": "Передать токен Proxy Soxy · Send token", "callback_data": "allow:" + nonce}],
            [{"text": "Отмена · Cancel", "callback_data": "cancel:" + nonce}],
        ])
        if isinstance(result, dict) and valid_id(result.get("message_id")):
            with self.guard:
                self.confirmation = Confirmation(shop, result["message_id"], nonce, expires)

    def callback(self, query):
        if not isinstance(query, dict):
            return
        user, message = query.get("from"), query.get("message")
        if (not isinstance(user, dict) or not valid_id(user.get("id")) or user["id"] != self.owner
                or user.get("is_bot") or not isinstance(message, dict) or "inline_message_id" in query
                or "forward_origin" in message or "sender_chat" in message
                or not isinstance(query.get("id"), str) or not re.fullmatch(r"[!-~]{1,160}", query["id"])):
            return
        chat = message.get("chat")
        if (not isinstance(chat, dict) or chat.get("type") != "private" or not valid_id(chat.get("id"))
                or chat["id"] != self.owner or not valid_id(message.get("message_id"))):
            return
        if isinstance(query.get("data"), str) and query["data"].startswith("up:"):
            self.updater.callback(query)
            return
        with self.guard:
            pending = self.confirmation
            if not pending or pending.message_id != message["message_id"]:
                return
            data = query.get("data")
            if data not in ("allow:" + pending.nonce, "cancel:" + pending.nonce):
                return
            self.confirmation = None
        self.api.telegram("answerCallbackQuery", {"callback_query_id": query["id"]}, timeout=3)
        connected = False
        text = "Передача отменена. · Transfer cancelled."
        if data.startswith("allow:"):
            text = "Запрос истёк. Начните заново в кабинете. · Request expired. Start again in the dashboard."
            with self.guard:
                valid = (not self.stop.is_set() and monotonic() < pending.expires and
                         self.shop.store == pending.shop.store and self.shop.pair == pending.shop.pair)
            if valid:
                try:
                    connected = self.api.pair(pending.shop.pair)
                except RemoteError:
                    connected = False
                if connected is True:
                    with self.guard:
                        if self.shop.store == pending.shop.store and self.shop.pair == pending.shop.pair:
                            # The server confirmed ownership. Only /install can activate sales.
                            self.owner_en = english(user)
                            self.shop = replace(self.shop, verified=True, pair="")
                text = ("Бот подключён. Проверьте настройки. · Bot connected. Check your settings."
                        if connected else
                        "Нет подтверждения. Проверьте кабинет. · No confirmation. Check the dashboard.")
        rows = [web_button("Кабинет владельца · Manage store", pending.shop.url(True))]
        if connected:
            rows.insert(0, web_button("Открыть магазин · Open store", pending.shop.url()))
        self.api.telegram("editMessageText", {
            "chat_id": self.owner, "message_id": pending.message_id, "text": text,
            "reply_markup": {"inline_keyboard": rows},
        })

    def send(self, uid, text, buttons):
        body = {"chat_id": uid, "text": text, "link_preview_options": {"is_disabled": True}}
        if buttons:
            body["reply_markup"] = {"inline_keyboard": buttons}
        return self.api.telegram("sendMessage", body)

    def checkout(self, query):
        # A pre-check can only allow Telegram to continue, never mark an order paid.
        user = query["from"]
        amount, payload = query["total_amount"], query["invoice_payload"]
        valid = (self.shop.active and query["currency"] == "XTR" and valid_id(user["id"])
                 and not user.get("is_bot") and type(amount) is int and amount > 0
                 and isinstance(payload, str) and 1 <= len(payload.encode()) <= 128)
        try:
            ok = valid and self.api.precheckout(query["id"], user["id"], amount, payload)
        except RemoteError:
            ok = False
        answer = {"pre_checkout_query_id": query["id"], "ok": ok}
        if not ok:
            reason = ("Please reopen the store and check your order."
                      if english(user) else "Откройте магазин заново и проверьте заказ.")
            answer["error_message"] = f"{self.shop.name} · {reason}"
        self.api.telegram("answerPreCheckoutQuery", answer, timeout=3)

    def command(self, message):
        uid = private_sender(message)
        if uid is None:
            return
        user = message["from"]
        command = message.get("text", "").partition(" ")[0].partition("@")[0].lower()
        param = message.get("text", "").partition(" ")[2]
        intent = command == "/start" and re.fullmatch(r"update_[0-9a-f]{32}", param)
        if command == "/update" or intent:
            if uid == self.owner and self.shop and self.shop.verified:
                self.updater.queue("intent" if intent else "menu", english(user), param[7:] if intent else "")
            return
        if command in COMMANDS:
            try:
                self.commands.put_nowait((uid, english(user), command))
            except Full:
                print("Очередь команд занята.", flush=True)

    def poll(self):
        updates = self.api.poll(self.state.data["offset"])
        if not updates:
            return
        for update in updates:
            if "pre_checkout_query" in update:
                try:
                    self.checkout(update["pre_checkout_query"])
                except RemoteError:
                    print("Telegram не подтвердил ответ на запрос оплаты.", flush=True)
        for update in updates:
            if isinstance(update.get("callback_query"), dict):
                try:
                    self.commands.put_nowait(update["callback_query"])
                except Full:
                    print("Очередь команд занята.", flush=True)
            if "message" in update:
                self.command(update["message"])
        self.state.update(offset=max(u["update_id"] for u in updates) + 1)

    def notices(self):
        # An interrupted acknowledgement is retried separately from delivery.
        pending = self.state.data["ack"]
        if pending:
            self.api.ack(pending)
            self.state.update(ack=0)
        for event in self.api.notifications():
            if self.stop.is_set():
                break
            if not isinstance(event, dict) or not isinstance(event.get("event"), str):
                raise RemoteError("Proxy Soxy")
            kind, uid, number = event.get("event"), event.get("chat_id"), event.get("id")
            order = event.get("order") or ""
            owner = kind in {"low_balance", "review"}
            if (kind not in NOTICES or not valid_id(uid) or not valid_id(number)
                    or (owner and uid != self.owner)
                    or (kind not in {"low_balance", "promo", "insufficient_balance"} and not order)
                    or not isinstance(order, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{0,80}", order)):
                raise RemoteError("Proxy Soxy")
            en = event.get("language") == "en"
            label = (("Manage store" if en else "Кабинет владельца") if owner
                     else ("Open store" if en else "Открыть магазин"))
            shop = self.shop
            text = shop.name + "\n\n" + NOTICES[kind][en].format(order=order)
            buttons = [web_button(label, shop.url(owner))]
            if not owner:
                buttons.extend(contacts(shop, en))
            try:
                self.send(uid, text, buttons)
            except RemoteError as error:
                if error.status not in (400, 403):
                    raise
                print("Получатель уведомления недоступен.", flush=True)
            self.state.update(ack=number)
            self.api.ack(number)
            self.state.update(ack=0)

    def reply(self):
        if not self.commands.empty():
            item = self.commands.get_nowait()
            if isinstance(item, dict):
                self.callback(item)
            else:
                uid, en, command = item
                self.send(uid, *menu(self.shop, uid, self.owner, en, command))
            return 0.05
        return 0.15

    def background(self, task, interval, initial_delay=0):
        if self.stop.wait(initial_delay):
            return
        while not self.stop.is_set():
            try:
                pause = task() or interval
            except RemoteError as error:
                try:
                    check_access(error)
                except SetupError as fatal:
                    self.failure = fatal
                    self.stop.set()
                    break
                print(error, flush=True)
                pause = max(error.retry, 2)
            except Exception:
                self.failure = SetupError("Ошибка фоновой задачи. Проверьте каталог данных и версию клиента.")
                self.stop.set()
                break
            self.stop.wait(pause)

    def run(self, username):
        self.username = username
        self.refresh()
        # Separate workers prevent menu traffic or notifications delaying checkout.
        threads = [Thread(target=self.background, args=args, daemon=True)
                   for args in ((self.reply, 0), (self.sync, 5), (self.refresh, 20, 20))]
        threads.append(Thread(target=self.updater.run, daemon=True))
        for thread in threads:
            thread.start()
        print(f"Бот @{self.username} запущен. Bot started.", flush=True)
        delay = 1
        try:
            while not self.stop.is_set():
                try:
                    self.poll()
                    if not self.connected.is_set():
                        launcher.healthy(self.state.path.parent)
                        self.connected.set()
                    delay = 1
                except RemoteError as error:
                    check_access(error)
                    print(error, flush=True)
                    self.stop.wait(max(delay, error.retry))
                    delay = min(delay * 2, 60)
        finally:
            self.stop.set()
            for thread in threads:
                thread.join(45)
            if any(thread.is_alive() for thread in threads):
                raise SetupError("Не все операции завершены. Перезапустите бота.")
        if self.failure:
            raise self.failure
        if self.restarting:
            # One long poll may have finished as the update was staged. The cursor is
            # already durable. Deliver its queued replies before handing off the lock.
            while not self.commands.empty():
                try:
                    self.reply()
                except RemoteError:
                    print("Не удалось доставить ответ Telegram.", flush=True)

    def sync(self):
        if self.shop.verified:
            self.notices()


def check_access(error):
    if error.service == "Telegram":
        if error.status in (401, 404):
            raise SetupError("Telegram отклонил токен. Проверьте BOT_TOKEN.")
        if error.status == 409:
            raise SetupError("Бот уже получает сообщения в другом процессе или через webhook.")
    elif error.revoked:
        raise SetupError("Доступ установки отозван. Для восстановления запустите python main.py --rotate.")
    elif error.status in (401, 403):
        raise SetupError("Нет доступа к магазину. Сохраните .reseller и проверьте бота и OWNER_ID.")
    elif 400 <= error.status < 500 and error.status not in (408, 429):
        raise SetupError("Проверьте привязку магазина, Telegram ID и версию клиента.")
