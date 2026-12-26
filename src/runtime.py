"""Run from the hosting panel or a private terminal with Python 3.12."""

import argparse
import hashlib
import re
import secrets
from contextlib import nullcontext
import sys
import time
from pathlib import Path
from threading import Event, Thread

from .api import API, RemoteError, Telegram
from .bot import Bot, answer_id, answer_ids, check_access, english, private_sender, valid_id
from .config import SetupError, State, activation_digest, confirm_owner, load, locked, pilot_code

ROOT = Path(__file__).resolve().parents[1]


def choose_owner(root, telegram, username):
    """Only local input can set OWNER_ID. Nothing from a chat is a candidate."""
    print(f"Отправьте /id боту @{username} в личном чате. Используйте только свой ID.", flush=True)
    offset = 0
    if sys.stdin is not None and sys.stdin.isatty():
        stop = Event()
        failures = []

        def listen():
            nonlocal offset
            while not stop.is_set():
                try:
                    offset = answer_ids(telegram, offset, stop)
                except RemoteError as error:
                    try:
                        check_access(error)
                    except SetupError as fatal:
                        failures.append(fatal)
                        print("Получение /id остановлено. Нажмите Enter.", flush=True)
                        return
                    stop.wait(max(2, error.retry))

        worker = Thread(target=listen, daemon=True)
        worker.start()
        try:
            config = load(root)
        finally:
            stop.set()
            worker.join(10)
        if failures:
            raise failures[0]
        if worker.is_alive():
            raise RemoteError("Telegram")
    else:
        print("Укажите OWNER_ID в панели хостинга и перезапустите бота. "
              "Если используете .env рядом с main.py, сохраните ID в нём. Клиент продолжит сам.", flush=True)
        while True:
            config = load(root, allow_missing_owner=True)
            if config.owner is not None:
                break
            offset = answer_ids(telegram, offset)
    if config.token != telegram.config.token:
        raise SetupError("Токен изменился во время настройки. Проверьте BOT_TOKEN и перезапустите клиент.")
    return config, offset


def matches_approval(query, pending, bot_id):
    """Match the exact private Telegram prompt, its sender and the current installation."""
    if not isinstance(query, dict) or not pending or "inline_message_id" in query:
        return False
    uid, message_id, nonce, _ = pending
    user, message = query.get("from"), query.get("message")
    if (not isinstance(user, dict) or not isinstance(message, dict)
            or not isinstance(query.get("id"), str) or not re.fullmatch(r"[!-~]{1,160}", query["id"])
            or any(k in message for k in ("forward_origin", "forward_from", "sender_chat", "via_bot"))):
        return False
    chat, author = message.get("chat"), message.get("from")
    return (user.get("is_bot") is False and valid_id(user.get("id")) and user["id"] == uid
            and isinstance(chat, dict) and chat.get("type") == "private"
            and valid_id(chat.get("id")) and chat["id"] == uid
            and isinstance(author, dict) and author.get("is_bot") is True
            and valid_id(author.get("id")) and author["id"] == bot_id
            and valid_id(message.get("message_id")) and message["message_id"] == message_id
            and query.get("data") == nonce)


def prompt_owner(telegram, username, uid, en):
    nonce = "own:" + secrets.token_urlsafe(24)
    text = (f"Set up @{username} with this Telegram account?\n\n"
            "Only confirm if you installed this bot yourself. Sharing its token is a separate step."
            if en else f"Управлять @{username} с этого аккаунта?\n\n"
            "Подтвердите, только если сами установили бота. Для передачи токена потребуется отдельное согласие.")
    button = {"text": "Confirm ownership" if en else "Подтвердить владение", "callback_data": nonce}
    sent = telegram.telegram("sendMessage", {"chat_id": uid, "text": text, "protect_content": True,
                                            "reply_markup": {"inline_keyboard": [[button]]}})
    if not isinstance(sent, dict) or not valid_id(sent.get("message_id")):
        raise RemoteError("Telegram")
    return uid, sent["message_id"], nonce, en


def activate(root, telegram, username):
    """Only keep the digest in memory. Never trust a previous process's activation file."""
    path = root / ".reseller" / "activate.txt"
    original = telegram.config
    bot_id = int(original.token.partition(":")[0])
    offset = 0
    deadline = 0
    retry = 1
    pending = None
    try:
        while True:
            config = load(root, allow_missing_owner=True)
            if config.token != original.token or config.source != original.source:
                raise SetupError("Настройки изменились. Проверьте бота и перезапустите клиент.")
            if config.owner is not None:  # local OWNER_ID fallback, never taken from /id
                return config, offset, None
            if time.monotonic() >= deadline:
                pending = None
                digest = activation_digest(path, username)
                if not deadline:
                    print("Откройте Файлы → .reseller → activate.txt в закрытой панели. "
                          "Никому не пересылайте ссылку. Срок действия — 10 минут.\n"
                          "Open .reseller/activate.txt privately. Use the link within 10 minutes. Never share it.",
                          flush=True)
                deadline = time.monotonic() + 600
            try:
                updates = telegram.poll(offset, setup=True)
            except RemoteError as error:
                check_access(error)
                # A dropped long poll must not invalidate an unexpired private confirmation.
                print("Нет ответа от Telegram. Повторим подключение автоматически.", flush=True)
                time.sleep(max(retry, error.retry))
                retry = min(60, retry * 2)
                continue
            retry = 1
            for update in updates:
                if time.monotonic() >= deadline:
                    break
                offset = max(offset, update["update_id"] + 1)
                query = update.get("callback_query")
                if matches_approval(query, pending, bot_id):
                    uid, _, _, en = pending
                    config = confirm_owner(root, original, uid)
                    try:
                        telegram.telegram("answerCallbackQuery", {"callback_query_id": query["id"],
                                          "text": "Confirmed" if en else "Владение подтверждено"}, timeout=3)
                    except RemoteError:
                        pass  # The acknowledgement never controls the durable owner binding.
                    return config, offset, en
                message = update.get("message")
                uid = private_sender(message)
                if (not pending and uid is not None and uid != bot_id and message["from"].get("is_bot") is False
                        and isinstance(message.get("text"), str)
                        and secrets.compare_digest(hashlib.sha256(message["text"].encode()).digest(), digest)):
                    path.unlink(missing_ok=True)
                    pending = prompt_owner(telegram, username, uid, english(message["from"]))
                else:
                    answer_id(telegram, message)
    finally:
        path.unlink(missing_ok=True)


def run(root, rotate=False, *, fix_owner=False, home=None, manual_owner=False):
    with (locked(root) if home is None else nullcontext(home)) as home:
        (home / "activate.txt").unlink(missing_ok=True)
        config = load(root, allow_missing_owner=True)
        welcome = None
        if manual_owner and config.owner is not None:
            raise SetupError("Владелец уже задан. Запустите python main.py.")
        if fix_owner and (rotate or config.owner is None):
            raise SetupError("Укажите правильный OWNER_ID и запустите только python main.py --fix-owner.")
        delay = 1
        while True:
            try:
                telegram = Telegram(config)
                username = telegram.identify()
                offset = 0
                if config.owner is None:
                    if manual_owner:
                        config, offset = choose_owner(root, telegram, username)
                    else:
                        config, offset, welcome = activate(root, telegram, username)
                state = State(home, config, fix_owner=fix_owner)
                api = API(config, state.data["key"])
                if fix_owner and state.data["owner"] != config.owner:
                    # Keep the original key, owner and checkpoints until the server confirms.
                    store = api.fix_owner(state.data["owner"], state.data["store"], username)
                    state.update(owner=config.owner, store=store)
                    print("OWNER_ID исправлен. Отправьте /start своему боту.", flush=True)
                fix_owner = False
                if offset:
                    state.update(offset=offset)
                bot = Bot(api, state)
                if welcome is not None:
                    bot.owner_en = welcome
                    bot.commands.put_nowait((config.owner, welcome, "/owner"))
                bot.run(username)
                return
            except RemoteError as error:
                # A restart with --rotate must never replace a working credential.
                if rotate and error.revoked:
                    State(home, config, rotate=True)
                    rotate = False
                    continue
                check_access(error)
                pause = max(error.retry, delay)
                print(f"{error}. Повтор через {pause} с.", flush=True)
                time.sleep(pause)
                delay = min(delay * 2, 60)


class StartupParser(argparse.ArgumentParser):
    def error(self, message):
        # The default diagnostic echoes unknown arguments into hosting logs.
        self.exit(2, "Run python main.py. Keep secrets in the panel or hidden prompt.\nЗапустите python main.py. Укажите секреты в панели или через скрытый ввод.\n")


def main(home=None):
    parser = StartupParser(description="Proxy Soxy Reseller — Open Source Proxy Store", prog="main.py", allow_abbrev=False)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--manual-owner", action="store_true", help="Set OWNER_ID manually · Указать OWNER_ID вручную при первом запуске")
    actions.add_argument("--rotate", action="store_true", help="Replace a revoked key · Заменить локальный ключ после отзыва")
    actions.add_argument("--fix-owner", action="store_true", help="Correct OWNER_ID before verification · Исправить OWNER_ID до подтверждения бота")
    actions.add_argument("--pilot-code", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if sys.version_info[:2] < (3, 12):
        print("Use Python 3.12. Выберите Python 3.12.", file=sys.stderr)
        return 2
    try:
        if args.pilot_code:
            print(pilot_code(ROOT))
            return 0
        if args.manual_owner:
            run(ROOT if home is None else home.parent, home=home, manual_owner=True)
        elif home is None:
            run(ROOT, args.rotate, fix_owner=args.fix_owner)
        else:
            run(home.parent, args.rotate, fix_owner=args.fix_owner, home=home)
    except KeyboardInterrupt:
        return 0
    except SetupError as error:
        print(error, file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError):
        print("Проверьте формат настроек и права доступа к .env и .reseller.", file=sys.stderr)
        return 2
    except Exception:
        print("Ошибка клиента. Проверьте версию и перезапустите бот.", file=sys.stderr)
        return 1
    return 0
