from __future__ import annotations

import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from flask import Flask
from werkzeug.serving import WSGIRequestHandler, make_server

from examples.wallet import Wallet
from examples.website import attach
from soxy_store import APIError, Client
from soxy_store.provider import UpstreamError
from soxy_store.server import create_app
from soxy_store.store import Store, StoreError

PRODUCT = {"kind": "purchase", "country": "RU", "count": 1, "days": 30, "udp": False}
SITE = "https://shop.example"
PUBLIC = "https://proxy.example"


class Supplier:
    def __init__(self):
        self.now = int(time.time())
        self.user = "one"
        self.quotes, self.operations, self.inventory = {}, {}, {}
        self.calls = []
        self.failure = ""
        self.available = 200000
        self.lock = threading.Lock()

    def identity(self):
        return self.user

    def balance(self):
        return self.available

    def catalog(self):
        return [dict(country="RU", days=30, max_count=100, udp=True, cost_minor=1600)]

    def quote(self, target, ref):
        cost = (3100 if target.get("udp") else 1600) * target.get("count", 1)
        q = uuid4().hex
        self.quotes[q] = target, ref, cost
        return dict(quote_id=q, cost_minor=cost, expires_at=self.now + 120)

    def confirm(self, q, idem):
        with self.lock:
            self.calls.append((q, idem))
            if self.failure == "before":
                raise UpstreamError()
            target, ref, cost = self.quotes[q]
            if idem not in self.operations:
                declined = self.failure == "declined"
                ids = target.get("proxy_ids") or [uuid4().hex for _ in range(target["count"])]
                state = "DEBIT_UNKNOWN" if self.failure == "unknown" else "COMPLETED"
                self.operations[idem] = dict(
                    operation_id=idem,
                    state="DECLINED" if declined else state,
                    kind=target["kind"],
                    proxy_ids=[] if declined else ids,
                    needs_attention=False,
                    quote_id=q,
                    cost_minor=cost,
                    customer_ref=ref,
                )
                if not declined:
                    for pid in ids:
                        self.inventory[pid] = ref
            if self.failure == "after":
                raise UpstreamError()
            if self.failure == "crash":
                raise SystemExit()
            changes = {
                "buyer": {"customer_ref": "another"},
                "cost": {"cost_minor": 1},
                "count": {"proxy_ids": []},
                "quote": {"quote_id": "another"},
                "attention": {"needs_attention": True},
            }
            return {**self.operations[idem], **changes.get(self.failure, {})}

    def operation(self, op):
        return self.operations[op]

    def reconcile(self, op):
        result = self.operations[op]
        if not self.failure:
            result["state"] = "COMPLETED"
        return result

    def proxies(self, ref):
        return [
            dict(
                id=i,
                country="RU",
                expires_at=self.now + 2000,
                udp_until=None,
                http="example.org:3130:user:pass",
                socks5="example.org:1081:user:pass",
            )
            for i, owner in self.inventory.items()
            if owner == ref
        ]


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "db"
        self.vendor = Supplier()
        self.s = self.reopen()
        self.env = dict(
            SOXY_PUBLIC_URL=PUBLIC,
            SOXY_STORE_TOKEN=secrets.token_urlsafe(),
            SOXY_EMBED_ORIGINS=SITE,
            SOXY_CHECKOUT_ORIGINS="https://pay.example",
        )
        self.app = create_app(self.s, self.env)
        self.http = self.app.test_client()
        self.admin = {"Authorization": "Bearer " + self.env["SOXY_STORE_TOKEN"]}

    def reopen(self):
        return Store(self.path, self.vendor, clock=lambda: self.vendor.now)

    def order(self, buyer="a", product=PRODUCT):
        return self.s.create(buyer, uuid4().hex, product)

    def settle(self, order, ref=None):
        return self.s.settle(
            order["buyer_id"], order["id"], ref or "wallet:" + order["id"], order["amount_minor"], "RUB"
        )

    def test_api_authorization(self):
        made = self.http.post("/v1/sessions", headers=self.admin, json=dict(buyer_id="a", origin=SITE))
        self.assertEqual(made.status_code, 200)
        token = made.json["url"].split("#token=")[1]
        headers = {"Authorization": "Bearer " + token}
        self.assertEqual(self.http.get("/v1/session", headers=headers).json["origin"], SITE)
        self.assertEqual(self.http.get("/v1/catalog").status_code, 401)
        self.assertEqual(self.http.get("/v1/account", headers=headers).status_code, 403)
        self.assertEqual(self.http.get("/v1/proxies?buyer_id=b", headers=headers).status_code, 403)
        self.assertEqual(self.http.post("/v1/orders", headers=headers, json=PRODUCT).status_code, 400)
        headers["Idempotency-Key"] = uuid4().hex
        for extra in [
            dict(amount_minor=1),
            dict(count=True),
            dict(country=""),
            dict(udp=1),
            dict(buyer_id="b"),
        ]:
            self.assertGreaterEqual(
                self.http.post("/v1/orders", headers=headers, json={**PRODUCT, **extra}).status_code, 400
            )
        r = self.http.post("/v1/orders", json=PRODUCT, headers=headers)
        self.assertEqual(r.json["amount_minor"], 1920)
        self.assertFalse({"buyer_id", "cost", "quote", "request_key", "reference"} & r.json.keys())
        for action in ("cancel", "checkout", "recover", "settle"):
            resp = self.http.post("/v1/orders/" + r.json["id"] + "/" + action, json={}, headers=headers)
            self.assertEqual(resp.status_code, 403)
        self.assertEqual(
            self.http.get("/v1/orders/" + self.order("b")["id"], headers=headers).status_code, 404
        )
        self.assertEqual(self.http.get("/v1/orders", headers=headers).json["items"], [r.json])
        self.assertEqual(self.vendor.calls, [])
        self.vendor.now += 900
        self.assertEqual(self.http.get("/v1/session", headers=headers).status_code, 401)

    def test_origins(self):
        self.assertEqual(
            self.http.post(
                "/v1/sessions", headers=self.admin, json=dict(buyer_id="a", origin=SITE + ".example")
            ).status_code,
            403,
        )
        r = self.http.get("/widget/")
        self.assertIn(SITE, r.headers["Content-Security-Policy"])
        self.assertIn("no-store", r.headers["Cache-Control"])
        r.close()
        path = "/v1/orders/" + self.order()["id"] + "/checkout"
        for link in (
            "http://pay.example",
            "https://pay.example@fake.example",
            "https://pay.example.evil",
            "javascript:alert(1)",
            "https://pay.example\\@evil.example",
        ):
            self.assertGreaterEqual(
                self.http.post(
                    path, headers=self.admin, json=dict(buyer_id="a", checkout_url=link)
                ).status_code,
                400,
            )
        link = "https://pay.example/invoice"
        self.assertEqual(
            self.http.post(path, headers=self.admin, json=dict(buyer_id="a", checkout_url=link)).json[
                "checkout_url"
            ],
            link,
        )
        self.vendor.now += 110
        self.assertIsNone(self.s.orders(state="expired")["items"][0]["checkout_url"])

    def test_safety_and_duplicate(self):
        o = self.s.create("a", "requested", PRODUCT)
        self.assertEqual(self.s.create("a", "requested", PRODUCT), o)
        with self.assertRaisesRegex(StoreError, "idempotency_conflict"):
            self.s.create("a", "requested", dict(PRODUCT, count=2))
        for amt, currency in [(1, "RUB"), (1920, "USD")]:
            with self.assertRaisesRegex(StoreError, "payment_mismatch"):
                self.s.settle("a", o["id"], currency, amt, currency)
        self.assertFalse(self.s.drain())
        self.assertEqual(self.settle(o, "one")["state"], "processing")
        for sale, ref in [(o, "two"), (self.order("b"), "one")]:
            with self.assertRaises(StoreError):
                self.settle(sale, ref)
        with self.assertRaises(StoreError):
            self.s.cancel("a", o["id"])
        self.s.drain()
        self.assertEqual(self.settle(o, "one")["state"], "issued")
        self.assertEqual(len(self.vendor.calls), 1)
        self.assertEqual(self.s.proxies("b")["items"], [])

    def test_concurrent_payment_and_recovery(self):
        o = self.order()
        stores = [self.reopen() for _ in range(4)]

        def pay(i):
            stores[i % 4].settle("a", o["id"], "same", 1920, "RUB")
            stores[i % 4].drain()

        with ThreadPoolExecutor(max_workers=12) as pool:
            list(pool.map(pay, range(48)))
        self.assertEqual(len(self.vendor.calls), 1)
        self.assertEqual(len(self.s.proxies("a")["items"]), 1)

    def test_unknown_recovered(self):
        for fail in ("before", "after", "crash", "unknown"):
            o = self.order()
            self.settle(o)
            self.vendor.failure = fail
            if fail == "crash":
                with self.assertRaises(SystemExit):
                    self.s.drain()
            else:
                self.s.drain()
            self.assertEqual(self.s.get("a", o["id"])["state"], "processing")
            self.vendor.now += 151 if fail != "before" else 10
            self.vendor.failure = ""
            self.reopen().drain()
            self.assertEqual(self.s.get("a", o["id"])["state"], "issued")
        self.assertEqual(len(self.vendor.operations), 4)
        self.assertEqual(len(set(self.vendor.calls)), 4)
        self.assertEqual(len(self.s.proxies("a")["items"]), 4)

    def test_bad_evidence_quarantined(self):
        for fail in ("buyer", "count", "quote", "attention", "cost", "declined"):
            self.vendor.failure = fail
            o = self.order()
            self.settle(o)
            self.s.drain()
            expected = "declined" if fail == "declined" else "review"
            self.assertEqual(self.s.get("a", o["id"])["state"], expected)
            self.assertEqual(self.s.proxies("a")["items"], [])

    def test_assets_and_limits(self):
        o = self.order(product=dict(PRODUCT, count=2, udp=True))
        self.assertEqual(o["amount_minor"], 7440)
        self.settle(o)
        self.s.drain()
        ids = [row["id"] for row in self.s.proxies("a")["items"]]
        self.assertEqual(len(ids), 2)
        for opts in [dict(kind="renew", days=30), dict(kind="udp", udp_mode="extend")]:
            raw = dict(opts, proxy_ids=ids)
            with self.assertRaisesRegex(StoreError, "not_found"):
                self.order("b", raw)
            sale = self.order(product=raw)
            self.settle(sale)
            self.s.drain()
            self.assertEqual(sorted(self.s.get("a", sale["id"])["proxy_ids"]), sorted(ids))
        self.vendor.available = 0
        with self.assertRaisesRegex(StoreError, "insufficient_balance"):
            self.order()
        self.vendor.user = "different"
        with self.assertRaisesRegex(StoreError, "account_changed"):
            self.reopen().proxies("a")

    def test_expiry_and_cancellation(self):
        for when in ("cancelled", "expired", "after_payment"):
            order = self.order()
            if when == "cancelled":
                self.s.cancel("a", order["id"])
            elif when == "after_payment":
                self.settle(order)
            self.vendor.now += 111
            self.settle(order)
            self.reopen().drain()
            self.assertEqual(self.s.get("a", order["id"])["state"], "review")
        self.assertEqual(self.vendor.calls, [])

    def test_local_holds(self):
        self.vendor.available = 1600
        o = self.order()
        with self.assertRaisesRegex(StoreError, "insufficient_balance"):
            self.order("b")
        self.s.cancel("a", o["id"])
        self.assertEqual(self.order("b")["state"], "awaiting_payment")

    def sdk(self):
        class Quiet(WSGIRequestHandler):
            def log(self, *args):
                pass

        server = make_server("127.0.0.1", 0, self.app, request_handler=Quiet)
        t = threading.Thread(target=server.serve_forever)
        t.start()
        self.addCleanup(server.server_close)
        self.addCleanup(t.join)
        self.addCleanup(server.shutdown)
        return Client("http://127.0.0.1:" + str(server.server_port), self.env["SOXY_STORE_TOKEN"])

    def test_http_and_wallet(self):
        client = self.sdk()
        self.assertEqual(client.account()["balance_minor"], self.vendor.available)
        self.assertEqual(client.catalog()["items"][0]["price_minor"], 1920)
        wallet = Wallet(self.path.with_name("merchant.db"))
        site = Flask("merchant")
        site.secret_key = secrets.token_bytes()
        attach(site, client, wallet, website_origin=SITE, store_origin=PUBLIC)
        user = site.test_client()
        self.assertEqual(user.get("/store").status_code, 401)
        with user.session_transaction() as session:
            session["user_id"] = "a"
        response = user.get("/store")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(self.env["SOXY_STORE_TOKEN"].encode(), response.data)
        with user.session_transaction() as session:
            headers = {"Origin": SITE, "X-CSRF-Token": session["store_csrf"]}
        sale = client.create_order("web_a", idempotency_key=uuid4(), country="RU", days=30)
        payment = {"order_id": sale["id"], "amount_minor": sale["amount_minor"]}
        self.assertEqual(user.post("/store/pay", json=payment).status_code, 403)
        self.assertEqual(user.post("/store/pay", headers=headers, json=payment).status_code, 402)
        with closing(sqlite3.connect(wallet.path)) as db, db:
            db.execute("INSERT INTO wallets VALUES('web_a',2000)")
        self.assertEqual(user.post("/store/pay", headers=headers, json=payment).status_code, 200)
        self.assertEqual(user.post("/store/pay", headers=headers, json=payment).status_code, 409)
        self.assertEqual(wallet.flush(client), [])
        with closing(sqlite3.connect(wallet.path)) as db:
            self.assertEqual(db.execute("SELECT balance_minor FROM wallets").fetchone()[0], 80)
        self.reopen().drain()
        self.assertEqual(client.orders("web_a")["items"][0]["state"], "issued")
        self.assertEqual(len(client.proxies("web_a")["items"]), 1)
        self.assertEqual(client.recover(sale["id"], "web_a")["state"], "issued")
        with self.assertRaises(APIError):
            client.order(sale["id"], "web_b")

    def test_outbox_after_crash(self):
        wallet = Wallet(self.path.with_name("wallet"))
        with closing(sqlite3.connect(wallet.path)) as db, db:
            db.execute("INSERT INTO wallets VALUES('a',4000)")
        sale = self.order()

        def pay(i):
            return wallet.debit(
                order_id=sale["id"],
                buyer_id="a",
                amount_minor=sale["amount_minor"],
                currency="RUB",
                expires_at=sale["expires_at"],
            )

        with ThreadPoolExecutor(max_workers=10) as pool:
            self.assertEqual(len(set(pool.map(pay, range(16)))), 1)
        self.assertEqual(self.s.drain(), 0)
        self.assertEqual(Wallet(wallet.path).flush(self.sdk()), [])
        self.assertEqual(self.reopen().drain(), 1)
        self.assertEqual(self.s.get("a", sale["id"])["state"], "issued")
        self.assertEqual(len(self.vendor.calls), 1)

    def test_worker_outage_and_late_receipt(self):
        self.s.require_worker = True
        with self.assertRaisesRegex(StoreError, "worker_unavailable"):
            self.order()
        self.s.heartbeat()
        order = self.order()
        self.vendor.now += 35
        with self.assertRaisesRegex(StoreError, "worker_unavailable"):
            self.s.checkout("a", order["id"], "https://pay.example/invoice")
        self.settle(order)
        self.vendor.now += 120
        self.s.heartbeat()
        self.s.drain()
        self.assertEqual(self.s.get("a", order["id"])["state"], "review")
        self.assertFalse(self.vendor.calls)

    def test_stale_balance_race(self):
        self.vendor.available = 1600
        first = self.order()
        self.settle(first)

        def racing_balance():
            self.reopen().drain()
            return 1600

        self.vendor.balance = racing_balance
        with self.assertRaisesRegex(StoreError, "balance_changed"):
            self.order("b")

    def test_manual_reconcile_after_timeouts(self):
        sale = self.order()
        self.settle(sale)
        self.vendor.failure = "after"
        for _ in range(20):
            self.s.drain()
            self.vendor.now += 330
        self.assertEqual(self.s.get("a", sale["id"])["state"], "review")
        self.vendor.failure = ""
        self.assertEqual(self.reopen().recover("a", sale["id"])["state"], "issued")
        self.assertEqual(len(set(self.vendor.calls)), 1)

    def test_external_cashier(self):
        from dataclasses import replace
        from unittest.mock import Mock

        from examples.checkout import Invoice, prepare, verified_event

        client = self.sdk()
        gateway = Mock()
        gateway.name = "acquirer"
        gateway.account = "business"
        o = self.order()
        invoice = Invoice(
            uuid4().hex,
            gateway.account,
            o["id"],
            o["amount_minor"],
            "RUB",
            "pending",
            "https://pay.example/checkout",
            o["expires_at"] - 10,
        )
        gateway.issue.return_value = invoice
        bindings = {}

        def save(provider, account, invoice, order, buyer):
            bindings[provider, account, invoice] = order, buyer

        def callback():
            return verified_event(client, gateway, invoice.id, lambda *keys: bindings[keys])

        self.assertEqual(prepare(client, gateway, "a", o["id"], save)["checkout_url"], invoice.url)
        prepare(client, gateway, "a", o["id"], save)
        gateway.issue.assert_called_once()
        for bad in [
            dict(state="pending"),
            dict(amount_minor=1),
            dict(currency="USD"),
            dict(account="other"),
            dict(id=uuid4().hex),
            dict(order_id=uuid4().hex),
        ]:
            gateway.fetch.return_value = replace(replace(invoice, state="paid"), **bad)
            with self.assertRaises(ValueError):
                callback()
            self.assertFalse(self.s.drain())
        gateway.fetch.return_value = replace(invoice, state="paid")
        self.assertEqual(callback()["state"], "processing")
        self.assertEqual(self.s.drain(), 1)
        self.assertEqual(callback()["state"], "issued")
        self.assertEqual(len(self.vendor.calls), 1)
