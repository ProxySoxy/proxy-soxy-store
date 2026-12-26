"""Contract boundaries of the three launch modes. Entirely offline."""

from __future__ import annotations

import secrets
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from test_store import PRODUCT, PUBLIC, SITE, Supplier

from soxy_store import __version__
from soxy_store.server import configure, create_app
from soxy_store.store import Store, StoreError
from src import release


class Modes(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.home / "db"
        self.key = secrets.token_urlsafe(32)
        self.env = dict(
            SOXY_PUBLIC_URL=PUBLIC,
            SOXY_STORE_TOKEN=self.key,
            SOXY_API_KEY="fixture",
            SOXY_DATABASE=str(self.path),
            SOXY_EMBED_ORIGINS=SITE,
        )
        self.admin = {"Authorization": "Bearer " + self.key}
        self.supplier = Supplier()
        self.store = Store(self.path, self.supplier)
        self.token, _ = self.store.session("account", SITE, "en")
        self.buyer = {"Authorization": "Bearer " + self.token}

    def configured(self, **env):
        with patch("soxy_store.server.Provider", return_value=self.supplier):
            return configure({**self.env, **env})

    def test_only_merchant_api(self):
        api = create_app(self.store, {**self.env, "SOXY_WIDGET": "0"}).test_client()
        for path in ("/widget/", "/widget/embed.js", "/widget/shop.js", "/v1/session"):
            self.assertEqual(api.get(path, headers=self.buyer).status_code, 404)
        self.assertEqual(
            api.post("/v1/sessions", json={"buyer_id": "acct"}, headers=self.admin).status_code, 404
        )
        self.assertEqual(api.get("/v1/catalog", headers=self.buyer).status_code, 401)
        self.assertEqual(api.get("/v1/catalog", headers=self.admin).status_code, 200)
        result = api.post(
            "/v1/orders",
            headers={**self.admin, "Idempotency-Key": uuid4().hex},
            json=dict(PRODUCT, buyer_id="acct"),
        ).json
        self.assertEqual(result["state"], "awaiting_payment")
        self.assertFalse(self.supplier.calls)

    def test_brand(self):
        branding = dict(
            SOXY_TITLE="My Shop", SOXY_ACCENT="#5177aa", SOXY_LOGO_URL=PUBLIC + "/brand/logo.png"
        )
        c = create_app(self.store, {**self.env, **branding}).test_client()
        result = c.get("/v1/session", headers=self.buyer).json
        self.assertEqual((result["title"], result["accent"], result["logo_url"]), tuple(branding.values()))
        for change in (
            dict(SOXY_LOGO_URL=SITE + "/logo.png"),
            dict(SOXY_ACCENT="blue;"),
            dict(SOXY_WIDGET="false"),
        ):
            with self.assertRaises(StoreError):
                create_app(self.store, {**self.env, **change})

    def test_fixed_prices_and_filter(self):
        s = self.configured(SOXY_PRICES='{"RU/30":3500,"RU/30+udp":4900}', SOXY_COUNTRIES="RU")
        s.heartbeat()
        self.assertEqual(s.catalog()["items"][0]["price_minor"], 3500)
        a = s.create("a", "checkout", dict(PRODUCT, count=2))
        self.assertEqual(a["amount_minor"], 7000)
        self.assertEqual(s.create("a", "purchase2", dict(PRODUCT, udp=True))["amount_minor"], 4900)
        self.assertEqual(self.store.create("a", "checkout", dict(PRODUCT, count=2)), a)
        for cfg in (dict(SOXY_PRICES='{"RU/30":1}'), dict(SOXY_COUNTRIES="DE")):
            filtered = self.configured(**cfg)
            self.assertEqual(filtered.catalog()["items"], [])
            with self.assertRaisesRegex(StoreError, "product_unavailable"):
                filtered.create("a", "checkout3", PRODUCT)

    def test_bad_config(self):
        for v in ('{"RU/30":1,"RU/30":2}', "null", '{"RU/30":true}', '{"RU/0":30}', '{"RU/7":1.1}'):
            with self.assertRaises(StoreError):
                self.configured(SOXY_PRICES=v)
        with self.assertRaises(StoreError):
            self.configured(SOXY_COUNTRIES="FR,EUR")

    def test_custom_pricing_and_minimum_cost(self):
        priced = Store(self.path, self.supplier, pricing=lambda selection, cost, suggested: cost + 450)
        self.assertEqual(priced.catalog()["items"][0]["price_minor"], 2050)
        self.assertEqual(priced.create("a", "checkout", PRODUCT)["amount_minor"], 2050)
        unsafe = Store(self.path, self.supplier, pricing=lambda s, c, p: 1 if s.get("udp") else p)
        with self.assertRaisesRegex(StoreError, "price_below_cost"):
            unsafe.create("a", "checkout002", dict(PRODUCT, udp=True))
        self.assertFalse(self.supplier.calls)

    def test_separate_databases(self):
        other = Store(self.home / "second", self.supplier)
        for s in (self.store, other):
            o = s.create("a", "checkout", PRODUCT)
            s.settle("a", o["id"], "wallet:001", o["amount_minor"], "RUB")
            s.drain()
        self.assertNotEqual(self.store.proxies("a"), other.proxies("a"))
        self.assertEqual(len(self.store.proxies("a")["items"]), 1)
        with self.assertRaisesRegex(StoreError, "not_found"):
            self.store.get("a", o["id"])
        with self.assertRaises(StoreError):
            other.authenticate(self.token)

    def test_ledger_keeps_order_across_mode_switch(self):
        o = self.store.create("a", "one-order", PRODUCT)
        self.store.settle("a", o["id"], "one-receipt", o["amount_minor"], "RUB")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("pragma user_version").fetchone()[0], 1)
        reopened = self.configured(SOXY_WIDGET="0")
        reopened.heartbeat()
        reopened.drain()
        replay = reopened.settle("a", o["id"], "one-receipt", o["amount_minor"], "RUB")
        self.assertEqual(replay["state"], "issued")
        self.assertEqual(len(self.supplier.calls), 1)
        self.assertEqual(release.VERSION, __version__)
        self.assertEqual(release.API_VERSION, 1)
        self.assertFalse(any(f.startswith("soxy_store/") for f in release.FILES))
