"""Public contract fixtures. No remote purchase or Telegram connection."""
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

from soxy_store.provider import UpstreamError
from soxy_store.store import Store, StoreError
from test_store import Supplier


class RotationFixture(Supplier):
    def rotation_catalog(self):
        return [dict(package_id="gb-1", cost_minor=1100)]

    def rotation_quote(self, package, ref):
        self.ref = ref
        return dict(quote_id=uuid4().hex, cost_minor=1100, expires_at=int(time.time()) + 120)

    def rotation_operation(self, *, op=None, quote=None, idem=None, recover=False):
        if not self.operations:
            self.calls.append(idem)
            self.operations[idem] = dict(
                operation_id=uuid4().hex, quote_id=quote, kind="rotation", package_id="gb-1",
                cost_minor=1100, customer_ref=self.ref, state="COMPLETED", needs_attention=False,
                proxy_ids=["ord-" + uuid4().hex[:24]],
            )
            raise UpstreamError()
        return self.operations[idem]

    def rotation_portfolio(self, ref, wanted):
        return {key: dict(kind="rotation", package_id=package, active=True, remaining_bytes=100)
                for key, (_, package) in wanted.items()}

    def rotation_country(self, op, remote, expected, country, idem):
        return {"country": country}


class Rotation(unittest.TestCase):
    def setUp(self):
        self.up = RotationFixture()
        self.store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "db", self.up)
        self.selection = dict(kind="rotation", package_id="gb-1")

    def test_feature_opt_in_and_limits(self):
        self.assertEqual(self.store.rotation_catalog()["items"], [])
        with self.assertRaises(StoreError):
            self.store.create("first", uuid4().hex, self.selection)
        self.store.rotation = True
        self.store.caps = (1000, 1000, 1000)
        self.assertEqual(self.store.rotation_catalog()["items"], [])
        with self.assertRaises(StoreError):
            self.store.create("first", uuid4().hex, self.selection)
        self.assertFalse(self.up.calls)

    def test_recover_after_lost_reply_and_stop_sales(self):
        self.store.rotation = True
        item = self.store.rotation_catalog()["items"][0]
        self.assertEqual(item["price_minor"], 1320)
        key = uuid4().hex
        initial = self.store.create("first", key, self.selection)
        oid = initial["id"]
        self.assertEqual(self.store.create("first", key, self.selection)["id"], oid)
        self.assertFalse(self.up.calls)
        self.store.settle("first", oid, "fixture", 1320, "RUB")
        self.assertEqual(self.store.recover("first", oid)["state"], "processing")
        self.store.rotation = False
        self.assertEqual(self.store.recover("first", oid)["state"], "issued")
        self.assertEqual(len(self.up.calls), 1)
        self.assertEqual(self.store.proxies("second")["items"], [])
        item = self.store.proxies("first")["items"][0]
        self.assertEqual(item["remaining_bytes"], 100)
        with self.assertRaises(StoreError):
            self.store.rotation_country("second", item["id"], None, "US", uuid4().hex)
        self.assertEqual(self.store.rotation_country("first", item["id"], None, "US", uuid4().hex)["country"], "US")
        with self.assertRaises(StoreError):
            self.store.create("first", uuid4().hex, dict(kind="renew", proxy_ids=[item["id"]], days=7))

    def test_only_listed_plans_can_be_quoted(self):
        self.store.rotation = True
        with self.assertRaisesRegex(StoreError, "product_unavailable"):
            self.store.create("first", uuid4().hex, {"kind": "rotation", "package_id": "gb-50"})
        self.up.rotation_catalog = list
        with self.assertRaisesRegex(StoreError, "product_unavailable"):
            self.store.create("first", uuid4().hex, self.selection)
        self.assertFalse(hasattr(self.up, "ref"))
        self.assertFalse(self.store.orders()["items"])

    def test_mixed_portfolio_independent_reads(self):
        from test_store import PRODUCT

        def offline(*args):
            raise UpstreamError()

        self.store.rotation = True
        order = self.store.create("first", uuid4().hex, self.selection)
        oid = order["id"]
        self.store.settle("first", oid, "rotation", 1320, "RUB")
        self.assertEqual(self.store.recover("first", oid)["state"], "processing")
        self.assertEqual(self.store.recover("first", oid)["state"], "issued")
        self.store.rotation = False
        static = self.store.create("first", uuid4().hex, PRODUCT)
        self.store.settle("first", static["id"], "static", static["amount_minor"], "RUB")
        issued = self.store.recover("first", static["id"])
        self.assertEqual(issued["state"], "issued")
        self.assertEqual(len(self.store.proxies("first")["items"]), 2)
        original = self.up.proxies
        self.up.proxies = offline
        result = self.store.proxies("first")
        self.assertIs(result["static_unavailable"], True)
        self.assertEqual([x.get("kind") for x in result["items"]], ["rotation"])
        self.up.proxies = original
        self.up.rotation_portfolio = offline
        result = self.store.proxies("first")
        self.assertNotIn("static_unavailable", result)
        self.assertEqual(result["items"][0]["id"], issued["proxy_ids"][0])
        self.assertEqual(result["items"][1]["status"], "unavailable")
