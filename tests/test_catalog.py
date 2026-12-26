"""Mixed catalog routing. No external API requests or payments."""

import unittest
from unittest.mock import Mock
from uuid import uuid4

from examples.catalog import Catalog
from soxy_store import Client


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.key = uuid4()
        self.buyer = "web_customer"
        # Deliberately use a local SKU that looks exactly like the proxy ID.
        self.local = {"sku": "proxy:RU:30", "title": "Support", "price_minor": 800, "max_count": 1}
        self.local_items = Mock(return_value=[{**self.local, "private_cost": 500}])
        self.local_checkout = Mock(return_value={"page": "/orders/confirm"})
        self.shop = Mock(spec=Client)
        self.offer = {"country": "RU", "days": 30, "max_count": 2, "udp": True, "price_minor": 1920}
        self.shop.catalog.return_value = {"items": [self.offer], "currency": "RUB"}
        self.catalog = Catalog(self.shop, self.local_items, self.local_checkout)

    def test_namespace_and_local_checkout_stay_independent(self):
        local, proxy = self.catalog.items(self.buyer)
        self.assertEqual((local["kind"], proxy["kind"]), ("local", "proxy"))
        self.assertNotEqual(local["id"], proxy["id"])
        self.assertNotIn("private_cost", local)
        self.shop.reset_mock()
        result = self.catalog.checkout(
            self.buyer, {"id": local["id"], "count": 1}, idempotency_key=self.key
        )
        self.assertEqual(result, {"page": "/orders/confirm"})
        self.local_checkout.assert_called_once_with(
            buyer_id=self.buyer, sku=self.local["sku"], count=1, idempotency_key=str(self.key)
        )
        self.assertEqual(self.shop.method_calls, [])

    def test_proxy_quote_uses_current_offer_and_only_returns_public_fields(self):
        public = {
            "id": uuid4().hex,
            "state": "awaiting_payment",
            "amount_minor": 7439,
            "currency": "RUB",
            "expires_at": 2000000000,
        }
        self.shop.create_order.return_value = {**public, "wholesale_minor": 6200, "buyer_id": self.buyer}
        result = self.catalog.checkout(
            self.buyer, {"id": "proxy:RU:30", "count": 2, "udp": True}, idempotency_key=self.key
        )
        self.assertEqual(result, public)
        self.shop.create_order.assert_called_once_with(
            self.buyer, country="RU", days=30, count=2, udp=True, idempotency_key=str(self.key)
        )
        self.local_items.assert_not_called()
        self.local_checkout.assert_not_called()
        self.shop.settle.assert_not_called()
        self.shop.recover.assert_not_called()

    def test_client_cannot_replace_route_price_customer_or_parameters(self):
        for patch in (
            {"buyer_id": "someone_else"},
            {"kind": "local"},
            {"price_minor": 1},
            {"amount_minor": 1},
            {"currency": "USD"},
            {"sku": "local:x"},
            {"days": 90},
            {"count": True},
            {"count": 0},
            {"count": 3},
            {"udp": "false"},
            {"id": "proxy:XX:30"},
            {"id": "local:missing"},
            {"id": "local:proxy:RU:30", "udp": True},
            {"id": "local:proxy:RU:30", "price_minor": 1},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.catalog.checkout(
                    self.buyer, {"id": "proxy:RU:30", "count": 1, **patch}, idempotency_key=self.key
                )
        self.local_checkout.assert_not_called()
        self.shop.create_order.assert_not_called()
        self.shop.settle.assert_not_called()

    def test_availability_is_checked_again_at_checkout(self):
        local, proxy = self.catalog.items(self.buyer)
        self.local_items.return_value = []
        self.offer["udp"] = False
        for request in ({"id": local["id"], "count": 1}, {"id": proxy["id"], "count": 1, "udp": True}):
            with self.assertRaises(ValueError):
                self.catalog.checkout(self.buyer, request, idempotency_key=self.key)
        self.local_checkout.assert_not_called()
        self.shop.create_order.assert_not_called()
