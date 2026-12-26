"""Проверки HTTP через локальный стенд. Telegram, реальные платежи и закупки не используются."""

import http.client
import io
import json
import secrets
import time
import traceback
import unittest
from collections import deque
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock, patch
from uuid import uuid4

from soxy_store.client import APIError, Client


class ClientTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = []
        cls.responses = deque()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                size = int(self.headers.get("Content-Length", 0))
                payload = json.loads(self.rfile.read(size)) if size else None
                cls.requests.append((self.command, self.path, self.headers, payload))
                status, result = cls.responses.popleft()
                body = result if isinstance(result, bytes) else json.dumps(result).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                if status in (301, 302, 307, 308):
                    self.send_header("Location", cls.base + "/unexpected")
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.base = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)

    def setUp(self):
        self.requests.clear()
        self.responses.clear()
        self.buyer = "tg_123"
        self.key = secrets.token_urlsafe()
        self.client = Client(self.base + "/", self.key)
        self.oid = uuid4().hex
        self.order = {
            "id": self.oid,
            "buyer_id": self.buyer,
            "amount_minor": 3500,
            "currency": "RUB",
            "state": "awaiting_payment",
            "selection": {},
            "expires_at": int(time.time()) + 180,
            "checkout_url": None,
        }

    def answer(self, data, status=200):
        self.responses.append((status, data))

    def test_address_token_deadline_and_identifiers(self):
        for url in (
            "http://example.org",
            "http://localhost",
            "http://127.0.0.1.example.org",
            "http://127.1",
            "http://0.0.0.0",
            "https://a@b",
            "https://a:0",
            "https://a:65536",
            "http://[::2]",
            "/host",
            "https://host?key=value",
            "https://host#",
            "https://host/../v1",
            "https://host/v1/",
            "https://host/\n",
            "https://host\\bad",
        ):
            with self.subTest(address=url), self.assertRaises(ValueError):
                Client(url, self.key)
        for url in (
            "https://store.example.org",
            "http://127.0.0.1:8080/",
            "http://[::1]:9090",
        ):
            self.assertNotIn(self.key, repr(Client(url, self.key)))
        for timeout in (0, -1, True, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                Client(self.base, self.key, timeout=timeout)
        for token in ("", "a\r\nb", "a b"):
            with self.assertRaises(ValueError):
                Client(self.base, token)
        with self.assertRaises(ValueError):
            self.client.order("../account", self.buyer)
        with self.assertRaises(ValueError):
            self.client.checkout(self.oid, self.buyer, checkout_url="http://example.org/payment")
        with self.assertRaises(ValueError):
            self.client.create_order(self.buyer, idempotency_key="new", country="RU", days=30)
        with self.assertRaises(ValueError):
            self.client.settle(self.oid, self.buyer, amount_minor=True, reference="abc")
        self.assertEqual(self.requests, [])

    def test_session_catalog_account_and_proxies(self):
        url = "https://store.example.org/widget/#token=" + secrets.token_urlsafe()
        session = {"url": url, "expires_at": int(time.time()) + 120}
        catalog = {
            "items": [
                {
                    "country": "RU",
                    "days": 30,
                    "max_count": 100,
                    "udp": True,
                    "price_minor": 2000,
                }
            ]
        }
        profile = {"currency": "RUB", "balance_minor": 5000}
        proxies = {
            "items": [
                {
                    "id": uuid4().hex,
                    "country": "RU",
                    "expires_at": 2000000000,
                    "udp_until": None,
                    "http": "example.invalid",
                    "socks5": "example.invalid",
                }
            ]
        }
        for reply in (session, catalog, profile, proxies):
            self.answer(reply)
        self.assertEqual(self.client.session(self.buyer), session)
        self.assertEqual(self.client.catalog(), catalog)
        self.assertEqual(self.client.account(), profile)
        self.assertEqual(self.client.proxies(self.buyer), proxies)
        self.assertEqual(
            [(m, p) for m, p, _, _ in self.requests],
            [
                ("POST", "/v1/sessions"),
                ("GET", "/v1/catalog"),
                ("GET", "/v1/account"),
                ("GET", "/v1/proxies?buyer_id=tg_123"),
            ],
        )
        self.assertEqual(
            self.requests[0][-1],
            {"buyer_id": self.buyer, "origin": "", "language": "ru"},
        )
        for _, path, headers, body in self.requests:
            self.assertEqual(headers["Authorization"], "Bearer " + self.key)
            self.assertNotIn(self.key, path + str(body))
            self.assertNotIn("Idempotency-Key", headers)

    def test_purchase_renew_udp_and_reuse_original_idempotency_key(self):
        ids = [uuid4().hex, uuid4().hex]
        for selection in (
            {"kind": "purchase", "country": "RU", "count": 2, "days": 30, "udp": True},
            {"kind": "renew", "proxy_ids": ids, "days": 7},
            {"kind": "udp", "proxy_ids": ids},
            {"kind": "udp", "proxy_ids": ids, "udp_mode": "extend"},
        ):
            key = uuid4()
            for reuse in (key, str(key)):
                self.answer(self.order, 201)
                result = self.client.create_order(self.buyer, idempotency_key=reuse, **selection)
                self.assertEqual(result, self.order)
                method, path, headers, body = self.requests[-1]
                self.assertEqual(
                    (method, path, headers["Idempotency-Key"]),
                    ("POST", "/v1/orders", str(key)),
                )
                self.assertEqual(body, dict(selection, buyer_id=self.buyer))

    def test_transport_debug_does_not_log_credentials(self):
        output = io.StringIO()
        self.answer(self.order)
        with (
            patch.object(http.client.HTTPConnection, "debuglevel", 1),
            redirect_stdout(output),
        ):
            self.client.order(self.oid, self.buyer)
        self.assertEqual(output.getvalue(), "")

    def test_order_filters_cursor_and_scope_checks(self):
        self.answer(self.order)
        self.assertEqual(self.client.order(self.oid, self.buyer), self.order)
        for query, options in [
            ("", {}),
            ("?state=awaiting_payment", {"state": "awaiting_payment"}),
            (
                "?buyer_id=tg_123&state=awaiting_payment&after=52",
                {"buyer_id": self.buyer, "state": "awaiting_payment", "after": 52},
            ),
        ]:
            self.answer({"items": [self.order], "next": 51})
            self.assertEqual(self.client.orders(**options)["next"], 51)
            self.assertEqual(self.requests[-1][1], "/v1/orders" + query)
        self.answer({"items": [self.order]})
        with self.assertRaises(APIError):
            self.client.orders("tg_456")
        for changed in (
            {"id": uuid4().hex},
            {"buyer_id": "tg_456"},
            {"amount_minor": True},
            {"currency": "USD"},
        ):
            self.answer(dict(self.order, **changed))
            with self.assertRaises(APIError):
                self.client.order(self.oid, self.buyer)

    def test_checkout_cancel_settle_recover_payloads(self):
        for action, args in (
            ("checkout", {"checkout_url": "https://pay.example.org/form?id=1"}),
            ("cancel", {}),
            ("settle", {"reference": uuid4().hex, "amount_minor": 3500}),
            ("recover", {}),
        ):
            self.answer(self.order)
            result = getattr(self.client, action)(self.oid, self.buyer, **args)
            self.assertEqual(result, self.order)
            method, path, headers, body = self.requests[-1]
            self.assertEqual((method, path), ("POST", f"/v1/orders/{self.oid}/{action}"))
            self.assertNotIn("Idempotency-Key", headers)
            expected = dict(args, buyer_id=self.buyer)
            if action == "settle":
                expected["currency"] = "RUB"
            self.assertEqual(body, expected)

    def test_redirect_errors_and_private_data(self):
        for status, body, expected in [
            (307, {}, "redirect"),
            (401, {"error": "unauthorized"}, "unauthorized"),
            (409, {"error": "no_stock", "detail": self.key}, "no_stock"),
            (
                500,
                {"error": "https://store.example.org/widget/#token=" + self.key},
                "invalid_response",
            ),
            (502, (self.buyer + self.key).encode(), "invalid_response"),
            (200, [], "invalid_response"),
        ]:
            self.answer(body, status)
            count = len(self.requests)
            with self.assertRaises(APIError) as caught:
                self.client.session(self.buyer)
            error = caught.exception
            self.assertEqual((error.status, error.code), (status, expected))
            self.assertEqual(len(self.requests), count + 1)
            for value in (self.key, self.buyer, "#token"):
                self.assertNotIn(value, str(error) + repr(error))

    def test_transport_timeout_never_repeats_a_write(self):
        private = f"{self.buyer} #token={self.key}"
        with patch.object(
            http.client.HTTPConnection, "request", side_effect=TimeoutError(private)
        ) as request:
            try:
                self.client.settle(self.oid, self.buyer, reference=uuid4().hex, amount_minor=3500)
            except APIError as error:
                self.assertEqual(error.status, 0)
                self.assertNotIn(private, traceback.format_exc())
            else:
                self.fail("Ожидалась ошибка транспорта")
            self.assertEqual(request.call_count, 1)


class TelegramExample(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        try:
            from examples import telegram_bot
        except ModuleNotFoundError as e:
            if e.name == "aiogram":
                self.skipTest("Установите aiogram 3 для проверки примера Telegram")
            raise
        self.bot = telegram_bot
        self.client = Mock(spec=Client)
        self.billing = Mock(spec=telegram_bot.Billing)
        self.order = {
            "id": uuid4().hex,
            "buyer_id": "tg_456",
            "state": "awaiting_payment",
            "currency": "RUB",
            "amount_minor": 3500,
            "expires_at": int(time.time()) + 120,
            "checkout_url": None,
        }
        self.args = {
            "order_id": self.order["id"],
            "buyer_id": self.order["buyer_id"],
            "displayed": 3500,
        }
        self.order["wholesale_minor"] = 2800
        self.client.account.return_value = {"balance_minor": 8000, "worker_ready": True}
        self.client.order.return_value = self.order

    async def test_confirmation_rechecks_state_expiry_and_merchant_amount(self):
        self.assertEqual(len(self.bot.router(self.client, self.billing).message.handlers), 2)
        for change in (
            {"amount_minor": 3501},
            {"state": "processing"},
            {"state": "issued"},
            {"checkout_url": "https://pay.example.org"},
            {"expires_at": 1},
        ):
            self.client.order.return_value = dict(self.order, **change)
            await self.bot._pay(self.client, self.billing, **self.args)
        self.billing.debit_once.assert_not_called()
        self.client.settle.assert_not_called()

    async def test_recover_after_lost_reply_without_second_charge(self):
        ref = uuid4().hex
        self.billing.debit_once.return_value = ref
        self.client.settle.side_effect = [
            APIError(0, "transport"),
            dict(self.order, state="processing"),
        ]
        with self.assertRaises(APIError):
            await self.bot._pay(self.client, self.billing, **self.args)
        self.client.order.return_value = dict(self.order, state="processing")
        self.client.recover.return_value = dict(self.order, state="issued")
        result = await self.bot.settle_verified(
            self.client,
            order_id=self.order["id"],
            buyer_id="tg_456",
            currency="RUB",
            amount_minor=3500,
            reference=ref,
        )
        self.assertEqual(result["state"], "issued")
        self.assertEqual(self.client.settle.call_count, 2)
        self.assertEqual(self.client.settle.call_args_list[0], self.client.settle.call_args_list[1])
        self.client.settle.assert_called_with(
            self.order["id"], "tg_456", amount_minor=3500, currency="RUB", reference=ref
        )
        self.billing.debit_once.assert_awaited_once()
        self.client.recover.assert_called_once_with(self.order["id"], "tg_456")

    async def test_payment_arriving_after_expiry_is_recorded_for_review(self):
        self.client.order.return_value = dict(self.order, state="expired", expires_at=1)
        self.client.settle.return_value = dict(self.order, state="review")
        result = await self.bot.settle_verified(
            self.client,
            order_id=self.order["id"],
            buyer_id="tg_456",
            currency="RUB",
            amount_minor=3500,
            reference=uuid4().hex,
        )
        self.assertEqual(result["state"], "review")
        self.client.settle.assert_called_once()
        self.client.recover.assert_not_called()
        self.billing.debit_once.assert_not_called()
