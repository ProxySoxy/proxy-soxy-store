"""Synthetic checks. No token, account, network or real payment is required."""

import hashlib
import json
import os
import secrets
import ssl
import stat
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import main
from src.api import API, PLATFORM, TELEGRAM, RemoteError, Shop
from src.bot import COMMANDS, NOTICES, Bot, check_access, menu
from src.config import SetupError, State, load, locked

OWNER = 72
BUYER = 88
NUMBER = 913
SHOP = "d" * 32


class Client(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("network disabled")))
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(tmp)
        self.token = str(NUMBER) + ":" + secrets.token_urlsafe(27)
        self.enterContext(patch.dict(os.environ, {"BOT_TOKEN": self.token, "OWNER_ID": str(OWNER)}, clear=True))
        self.output = self.enterContext(redirect_stdout(StringIO()))
        self.store = Shop(SHOP, True, True, "Example", "")
        self.config = load(self.root)

    def state(self):
        with locked(self.root) as home:
            return State(home, self.config)

    def bot(self):
        state = self.state()
        bot = Bot(API(self.config, state.data["key"]), state)
        bot.username = "ExampleBot"
        bot.shop = self.store
        return bot

    def test_interactive_and_env_priorities(self):
        os.environ.clear()
        with patch("src.config.getpass.getpass", side_effect=[self.token, str(OWNER)]):
            with locked(self.root):
                self.assertEqual(self.config, load(self.root))
        self.assertEqual(load(self.root), self.config)
        self.assertNotIn(self.token, repr(self.config))
        self.assertNotIn(self.token, self.output.getvalue())
        (self.root / ".env").write_text("OWNER_ID='110'\nINSTALL_SOURCE=bhost\n")
        self.assertEqual(load(self.root).owner, 110)
        self.assertEqual(load(self.root).source, "bhost")
        os.environ["OWNER_ID"] = "111"
        self.assertEqual(load(self.root).owner, 111)
        if os.name == "posix":
            for path in (self.root / ".env", self.root / ".reseller/console.json"):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((self.root / ".reseller").stat().st_mode), 0o700)

    def test_distribution_source_is_a_bounded_public_code(self):
        for code in ("self", "bhost", "host:other", "partner:co_1-b", "host:1", "partner:" + "x" * 32):
            with self.subTest(code=code), patch.dict(os.environ, INSTALL_SOURCE=code):
                with patch("src.api.request", return_value={"store": SHOP, "status": "pending"}) as request:
                    API(load(self.root), self.state().data["key"]).install("ExampleBot")
                self.assertEqual(request.call_args.args[2], dict(source=code, owner_id=OWNER,
                                                                username="ExampleBot", bot_id=NUMBER))
        for code in ("github", "host", "partner:", "host:-a", "host:_a", "host:Ё", "host:A",
                     "host:x\n", "partner:a:b", "partner:x/xx", "partner:" + "x" * 33, self.token):
            with patch.dict(os.environ, INSTALL_SOURCE=code), patch("src.api.request") as request:
                with self.assertRaisesRegex(SetupError, "INSTALL_SOURCE") as failure:
                    main.run(self.root)
                request.assert_not_called()
                self.assertNotIn(self.token, str(failure.exception))

    def test_same_bot_reissued_token_preserves_store_and_never_approves_pair(self):
        state = self.state()
        state.update(store=SHOP, offset=88, ack=5)
        checkpoint = state.path.read_bytes()
        new_token = str(NUMBER) + ":" + secrets.token_urlsafe(27)
        with patch.dict(os.environ, BOT_TOKEN=new_token), \
                patch("main.Telegram.identify", return_value="ExampleBot"), \
                patch("src.api.request", return_value={"store": SHOP, "status": "pending"}) as request, \
                patch.object(Bot, "run", autospec=True, side_effect=lambda bot, user: bot.api.install(user)):
            main.run(self.root)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[:2], (PLATFORM, "/v1/install"))
            self.assertTrue(new_token not in repr(request.call_args))
        with patch.dict(os.environ, BOT_TOKEN="981:" + secrets.token_urlsafe(27)), \
                patch("main.Telegram.identify", return_value="OtherBot"), patch("src.api.request") as request:
            with self.assertRaisesRegex(SetupError, "другому боту"):
                main.run(self.root)
            request.assert_not_called()
        self.assertTrue(state.path.read_bytes() == checkpoint)

    def pilot(self, expected):
        with patch("main.ROOT", self.root), patch("sys.argv", ["main.py", "--pilot-code"]), \
                patch("main.run") as run, patch("main.load") as load_config, \
                patch("src.api.request") as request, patch("src.config.save") as save, \
                redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
            self.assertEqual(main.main(), 0 if expected else 2)
            for operation in (run, load_config, request, save):
                operation.assert_not_called()
            self.assertTrue(out.getvalue() == expected)
            self.assertEqual(bool(err.getvalue()), not expected)
            self.assertNotIn(self.token, err.getvalue())

    @unittest.skipUnless(os.name == "posix", "private hosting console")
    def test_pilot_fingerprint_only_after_initial_closed_registration(self):
        self.pilot("")
        self.assertFalse((self.root / ".reseller").exists())
        os.environ["INSTALL_SOURCE"] = "bhost"
        with patch("main.Telegram.identify", return_value="ExampleBot"), \
                patch("src.api.request", side_effect=RemoteError("Proxy Soxy", 403)):
            with self.assertRaises(SetupError):
                main.run(self.root)
        home = self.root / ".reseller"
        path = home / "state.json"
        original, info = path.read_bytes(), path.stat()
        key = json.loads(original)["key"]
        expected = hashlib.sha256(key.encode("ascii")).hexdigest() + "\n"
        self.assertNotEqual(key, expected.strip())
        os.environ.clear()
        (self.root / ".env").write_text("invalid")
        with patch("src.config.read_private", side_effect=AssertionError("unexpected settings")):
            self.pilot(expected)
        self.assertTrue(path.read_bytes() == original)
        self.assertEqual((info.st_ino, info.st_mtime_ns), (path.stat().st_ino, path.stat().st_mtime_ns))
        self.assertEqual({p.name for p in home.iterdir()}, {"state.json", "lock"})

    @unittest.skipUnless(os.name == "posix", "private hosting console")
    def test_pilot_rejects_live_corrupt_and_exposed_checkpoints_without_repair(self):
        state = self.state()
        path = state.path
        for change in (dict(store=SHOP), dict(owner=True), dict(owner=NUMBER), dict(bot=0),
                       dict(key="bad"), dict(ack=False), dict(ack=1), dict(extra=1),
                       dict(offset=-1), dict(seen_pairs=["old"])):
            path.write_text(json.dumps(state.data | change))
            self.pilot("")
        path.write_text(json.dumps(state.data)[:-1] + ', "store":""}')
        self.pilot("")
        path.write_text(json.dumps(state.data))
        for mode in (0o644, 0o660):
            path.chmod(mode)
            self.pilot("")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        path.chmod(0o600)
        duplicate = self.root / "other"
        duplicate.hardlink_to(path)
        self.pilot("")
        path.unlink()
        path.symlink_to(duplicate)
        self.pilot("")
        path.unlink()
        duplicate.rename(path)
        home = path.parent
        target = self.root / "copy"
        home.rename(target)
        home.symlink_to(target, target_is_directory=True)
        self.pilot("")

    def test_closed_console_and_invalid_owner(self):
        del os.environ["OWNER_ID"]
        with patch("src.config.getpass.getpass", side_effect=EOFError):
            with self.assertRaises(SetupError):
                load(self.root)
        for owner in ("0", "-2", "abc", "9" * 19):
            os.environ["OWNER_ID"] = owner
            with self.assertRaises(SetupError):
                load(self.root)

    def test_state_guard_lock_and_rotation(self):
        with locked(self.root) as home:
            state = State(home, self.config)
            with self.assertRaises(SetupError):
                with locked(self.root):
                    self.fail("double start")
            state.update(offset=99, store=SHOP)
            self.assertEqual(State(home, self.config).data, state.data)
            os.environ["OWNER_ID"] = "97"
            with self.assertRaises(SetupError):
                State(home, load(self.root))
            fresh = State(home, self.config, rotate=True)
            self.assertNotEqual(fresh.data["key"], state.data["key"])
            self.assertEqual(fresh.data["offset"], 99)
            self.assertEqual(fresh.data["store"], "")

    def test_bad_launch_arguments_are_never_echoed(self):
        for arguments in ([self.token], ["--token=" + self.token], ["--r"], ["--fix-owner", "--rotate"]):
            error = StringIO()
            with patch("sys.argv", ["main.py"] + arguments), redirect_stderr(error), \
                    patch("main.run") as run, self.assertRaises(SystemExit) as stopped:
                main.main()
            self.assertEqual(stopped.exception.code, 2)
            run.assert_not_called()
            self.assertNotIn(self.token, error.getvalue() + self.output.getvalue())

    def test_host_tls_key_logging_disabled_and_verification_required(self):
        keylog = self.root / "private.log"
        bot = self.bot()
        with patch.dict(os.environ, {"SSLKEYLOGFILE": str(keylog)}), \
                patch("src.api.http.client.HTTPSConnection") as conn:
            response = conn.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(dict(store=SHOP, status="pending", verified=False)).encode()
            bot.refresh()
            context = conn.call_args.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertIsNone(context.keylog_filename)
        self.assertFalse(keylog.exists())

    def test_incomplete_registration_cannot_enable_checkout(self):
        bot = self.bot()
        with patch("src.api.request", return_value={"store": SHOP, "status": "active"}):
            bot.refresh()
        self.assertFalse(bot.shop.active)
        self.assertFalse(bot.shop.verified)
        with patch.object(bot.api, "telegram") as answer, patch.object(bot.api, "precheckout") as check:
            bot.checkout({"id": "q", "from": {"id": BUYER}, "total_amount": 3,
                          "currency": "XTR", "invoice_payload": "example"})
            check.assert_not_called()
            self.assertFalse(answer.call_args.args[1]["ok"])

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_shared_host_mask_and_missing_state_target_do_not_reset_key(self):
        mask = os.umask(0o022)
        try:
            with locked(self.root) as home:
                state = State(home, self.config)
                self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
                for path in (home / "lock", state.path):
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                backup = home / "checkpoint"
                state.path.rename(backup)
                state.path.symlink_to(home / "unmounted")
                with self.assertRaises(SetupError):
                    State(home, self.config)
                self.assertTrue(state.path.is_symlink())
                self.assertEqual(json.loads(backup.read_text()), state.data)
        finally:
            os.umask(mask)

    def test_rejected_token_does_not_bind_installation(self):
        wrong = "807:" + secrets.token_urlsafe(27)
        with patch.dict(os.environ, {"BOT_TOKEN": wrong}), \
                patch("src.api.request", side_effect=RemoteError("Telegram", 401)) as request:
            with self.assertRaisesRegex(SetupError, "BOT_TOKEN"):
                main.run(self.root)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(request.call_args.args[0], TELEGRAM)
        self.assertFalse((self.root / ".reseller" / "state.json").exists())
        with patch("main.Telegram.identify", return_value="ExampleBot"), patch.object(Bot, "run") as run:
            main.run(self.root)
            run.assert_called_once_with("ExampleBot")
        self.assertEqual(self.state().data["bot"], NUMBER)

    def test_rotate_only_after_explicit_revocation(self):
        bot = self.bot()
        bot.state.update(store=SHOP, offset=123)
        before = bot.state.data
        with patch("src.api.http.client.HTTPSConnection") as conn:
            res = conn.return_value.getresponse.return_value
            res.status = 403
            res.getheader.return_value = ""
            for body in (b'{"error":"forbidden"}', b'not JSON', self.token.encode()):
                res.read.return_value = body
                with self.assertRaises(RemoteError) as forbidden:
                    bot.api.install("ExampleBot")
                self.assertFalse(forbidden.exception.revoked)
                with self.assertRaises(SetupError) as denied:
                    check_access(forbidden.exception)
                self.assertNotIn("--rotate", str(denied.exception))
                self.assertNotIn(self.token, str(denied.exception))
            res.read.return_value = b'{"error":"revoked"}'
            with self.assertRaises(RemoteError) as revoked:
                bot.api.install("ExampleBot")
            self.assertTrue(revoked.exception.revoked)
            with self.assertRaisesRegex(SetupError, "--rotate"):
                check_access(revoked.exception)
        with patch("main.Telegram.identify", return_value="RenamedBot"), patch.object(Bot, "run") as run:
            run.side_effect = forbidden.exception
            with self.assertRaises(SetupError):
                main.run(self.root, rotate=True)
            self.assertEqual(self.state().data, before)
            run.side_effect = [revoked.exception, None]
            main.run(self.root, rotate=True)
            after = self.state().data
            self.assertNotEqual(after["key"], before["key"])
            self.assertEqual(after["offset"], 123)
            run.side_effect = None
            main.run(self.root, rotate=True)
            self.assertEqual(self.state().data, after)

    def test_verified_store_preserves_history_and_notices_while_sales_paused(self):
        bot = self.bot()
        info = {"store": SHOP, "status": "pending", "verified": True}
        with patch("src.api.request", return_value=info):
            bot.refresh()
        self.assertTrue(bot.shop.verified)
        self.assertFalse(bot.shop.active)
        for en in (True, False):
            _, actions = menu(bot.shop, BUYER, OWNER, en, "/start")
            self.assertEqual([a[0]["web_app"]["url"] for a in actions], [bot.shop.url()])
            _, actions = menu(bot.shop, OWNER, OWNER, en, "/start")
            self.assertEqual(actions[-1][0]["web_app"]["url"], bot.shop.url(True))
        event = {"id": 8, "chat_id": BUYER, "event": "refund", "order": "ABC"}
        bot.next_refresh = float("inf")
        with patch.object(bot.api, "notifications", return_value=[event]), \
                patch.object(bot.api, "ack") as ack, patch.object(bot, "send") as msg:
            bot.sync()
            msg.assert_called_once()
            ack.assert_called_once_with(8)
        with patch.object(bot.api, "precheckout") as check, patch.object(bot.api, "telegram") as answer:
            bot.checkout({"id": "request", "from": {"id": BUYER}, "total_amount": 3,
                          "currency": "XTR", "invoice_payload": "example"})
            check.assert_not_called()
            self.assertFalse(answer.call_args.args[1]["ok"])
        with patch("src.api.request", return_value=info | {"verified": False}):
            bot.refresh()
        with patch.object(bot, "notices") as notices:
            bot.sync()
            notices.assert_not_called()
        for change in ({"verified": "false"}, {"status": "active", "verified": False}):
            with patch("src.api.request", return_value=info | change), self.assertRaises(RemoteError):
                bot.refresh()

    def branded(self, bot, **updates):
        info = dict(store=SHOP, name="Rocket", status="active", verified=True,
                    welcome="Привет 👋\nWelcome!", description="Welcome aboard",
                    support="https://t.me/ExampleSupport", channel="https://t.me/ExampleChannel",
                    url="https://example.invalid", internal_note="hidden")
        with patch("src.api.request", return_value=info | updates) as request:
            bot.refresh()
            request.assert_called_once()
            self.assertEqual(request.call_args.args[:2], ("reseller.soxydata.com", "/v1/install"))
        return bot.shop

    def test_owner_storefront_and_buyer_pause_across_menu_commands(self):
        bot = self.bot()
        pending = self.branded(bot, status="pending", verified=False)
        paused = self.branded(bot, status="pending")
        live = self.branded(bot)
        plain = Shop(SHOP, False, True, "Example", "")
        for en in (False, True):
            storefront = "Open store" if en else "Открыть магазин"
            cabinet = "Manage store" if en else "Кабинет владельца"
            history = "My orders and proxies" if en else "Мои заказы и прокси"
            pause = "paused" if en else "приостановлены"
            for command in ("/start", "/menu", "/owner"):
                with self.subTest(en=en, command=command):
                    text, rows = menu(pending, OWNER, OWNER, en, command)
                    self.assertNotIn(pending.welcome, text)
                    self.assertEqual(rows, [[{"text": cabinet, "web_app": {"url": pending.url(True)}}]])
                    self.assertEqual(menu(pending, BUYER, OWNER, en, command)[1], [])
                    for shop in (paused, live, plain):
                        text, rows = menu(shop, OWNER, OWNER, en, command)
                        self.assertNotIn(pause, text)
                        if shop.welcome:
                            self.assertEqual(text, f"{shop.name}\n\n{shop.welcome}\n\n{shop.description}")
                        else:
                            self.assertIn("dashboard" if en else "кабинете", text)
                        self.assertEqual(rows[:2], [
                            [{"text": storefront, "web_app": {"url": shop.url()}}],
                            [{"text": cabinet, "web_app": {"url": shop.url(True)}}],
                        ])
                    text, rows = menu(paused, BUYER, OWNER, en, command)
                    self.assertIn(pause, text)
                    self.assertNotIn(paused.welcome, text)
                    self.assertEqual(rows[0], [{"text": history, "web_app": {"url": paused.url()}}])
                    self.assertNotIn(paused.url(True), repr(rows))
                    self.assertEqual([x["url"] for x in rows[1]], [paused.support, paused.channel])

    def test_private_messages_follow_store_and_role(self):
        shop = self.branded(self.bot())
        expected = "https://app.psnode.me/s/" + SHOP
        self.assertEqual(shop.url(), expected)
        self.assertEqual(shop.url(True), "https://reseller.soxydata.com/s/" + SHOP + "/owner")
        for en in (True, False):
            for command in COMMANDS:
                with self.subTest(en=en, command=command):
                    text, rows = menu(shop, BUYER, OWNER, en, command)
                    self.assertTrue(text.startswith("Rocket\n"))
                    if command in {"/start", "/menu"}:
                        self.assertIn("Привет 👋\nWelcome!", text)
                        self.assertIn("Welcome aboard", text)
                    if command == "/paysupport":
                        self.assertIn("order number" if en else "номер заказа", text)
                    self.assertEqual(rows[0][0]["web_app"]["url"], expected)
                    self.assertEqual([x["url"] for x in rows[1]], [shop.support, shop.channel])
                    for hidden in ("hidden", ".invalid", "Proxy Soxy", "soxydata", "/owner", "Reseller"):
                        self.assertNotIn(hidden, repr((text, rows)))
            owner_rows = menu(shop, OWNER, OWNER, en, "/owner")[1]
            self.assertEqual(owner_rows[1][0]["web_app"]["url"], shop.url(True))

    def test_customer_messages_do_not_repeat_untrusted_fields(self):
        bot = self.bot()
        for bad in ("https://example.invalid", "Line\u202e", "https://t.me/example?x=y", {},
                    "a" * 513, "https://t.me/example.invalid", "http://t.me/example", "x\x00"):
            shop = self.branded(bot, name=bad, support=bad, channel=bad, welcome=bad, description=bad)
            self.assertEqual(shop.name, bot.username)
            self.assertEqual((shop.support, shop.channel, shop.welcome, shop.description), ("",) * 4)
        pending = self.branded(bot, verified=False, status="pending")
        for cmd in COMMANDS:
            text, rows = menu(pending, BUYER, OWNER, False, cmd)
            self.assertNotIn("Welcome", text)
            self.assertEqual(rows, [])
        paused = self.branded(bot, status="pending")
        text, rows = menu(paused, BUYER, OWNER, True, "/start")
        self.assertIn("paused", text)
        self.assertIn("Rocket", text)
        self.assertEqual(rows[0][0]["web_app"]["url"], paused.url())
        self.assertEqual(rows[1][0]["url"], paused.support)
        changed = self.branded(bot, name="Nova", support="https://t.me/ExampleHelp")
        self.assertNotIn("Rocket", repr(menu(changed, BUYER, OWNER, True, "/start")))
        self.assertNotIn(paused.support, repr(menu(changed, BUYER, OWNER, True, "/start")))

    def test_customer_notice_templates_are_localized_and_use_store_contact(self):
        bot = self.bot()
        shop = self.branded(bot)
        kinds = {"paid", "issued", "renewed", "udp", "expired", "expiring", "promo",
                 "insufficient_balance", "credited", "chargeback", "refund"}
        self.assertEqual(kinds | {"review", "low_balance"}, set(NOTICES))
        for index, kind in enumerate(sorted(kinds), start=1):
            order = "" if kind in {"promo", "insufficient_balance"} else "TEST09"
            texts = set()
            for lang in ("ru", "en"):
                event = dict(id=index, chat_id=BUYER, event=kind, order=order, language=lang,
                             detail="hidden", code="secret-promo", url="https://example.invalid")
                with self.subTest(kind=kind, lang=lang), patch.object(bot.api, "notifications", return_value=[event]), \
                        patch.object(bot.api, "ack") as ack, patch.object(bot.api, "telegram") as send:
                    bot.sync()
                    send.assert_called_once()
                    method, data = send.call_args.args
                    self.assertEqual(method, "sendMessage")
                    self.assertEqual(data["chat_id"], BUYER)
                    self.assertNotIn("parse_mode", data)
                    self.assertTrue(data["text"].startswith("Rocket\n\n"))
                    if order:
                        self.assertEqual(data["text"].count(order), 1)
                    texts.add(data["text"])
                    rows = data["reply_markup"]["inline_keyboard"]
                    self.assertEqual(rows[0][0]["web_app"]["url"], "https://app.psnode.me/s/" + SHOP)
                    self.assertEqual(rows[1][0]["url"], shop.support)
                    self.assertEqual(len(rows), 2)
                    for hidden in ("soxydata", ".invalid", "hidden", "secret-promo", "Proxy Soxy", "/owner"):
                        self.assertNotIn(hidden, repr(data))
                    ack.assert_called_once_with(index)
            self.assertEqual(len(texts), 2)

    def test_independent_store_menus_and_payment_failure(self):
        bot = self.bot()
        links = set()
        for i in range(100):
            slug = f"{i:032x}"
            with patch("src.api.request", return_value=dict(store=slug, name=f"Store {i}", status="active",
                       verified=True, support=f"https://t.me/Contact{i}")):
                shop = bot.api.install("ExampleBot")
            text, rows = menu(shop, BUYER, OWNER, i % 2, "/start")
            self.assertTrue(text.startswith(f"Store {i}\n"))
            self.assertEqual(rows[1][0]["url"], f"https://t.me/Contact{i}")
            links.add(rows[0][0]["web_app"]["url"])
        self.assertEqual(len(links), 100)
        self.branded(bot)
        for lang in ("ru", "en"):
            with patch.object(bot.api, "precheckout", side_effect=RemoteError("private-service")), \
                    patch.object(bot.api, "telegram") as answer:
                bot.checkout({"id": "request", "from": {"id": BUYER, "language_code": lang},
                              "currency": "XTR", "total_amount": 3, "invoice_payload": "example"})
                data = answer.call_args.args[1]
                self.assertFalse(data["ok"])
                self.assertIn("Rocket", data["error_message"])
                self.assertNotIn("private-service", data["error_message"])

    def test_explicit_owner_only(self):
        bot = self.bot()
        pending = Shop(SHOP, False, False, "Example", "")
        self.assertEqual(menu(pending, BUYER, OWNER, False, "/owner")[1], [])
        owner_actions = menu(pending, OWNER, OWNER, False, "/start")[1]
        self.assertEqual(owner_actions[0][0]["web_app"]["url"], pending.url(True))
        for en in (True, False):
            _, actions = menu(self.store, BUYER, OWNER, en, "/owner")
            self.assertEqual([row[0]["web_app"]["url"] for row in actions], [self.store.url()])
        for chat, user in (("private", BUYER), ("group", OWNER)):
            bot.command({"chat": {"type": chat, "id": OWNER}, "from": {"id": user}, "text": "/owner"})
        self.assertTrue(bot.commands.empty())

    def test_payment_guard_and_bad_currency(self):
        bot = self.bot()
        query = {"id": "test1", "from": {"id": BUYER}, "total_amount": 3,
                 "currency": "XTR", "invoice_payload": "example"}
        with patch("src.api.request") as request:
            request.side_effect = [{"ok": True}, {"ok": True, "result": True}]
            bot.checkout(query)
            call, answer = request.call_args_list
            self.assertEqual(call.args[:2], (PLATFORM, "/v1/precheckout"))
            self.assertEqual(call.args[2], dict(query_id="test1", buyer_id=BUYER, amount=3,
                                                 payload="example", currency="XTR"))
            self.assertIs(answer.args[2]["ok"], True)
        with patch.object(bot.api, "telegram") as answer, patch.object(bot.api, "precheckout") as check:
            bot.checkout(query | {"currency": "EUR"})
            bot.checkout(query | {"from": {"id": BUYER, "is_bot": True}})
            bot.checkout(query | {"total_amount": True})
            bot.checkout(query | {"total_amount": 0})
            check.assert_not_called()
            self.assertIs(answer.call_args.args[1]["ok"], False)
            check.side_effect = RemoteError("Proxy Soxy")
            bot.checkout(query)
            self.assertIs(answer.call_args.args[1]["ok"], False)
        with patch.object(bot.api, "poll", return_value=[
            {"update_id": 11, "message": {"chat": {"id": BUYER, "type": "private"},
                                           "from": {"id": BUYER}, "successful_payment": {}}}
        ]), patch("src.api.request") as request:
            bot.poll()
            request.assert_not_called()
            self.assertTrue(bot.commands.empty())
            self.assertEqual(self.state().data["offset"], 12)

    def test_ack_after_restart_without_second_send(self):
        event = {"id": 5, "event": "issued", "chat_id": BUYER, "order": "ABC123", "language": "en"}
        bot = self.bot()
        with patch.object(bot.api, "notifications", return_value=[event]), \
                patch.object(bot.api, "ack", side_effect=RemoteError("Proxy Soxy")), \
                patch.object(bot, "send") as msg:
            with self.assertRaises(RemoteError):
                bot.notices()
            msg.assert_called_once()
            self.assertIn("ABC123", msg.call_args.args[1])
        bot = self.bot()
        self.assertNotIn("ABC123", bot.state.path.read_text())
        with patch.object(bot.api, "notifications", return_value=[]), \
                patch.object(bot.api, "ack") as ack, patch.object(bot, "send") as msg:
            bot.notices()
            ack.assert_called_once_with(5)
            msg.assert_not_called()
        self.assertEqual(self.state().data["ack"], 0)

    def test_balance_notices_use_only_the_reference_and_open_the_right_dashboard(self):
        bot = self.bot()
        for kind, uid, ru, en in (("credited", BUYER, "зачислены", "credited"),
                                  ("chargeback", BUYER, "историю", "history"),
                                  ("review", OWNER, "сверки", "review")):
            for lang, phrase in (("ru", ru), ("en", en)):
                event = dict(id=14, chat_id=uid, event=kind, order="ABC012", language=lang,
                             private_note="not for display", amount=867452, provider="private-service")
                with self.subTest(kind=kind, lang=lang), patch.object(bot.api, "notifications", return_value=[event]), \
                        patch.object(bot.api, "ack") as ack, patch.object(bot, "send") as msg:
                    bot.notices()
                    ack.assert_called_once_with(14)
                    msg.assert_called_once()
                    recipient, text, rows = msg.call_args.args
                    self.assertEqual(recipient, uid)
                    self.assertIn(phrase, text)
                    self.assertEqual(text.count("ABC012"), 1)
                    self.assertEqual(rows[0][0]["web_app"]["url"], bot.shop.url(uid == OWNER))
                    self.assertNotIn("ABC012", bot.state.path.read_text())
                    for private in ("867452", "not for display", "private-service"):
                        self.assertNotIn(private, str(msg.call_args))

    def test_reject_misdirected_review_and_missing_or_invalid_reference(self):
        bot = self.bot()
        for kind, uid, order in (("review", BUYER, "ABC"), ("review", OWNER, ""),
                                 ("chargeback", BUYER, None), ("credited", BUYER, "abc\\nextra"),
                                 ("credited", BUYER, 123)):
            event = dict(id=15, chat_id=uid, event=kind, order=order)
            with self.subTest(event=kind, order=order), patch.object(bot.api, "notifications", return_value=[event]), \
                    patch.object(bot.api, "ack") as ack, patch.object(bot, "send") as msg:
                with self.assertRaises(RemoteError):
                    bot.notices()
                msg.assert_not_called()
                ack.assert_not_called()

    def test_untrusted_fields(self):
        bot = self.bot()
        with patch("src.api.request", return_value={"store": SHOP, "status": "active",
                                                   "support": "https://t.me.invalid/path"}):
            bot.refresh()
            self.assertFalse(bot.shop.support)
        with patch("src.api.request", return_value={"store": "x/../y", "status": "active"}):
            with self.assertRaises(RemoteError):
                bot.refresh()
        with patch("src.api.request", return_value={"store": "b" * 32, "status": "active"}):
            with self.assertRaises(SetupError):
                bot.refresh()
        with patch.object(bot.api, "notifications", return_value=[
            {"id": 1, "event": "low_balance", "chat_id": BUYER}]), patch.object(bot, "send") as msg:
            with self.assertRaises(RemoteError):
                bot.notices()
            msg.assert_not_called()
        with self.assertRaises(SetupError):
            check_access(RemoteError("Proxy Soxy", 403))

    def test_no_redirect_or_token_in_error(self):
        bot = self.bot()
        with patch("src.api.http.client.HTTPSConnection") as conn:
            res = conn.return_value.getresponse.return_value
            res.status = 302
            res.getheader.return_value = ""
            res.read.return_value = self.token.encode()
            with self.assertRaises(RemoteError) as caught:
                bot.api.identify()
            self.assertNotIn(self.token, str(caught.exception))
            conn.assert_called_once()
            self.assertEqual(conn.call_args.args, (TELEGRAM,))

    def test_full_entrypoint_in_fresh_directory_and_restart(self):
        requests = []
        sent = threading.Event()
        testcase = self

        class HTTPS:
            status = 200

            def __init__(self, host, **kwargs):
                self.host = host

            def request(self, method, path, body, headers):
                data = json.loads(body) if body else {}
                requests.append((self.host, path, data, headers))
                if self.host == PLATFORM:
                    testcase.assertNotIn(testcase.token, repr((path, data, headers)))
                    if path == "/v1/install":
                        self.data = {"store": SHOP, "status": "active", "verified": True, "name": "Example"}
                    else:
                        testcase.assertEqual(path, "/v1/notifications")
                        self.data = {"items": []}
                    return
                testcase.assertEqual(self.host, TELEGRAM)
                testcase.assertNotIn("Authorization", headers)
                if path.endswith("/getMe"):
                    result = {"id": NUMBER, "is_bot": True, "username": "ExampleBot"}
                elif path.endswith("/getWebhookInfo"):
                    result = {"url": ""}
                elif path.endswith("/sendMessage"):
                    sent.set()
                    result = {}
                elif path.endswith("/getUpdates") and data["offset"] == 0:
                    result = [{"update_id": 7, "message": {"chat": {"id": BUYER, "type": "private"},
                                                           "from": {"id": BUYER}, "text": "/start"}}]
                else:
                    testcase.assertEqual(data["offset"], 8)
                    testcase.assertTrue(sent.wait(3))
                    raise KeyboardInterrupt
                self.data = {"ok": True, "result": result}

            def getresponse(self):
                return self

            def read(self, size):
                return json.dumps(self.data).encode()

            def close(self):
                pass

        with patch("src.api.http.client.HTTPSConnection", HTTPS), \
                patch("main.ROOT", self.root), patch("sys.argv", ["main.py"]):
            self.assertEqual(main.main(), 0)
            self.assertEqual(main.main(), 0)
        installs = [item for item in requests if item[1] == "/v1/install"]
        self.assertEqual(len(installs), 2)
        self.assertEqual(installs[0], installs[1])
        self.assertEqual(set(installs[0][2]), {"owner_id", "bot_id", "username", "source"})
        replies = [item[2] for item in requests if item[1].endswith("/sendMessage")]
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["chat_id"], BUYER)
        button = replies[0]["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["web_app"]["url"], "https://app.psnode.me/s/" + SHOP)
        self.assertNotIn(self.token, self.output.getvalue())
        self.assertNotIn(self.state().data["key"], self.output.getvalue())

    def test_default_buyer_welcome_is_localized_and_neutral(self):
        for en in (True, False):
            text, buttons = menu(self.store, BUYER, OWNER, en, "/start")
            self.assertIn("Welcome" if en else "Добро пожаловать", text)
            self.assertIn("My proxies" if en else "Мои прокси", text)
            self.assertNotIn("Proxy Soxy", text)
            self.assertEqual([row[0]["web_app"]["url"] for row in buttons], [self.store.url()])

    def activation_command(self):
        path = self.root / ".reseller" / "activate.txt"
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        url = path.read_text().strip()
        self.assertRegex(url, r"^https://t\.me/ExampleBot[?]start=claim_[A-Za-z0-9_-]{32}$")
        return "/start " + url.partition("=")[2]

    @staticmethod
    def activation_message(text, uid=OWNER):
        return {"chat": {"type": "private", "id": uid}, "text": text,
                "from": {"id": uid, "is_bot": False, "language_code": "en"}}

    @staticmethod
    def activation_callback(data):
        return {"id": "confirmation", "from": {"id": OWNER, "is_bot": False}, "data": data,
                "message": {"chat": {"id": OWNER, "type": "private"}, "message_id": 41,
                            "from": {"is_bot": True, "id": NUMBER}}}

    def test_clean_token_only_link_same_private_user_then_dashboard(self):
        del os.environ["OWNER_ID"]
        home = self.root / ".reseller"
        events = []
        sent = []
        secrets_used = []

        def local(host, path, body, **kwargs):
            if host == PLATFORM:
                self.assertEqual(path, "/v1/install")
                self.assertEqual(body, dict(bot_id=NUMBER, owner_id=OWNER, username="ExampleBot", source="self"))
                self.assertNotIn(self.token, repr(kwargs))
                self.assertFalse(any(x in repr((body, kwargs)) for x in secrets_used))
                events.append("install")
                return dict(store=SHOP, status="pending", verified=False)
            self.assertEqual(host, TELEGRAM)
            if path.endswith("/getMe"):
                result = dict(id=NUMBER, username="ExampleBot", is_bot=True)
            elif path.endswith("/getWebhookInfo"):
                result = {"url": ""}
            elif path.endswith("/getUpdates"):
                self.assertIn("callback_query", body["allowed_updates"])
                self.assertFalse((home / "state.json").exists())
                self.assertFalse((home / "console.json").exists())
                if not events:
                    self.assertEqual(body["offset"], 0)
                    text = self.activation_command()
                    secrets_used.append(text.split()[1])
                    message = self.activation_message(text)
                    events.append("start")
                    bad = [self.activation_message("/start", BUYER), self.activation_message("/start claim_bad"),
                           message | {"from": {"id": OWNER, "is_bot": True}}, message | {"forward_origin": {}},
                           message | {"chat": {"id": OWNER, "type": "group"}}, message | {"sender_chat": {}},
                           message | {"from": {"id": BUYER, "is_bot": False}}]
                    result = [dict(update_id=i, message=m) for i, m in enumerate(
                        bad + [message, self.activation_message(text, BUYER)], start=1)]
                else:
                    self.assertEqual(events, ["start", "prompt"])
                    self.assertEqual(body["offset"], 10)
                    self.assertFalse((home / "activate.txt").exists())
                    query = self.activation_callback(secrets_used[-1])
                    msg = query["message"]
                    bad = [dict(data="own:guess"), {"from": {"id": BUYER, "is_bot": False}},
                           dict(message=msg | {"message_id": 43}), dict(inline_message_id="guest"),
                           dict(message=msg | {"chat": {"type": "group", "id": OWNER}}),
                           dict(message=msg | {"from": {"is_bot": True, "id": BUYER}}),
                           dict(message=msg | {"forward_origin": {}})]
                    result = [dict(update_id=i, callback_query=query | fields)
                              for i, fields in enumerate(bad + [{}], start=10)]
                    events.append("confirm")
            elif path.endswith("/sendMessage"):
                self.assertEqual(body["chat_id"], OWNER)
                button = body["reply_markup"]["inline_keyboard"][0][0]
                sent.append(button["text"])
                if "callback_data" in button:
                    self.assertTrue(body["protect_content"])
                    self.assertFalse((home / "activate.txt").exists())
                    self.assertNotIn(self.token, repr(body))
                    self.assertNotIn(secrets_used[0], repr(body))
                    secrets_used.append(button["callback_data"])
                    events.append("prompt")
                else:
                    self.assertEqual(button["web_app"]["url"], self.store.url(True))
                    events.append("dashboard")
                result = {"message_id": 41}
            else:
                self.assertTrue(path.endswith("/answerCallbackQuery"))
                self.assertEqual(body["callback_query_id"], "confirmation")
                result = True
            return {"ok": True, "result": result}

        def reply(bot, username):
            bot.username = username
            bot.refresh()
            bot.reply()

        with patch("src.api.request", side_effect=local), patch.object(Bot, "run", autospec=True, side_effect=reply):
            main.run(self.root)
        self.assertEqual(events, ["start", "prompt", "confirm", "install", "dashboard"])
        self.assertEqual(sent, ["Confirm ownership", "Manage store"])
        self.assertEqual(self.state().data["offset"], 18)
        self.assertEqual(json.loads((home / "console.json").read_text()), {"OWNER_ID": str(OWNER)})
        self.assertFalse((home / "activate.txt").exists())
        self.assertEqual(load(self.root), self.config)
        for secret in secrets_used + [self.token]:
            self.assertNotIn(secret, self.output.getvalue())
            self.assertNotIn(secret, (home / "state.json").read_text())
        previous = self.state().data.copy()
        (home / "activate.txt").write_text("stale")
        with patch("main.Telegram.identify", return_value="ExampleBot"), patch.object(Bot, "run"), \
                patch("main.activate", side_effect=AssertionError("owner must persist")):
            main.run(self.root)
            os.environ["BOT_TOKEN"] = str(NUMBER) + ":" + secrets.token_urlsafe(27)
            main.run(self.root)
        self.assertFalse((home / "activate.txt").exists())
        self.assertEqual(previous, self.state().data)

    def test_activation_rejects_replay_after_restart_and_expiry(self):
        del os.environ["OWNER_ID"]
        path = self.root / ".reseller" / "activate.txt"
        starts, buttons = [], []
        clock = [1000]

        def poll(offset, **kwargs):
            if not starts:
                starts.append(self.activation_command())
                raise KeyboardInterrupt
            if len(starts) == 1:
                starts.append(self.activation_command())
                self.assertNotEqual(starts[0], starts[1])
                return [dict(message=self.activation_message(text), update_id=i)
                        for i, text in enumerate(starts, 1)]
            if len(starts) == 2:
                self.assertEqual(len(buttons), 1)
                self.assertFalse(path.exists())
                clock[0] += 601
                starts.append(None)
                return [dict(update_id=3, callback_query=self.activation_callback(buttons[0]))]
            if len(starts) == 3:
                starts.append(self.activation_command())
                self.assertNotIn(starts[-1], starts[:2])
                return [dict(update_id=3, callback_query=self.activation_callback(buttons[0])),
                        dict(update_id=4, message=self.activation_message(starts[1])),
                        dict(update_id=5, message=self.activation_message(starts[-1]))]
            raise KeyboardInterrupt

        def send(method, body, **kwargs):
            self.assertEqual(method, "sendMessage")
            buttons.append(body["reply_markup"]["inline_keyboard"][0][0]["callback_data"])
            return {"message_id": 41}

        with patch("main.Telegram.identify", return_value="ExampleBot"), patch("main.Telegram.poll", side_effect=poll), \
                patch("main.Telegram.telegram", side_effect=send), patch("main.time.monotonic", side_effect=lambda: clock[0]):
            for _ in range(2):
                with self.assertRaises(KeyboardInterrupt):
                    main.run(self.root)
                self.assertFalse(path.exists())
                self.assertFalse(path.with_name("state.json").exists())
                self.assertFalse(path.with_name("console.json").exists())
        self.assertEqual(len(set(buttons)), 2)

    def test_bhost_poll_and_registration_retry_preserve_confirmation(self):
        del os.environ["OWNER_ID"]
        os.environ["INSTALL_SOURCE"] = "bhost"
        prompts, retries, keys = [], [], []

        def send(method, body, **kwargs):
            if method == "answerCallbackQuery":
                raise RemoteError("Telegram", 400)  # expired UI acknowledgement
            self.assertEqual(method, "sendMessage")
            button = body["reply_markup"]["inline_keyboard"][0][0]
            self.assertEqual(button["text"], "Подтвердить владение")
            prompts.append(button["callback_data"])
            return {"message_id": 41}

        def poll(offset, **kwargs):
            if offset == 0:
                message = self.activation_message(self.activation_command())
                message["from"]["language_code"] = "ru"
                return [{"update_id": 1, "message": message}]
            if not retries:
                retries.append(offset)
                raise RemoteError("Telegram", 429, retry=4)
            self.assertEqual(offset, 2)
            return [{"update_id": 2, "callback_query": self.activation_callback(prompts[0])}]

        def launch(bot, username):
            self.assertEqual(bot.api.config.source, "bhost")
            self.assertEqual(bot.api.config.owner, OWNER)
            self.assertEqual(bot.commands.get_nowait(), (OWNER, False, "/owner"))
            keys.append(bot.state.data["key"])
            if len(keys) == 1:
                raise RemoteError("Proxy Soxy", 503)

        with patch("main.Telegram.identify", return_value="ExampleBot"), patch("main.Telegram.poll", side_effect=poll), \
                patch("main.Telegram.telegram", side_effect=send), patch("main.time.sleep") as wait, \
                patch.object(Bot, "run", autospec=True, side_effect=launch):
            main.run(self.root)
        self.assertEqual(len(prompts), 1)
        self.assertEqual([x.args[0] for x in wait.call_args_list], [4, 1])
        self.assertEqual(len(keys), 2)
        self.assertEqual(keys[0], keys[1])
        self.assertNotIn(keys[0], self.output.getvalue())
        self.assertNotIn(prompts[0], self.output.getvalue())

    def test_activation_aborts_if_token_changes_or_profile_appears(self):
        del os.environ["OWNER_ID"]
        def replace_token(offset, **kwargs):
            os.environ["BOT_TOKEN"] = str(NUMBER) + ":" + secrets.token_urlsafe(27)
            return []
        with patch("main.Telegram.identify", return_value="ExampleBot"), \
                patch("main.Telegram.poll", side_effect=replace_token), self.assertRaises(SetupError):
            main.run(self.root)
        self.assertFalse((self.root / ".reseller/activate.txt").exists())
        with locked(self.root):
            config = load(self.root, allow_missing_owner=True)
            (self.root / ".reseller/state.json").write_text("{}")
            with self.assertRaises(SetupError):
                main.confirm_owner(self.root, config, OWNER)

    def test_setup_only_id_in_private_chat_until_owner_sets_dotenv(self):
        del os.environ["OWNER_ID"]
        directory = self.root / ".reseller"
        visitor = {"chat": {"type": "private", "id": BUYER}, "text": "/id",
                   "from": {"id": BUYER, "is_bot": False}}
        owner = {"chat": {"type": "private", "id": OWNER}, "text": "/id",
                 "from": {"id": OWNER, "is_bot": False}}
        messages = [
            visitor,
            visitor | {"text": "/start"},
            visitor | {"text": "/id 72"},
            visitor | {"forward_origin": {}},
            visitor | {"chat": {"type": "group", "id": BUYER}},
            visitor | {"from": {"id": OWNER}},
            visitor | {"from": {"id": BUYER, "is_bot": True}},
            visitor | {"sender_chat": {}},
            owner,
        ]
        sent = []

        def local(host, path, body, **kwargs):
            self.assertEqual(host, TELEGRAM)
            self.assertFalse((directory / "state.json").exists())
            if path.endswith("/getMe"):
                result = {"id": NUMBER, "is_bot": True, "username": "ExampleBot"}
            elif path.endswith("/getWebhookInfo"):
                result = {"url": ""}
            elif path.endswith("/getUpdates"):
                self.assertEqual(body["allowed_updates"], ["message", "callback_query"])
                result = [{"message": message, "update_id": index}
                          for index, message in enumerate(messages, start=1)]
            else:
                self.assertTrue(path.endswith("/sendMessage"))
                uid = body["chat_id"]
                self.assertEqual(body["text"], f"Telegram ID · <code>{uid}</code>")
                self.assertNotIn("reply_markup", body)
                sent.append(uid)
                if uid == OWNER:
                    (self.root / ".env").write_text(f"OWNER_ID={OWNER}\n")
                result = {}
            return {"ok": True, "result": result}

        with patch("main.sys.stdin.isatty", return_value=False), patch("src.api.request", side_effect=local), \
                patch.object(Bot, "run") as run:
            main.run(self.root)
            run.assert_called_once_with("ExampleBot")
        self.assertEqual(sent, [BUYER, OWNER])
        self.assertEqual(self.state().data["owner"], OWNER)
        self.assertEqual(self.state().data["offset"], len(messages) + 1)
        self.assertNotIn(self.token, self.output.getvalue())
        self.assertFalse((directory / "console.json").exists())

    def test_secure_owner_input_continues_in_same_process(self):
        del os.environ["OWNER_ID"]
        replied = threading.Event()
        msg = {"chat": {"id": BUYER, "type": "private"}, "from": {"id": BUYER}, "text": "/id"}

        def poll(offset, **kwargs):
            if offset == 0:
                return [{"message": msg, "update_id": 1}]
            replied.wait(0.01)
            return []

        def secure_input(label):
            self.assertTrue(replied.wait(2))
            return str(OWNER)

        with patch("main.sys.stdin.isatty", return_value=True), patch("main.Telegram.identify") as identify, \
                patch("main.Telegram.poll", side_effect=poll), patch.object(Bot, "run") as run, \
                patch("main.Telegram.telegram", side_effect=lambda *a, **k: replied.set()), \
                patch("src.config.getpass.getpass", side_effect=secure_input):
            identify.return_value = "ExampleBot"
            main.run(self.root, manual_owner=True)
            run.assert_called_once()
        self.assertEqual(load(self.root), self.config)
        self.assertEqual(self.state().data["owner"], OWNER)
        saved = json.loads((self.root / ".reseller/console.json").read_text())
        self.assertEqual(saved, {"OWNER_ID": str(OWNER)})

    def test_no_owner_reassignment_on_restart(self):
        previous = self.state().data
        del os.environ["OWNER_ID"]
        with patch("src.api.request") as request, self.assertRaises(SetupError):
            main.run(self.root)
        request.assert_not_called()
        self.assertEqual(self.state().data, previous)

    def correct_draft(self, *, store=SHOP):
        state = self.state()
        state.update(store=store, offset=48, seen_pairs=[secrets.token_hex(32)])
        os.environ["OWNER_ID"] = str(BUYER)
        reply = dict(ok=True, verified=False, bot_id=NUMBER, owner_id=BUYER, store=SHOP)
        return state.data, reply

    def test_owner_typo_explicit_correction_only_same_install(self):
        old, reply = self.correct_draft()
        with patch("main.Telegram.identify", return_value="ExampleBot") as identify, \
                patch("src.api.request", return_value=reply) as send, patch.object(Bot, "run") as run:
            with self.assertRaisesRegex(SetupError, "--fix-owner"):
                main.run(self.root)
            send.assert_not_called()
            self.assertEqual(self.state().data, old)
            with patch("main.ROOT", self.root), patch("sys.argv", ["main.py", "--fix-owner"]):
                self.assertEqual(main.main(), 0)
            send.assert_called_once_with(PLATFORM, "/v1/install/owner", {
                "bot_id": NUMBER, "store": SHOP, "previous_owner_id": OWNER, "owner_id": BUYER,
            }, key=old["key"])
            run.assert_called_once_with("ExampleBot")
            self.assertEqual(identify.call_count, 2)
            self.config = load(self.root)
            self.assertEqual(self.state().data, old | {"owner": BUYER})
            main.run(self.root)
            main.run(self.root, fix_owner=True)
            self.assertEqual(send.call_count, 1)
        self.assertNotIn(self.token, repr(send.call_args_list))
        self.assertNotIn(self.token, self.output.getvalue())
        self.assertNotIn(old["key"], self.output.getvalue())

    def test_correct_draft_failures_never_overwrite_local_owner(self):
        old, reply = self.correct_draft()
        wrong = [
            {"owner_id": OWNER}, {"bot_id": NUMBER + 1}, {"store": "b" * 32},
            {"ok": 1}, {"verified": True}, {"verified": 0}, {"store": None},
        ]
        denied = [RemoteError("Proxy Soxy", 403, revoked=True), RemoteError("Proxy Soxy", 409),
                  RemoteError("Proxy Soxy", 404, missing=True)]
        responses = denied + [reply | change for change in wrong] + [{"ok": True}]
        with patch("main.Telegram.identify", return_value="ExampleBot"), patch.object(Bot, "run") as run:
            for outcome in responses:
                with patch("src.api.request", side_effect=[outcome]) as send, self.assertRaises(SetupError):
                    main.run(self.root, fix_owner=True)
                self.assertEqual(send.call_count, 1)
                self.assertEqual(self.state().data, old)
            run.assert_not_called()

    def test_fix_owner_requires_original_bot_state_and_verified_telegram(self):
        with patch("main.Telegram.identify", return_value="ExampleBot"), patch("src.api.request") as send:
            with self.assertRaises(SetupError):
                main.run(self.root, fix_owner=True)
            self.assertFalse((self.root / ".reseller" / "state.json").exists())
            old, _ = self.correct_draft()
            with self.assertRaises(SetupError):
                main.run(self.root, fix_owner=True, rotate=True)
            with patch.dict(os.environ, {"BOT_TOKEN": "916:" + secrets.token_urlsafe(27)}):
                with self.assertRaises(SetupError):
                    main.run(self.root, fix_owner=True)
            send.assert_not_called()
        with patch("src.api.request", side_effect=RemoteError("Telegram", 401)) as send:
            with self.assertRaisesRegex(SetupError, "BOT_TOKEN"):
                main.run(self.root, fix_owner=True)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(send.call_args.args[0], TELEGRAM)
        self.assertEqual(self.state().data, old)

    def test_fix_owner_timeout_preserves_key_until_confirmed(self):
        old, reply = self.correct_draft()
        def waiting(seconds):
            checkpoint = self.root / ".reseller" / "state.json"
            self.assertEqual(json.loads(checkpoint.read_text()), old)
        with patch("main.Telegram.identify", return_value="ExampleBot"), patch.object(Bot, "run") as run, \
                patch("main.time.sleep", side_effect=waiting), \
                patch("src.api.request", side_effect=[RemoteError("Proxy Soxy"), reply]) as send:
            main.run(self.root, fix_owner=True)
        self.assertEqual(send.call_args_list[0], send.call_args_list[1])
        self.assertEqual(send.call_count, 2)
        run.assert_called_once()
        self.config = load(self.root)
        self.assertEqual(self.state().data, old | {"owner": BUYER})

    def test_unrecorded_installation_correction_requires_exact_not_found(self):
        old, _ = self.correct_draft(store="")
        with patch("main.Telegram.identify", return_value="ExampleBot"), patch.object(Bot, "run") as run, \
                patch("src.api.http.client.HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value
            response.getheader.return_value = ""
            response.status = 404
            for body in (b"not found", b'{"error":"other"}', b'{"error":"not_found","detail":true}'):
                response.read.return_value = body
                with self.assertRaises(SetupError):
                    main.run(self.root, fix_owner=True)
                self.assertEqual(self.state().data, old)
            run.assert_not_called()
            response.read.side_effect = [b'{"error":"not_found"}',
                json.dumps(dict(store=SHOP, status="pending", verified=False)).encode()]
            response.status = 404
            def prepare(method, path, body, headers):
                self.assertEqual(headers["Authorization"], "Bearer " + old["key"])
                self.assertNotIn(self.token, body.decode())
                if path == "/v1/install":
                    self.assertEqual(json.loads(body)["owner_id"], BUYER)
                    response.status = 200
            https.return_value.request.side_effect = prepare
            main.run(self.root, fix_owner=True)
            calls = https.return_value.request.call_args_list
            self.assertEqual([x.args[1] for x in calls], ["/v1/install/owner"] * 4 + ["/v1/install"])
            run.assert_called_once()
        self.config = load(self.root)
        self.assertEqual(self.state().data, old | {"owner": BUYER, "store": SHOP})

    def offer(self, bot):
        grant = secrets.token_hex(16)
        info = {"store": SHOP, "status": "pending", "verified": False, "pair": grant}
        with patch("src.api.request", side_effect=[info, {"ok": True, "result": {"message_id": 94}},
                                                   info]) as call:
            bot.refresh()
            bot.refresh()
        self.assertEqual(call.call_count, 3)
        install, send, again = call.call_args_list
        self.assertEqual(install, again)
        self.assertEqual(install.args[0], PLATFORM)
        self.assertNotIn(self.token, repr(install))
        self.assertEqual(send.args[0], TELEGRAM)
        self.assertTrue(send.args[1].endswith("/sendMessage"))
        body = send.args[2]
        self.assertEqual(body["chat_id"], OWNER)
        self.assertNotIn(self.token, repr(body))
        self.assertNotIn(grant, repr(body))
        self.assertIn("reseller.soxydata.com", body["text"])
        confirm, cancel = (row[0] for row in body["reply_markup"]["inline_keyboard"])
        self.assertEqual(confirm["text"], "Передать токен Proxy Soxy · Send token")
        self.assertLessEqual(len(confirm["callback_data"]), 64)
        query = {"id": "test", "from": {"id": OWNER, "is_bot": False},
                 "message": {"chat": {"id": OWNER, "type": "private"}, "message_id": 94},
                 "data": confirm["callback_data"]}
        return info, query, query | {"data": cancel["callback_data"]}

    def test_pair_only_from_matching_private_owner_callback(self):
        bot = self.bot()
        info, query, _ = self.offer(bot)
        msg = query["message"]
        invalid = [
            {"from": {"id": BUYER}},
            {"from": {"id": OWNER, "is_bot": True}},
            {"message": msg | {"chat": {"id": BUYER, "type": "private"}}},
            {"message": msg | {"chat": {"id": OWNER, "type": "group"}}},
            {"message": msg | {"message_id": 95}},
            {"inline_message_id": "unexpected"},
            {"data": "allow:" + secrets.token_hex(16)},
            {"data": "allow:" + info["pair"]},
            {"data": self.token},
        ]
        with patch("src.api.request") as call:
            for change in invalid:
                bot.callback(query | change)
            bot.command(msg | {"from": query["from"], "text": query["data"]})
            self.assertTrue(bot.commands.empty())
            call.assert_not_called()
        ok = {"ok": True, "result": True}
        updates = [{"update_id": 1, "callback_query": query}, {"update_id": 2, "callback_query": query}]
        with patch("src.api.request", side_effect=[{"ok": True, "result": updates}, ok, {"ok": True}, ok]) as call:
            bot.poll()
            bot.reply()
            bot.reply()
        poll, answer, post, edit = call.call_args_list
        self.assertIn("callback_query", poll.args[2]["allowed_updates"])
        self.assertTrue(answer.args[1].endswith("/answerCallbackQuery"))
        self.assertEqual(post.args, (PLATFORM, "/v1/pair", {"pair": info["pair"], "token": self.token}))
        self.assertEqual(post.kwargs["key"], bot.api.key)
        self.assertTrue(edit.args[1].endswith("/editMessageText"))
        links = edit.args[2]["reply_markup"]["inline_keyboard"]
        self.assertEqual([row[0]["web_app"]["url"] for row in links], [bot.shop.url(), bot.shop.url(True)])
        self.assertTrue(bot.shop.verified)
        self.assertFalse(bot.shop.active)
        self.assertFalse(bot.shop.pair)
        self.assertEqual(menu(bot.shop, OWNER, OWNER, False, "/start")[1][0][0]["text"], "Открыть магазин")
        for data in (answer.args[2], edit.args[2], self.output.getvalue(), bot.state.path.read_text(), repr(bot.shop)):
            self.assertNotIn(self.token, str(data))
            self.assertNotIn(info["pair"], str(data))

    def test_refresh_started_before_pair_cannot_hide_new_owner_menu(self):
        bot = self.bot()
        info, query, _ = self.offer(bot)
        old = bot.shop

        def delayed_snapshot(username):
            bot.callback(query)
            return old

        with patch.object(bot.api, "telegram"), patch.object(bot.api, "pair", return_value=True), \
                patch.object(bot.api, "install", side_effect=delayed_snapshot):
            bot.refresh()
        self.assertTrue(bot.shop.verified)
        self.assertFalse(bot.shop.active)
        self.assertFalse(bot.shop.pair)
        with patch("src.api.request", return_value=info | {"pair": ""}):
            bot.refresh()
        self.assertFalse(bot.shop.verified)

    def test_cancel_expiry_restart_and_replaced_pair_are_final(self):
        bot = self.bot()
        info, query, cancel = self.offer(bot)
        with patch.object(bot.api, "telegram"), patch.object(bot.api, "pair") as post:
            bot.callback(cancel)
            bot.callback(query)
            post.assert_not_called()
        with patch("src.api.request", return_value=info) as call:
            bot = self.bot()
            bot.refresh()
            bot.callback(query)
            call.assert_called_once()
        info, query, _ = self.offer(bot)
        with patch("src.bot.monotonic", return_value=bot.confirmation.expires), \
                patch.object(bot.api, "telegram"), patch.object(bot.api, "pair") as post:
            bot.callback(query)
            post.assert_not_called()
        _, old, _ = self.offer(bot)
        _, current, _ = self.offer(bot)
        with patch("src.api.request", return_value=info | {"store": "c" * 32}) as call:
            bot.callback(old)
            with self.assertRaises(SetupError):
                bot.refresh()
            bot.callback(current)
            call.assert_called_once()

    def test_pair_lost_response_never_resubmits_or_logs_token(self):
        bot = self.bot()
        info, query, _ = self.offer(bot)
        with patch.object(bot.api, "telegram") as telegram, \
                patch("src.api.request", side_effect=RemoteError("Proxy Soxy")) as post:
            bot.callback(query)
            bot.callback(query)
            post.assert_called_once()
            self.assertNotIn(self.token, repr(telegram.call_args_list))
            self.assertNotIn(self.token, self.output.getvalue())
        with patch("src.api.request", return_value=info) as request:
            bot = self.bot()
            bot.refresh()
            bot.callback(query)
            request.assert_called_once()

    def test_concurrent_clicks_consume_one_confirmation(self):
        bot = self.bot()
        _, query, _ = self.offer(bot)
        with patch.object(bot.api, "telegram"), patch.object(bot.api, "pair", return_value=True) as post:
            workers = [threading.Thread(target=bot.callback, args=(query,)) for _ in range(8)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join()
            post.assert_called_once()

    def test_bad_offers_and_uncertain_send_never_arm_consent(self):
        bot = self.bot()
        info = {"store": SHOP, "status": "pending", "verified": False}
        for pair in (None, {}, "A" * 32, "1" * 31, "f" * 33):
            with patch("src.api.request", return_value=info | {"pair": pair}) as call:
                bot.refresh()
                call.assert_called_once()
                self.assertIsNone(bot.confirmation)
        grant = info | {"pair": secrets.token_hex(16)}
        with patch("src.api.request", side_effect=[grant, RemoteError("Telegram"), grant]) as call:
            with self.assertRaises(RemoteError):
                bot.refresh()
            bot.refresh()
            self.assertEqual(call.call_count, 3)
            self.assertIsNone(bot.confirmation)

    def test_installation_change_during_confirmation_blocks_transfer(self):
        bot = self.bot()
        info, query, _ = self.offer(bot)

        def switch(method, *args, **kwargs):
            if method == "answerCallbackQuery":
                with patch("src.api.request", return_value=info | {"store": "b" * 32}):
                    with self.assertRaises(SetupError):
                        bot.refresh()

        with patch.object(bot.api, "telegram", side_effect=switch), patch.object(bot.api, "pair") as post:
            bot.callback(query)
            post.assert_not_called()
