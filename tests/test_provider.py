"""Offline contract checks. The HTTP transport is replaced before any call."""

import hashlib
import json
import ssl
import time
import unittest
from email.message import Message
from unittest.mock import patch

from soxy_store.provider import Provider, UpstreamError

KEY = "psx_live_" + "a" * 32
REF = "shop+member@1"
Q = "q-" + "0" * 32
OP = "op-" + "2" * 32
PID = "bott-example00001"
IDEM = "sale-1234"
BUY = dict(kind="purchase", country="RU", days=30, count=1, udp=False)
QUOTE = dict(
    quote_id=Q,
    amount_minor=1600,
    customer_ref=REF,
    currency="RUB",
    count=1,
    kind="purchase",
    proxy_ids=[],
    test_mode=False,
    expires_at=int(time.time()) + 600,
)
OPERATION = dict(
    operation_id=OP,
    amount_minor=1600,
    customer_ref=REF,
    currency="RUB",
    kind="purchase",
    proxy_ids=[PID],
    state="COMPLETED",
    test_mode=False,
    needs_attention=False,
    items=[dict(proxy_id=PID, status="ok")],
)
OWNER = dict(
    role="client",
    partner_id="prt-example",
    customer_id="cus-example",
    environment="live",
    sandbox=None,
    api_version="v1",
)


class ProviderTest(unittest.TestCase):
    def setUp(self):
        transport = patch("soxy_store.provider.http.client.HTTPSConnection")
        self.factory = transport.start()
        self.addCleanup(transport.stop)
        self.conn = self.factory.return_value
        self.api = Provider(KEY)
        self.response = self.conn.getresponse.return_value
        self.response.headers = Message()
        self.response.headers["Content-Type"] = "application/json; charset=utf-8"

    def send(self, data, status=200):
        self.response.status = status
        self.response.read.return_value = data if isinstance(data, bytes) else json.dumps(data).encode()

    def test_identity_across_key_changes(self):
        self.send(OWNER)
        first = self.api.identity()
        self.assertEqual(first, hashlib.sha256(b"prt-example/cus-example").hexdigest())
        self.assertEqual(Provider("psx_live_" + "b" * 32).identity(), first)
        self.send(dict(OWNER, partner_id="prt-other"))
        self.assertNotEqual(first, self.api.identity())
        for change in (
            dict(customer_id=None),
            dict(role="partner"),
            dict(sandbox={}),
            dict(environment="test"),
            dict(module_assertion_required=True),
        ):
            self.send(dict(OWNER, **change))
            with self.assertRaises(UpstreamError):
                self.api.identity()

    def test_transport_boundaries(self):
        self.send(dict(currency="RUB", test_mode=False, balance_minor=0))
        self.assertEqual(self.api.balance(), 0)
        self.assertEqual(self.factory.call_args.args, ("api.soxydata.com",))
        ctx = self.factory.call_args.kwargs["context"]
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertGreater(self.factory.call_args.kwargs["timeout"], 0)
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/v1/me/static/balance"))
        self.assertEqual(self.conn.request.call_args.kwargs["headers"]["Authorization"], "Bearer " + KEY)
        self.assertNotIn(KEY, repr(self.api))
        for value in (None, "usd", 0.1, True, -1):
            self.send(dict(currency="RUB", test_mode=False, balance_minor=value))
            with self.assertRaises(UpstreamError):
                self.api.balance()
        for value in (dict(currency="USD", test_mode=False), dict(currency="RUB", test_mode=True)):
            self.send(dict(value, balance_minor=1000))
            with self.assertRaises(UpstreamError):
                self.api.balance()

    def test_no_retry_redirect_or_error_leak(self):
        for status in (301, 307, 400, 401, 403, 404, 409, 429, 500, 503):
            self.send(dict(error=dict(message=KEY)), status)
            self.conn.request.reset_mock()
            with self.assertRaises(UpstreamError) as caught:
                self.api.confirm(Q, IDEM)
            self.conn.request.assert_called_once()
            self.assertNotIn(KEY, str(caught.exception))
            self.assertNotIn(KEY, caught.exception.code)
        self.conn.request.reset_mock()
        self.conn.getresponse.side_effect = TimeoutError(KEY)
        with self.assertRaises(UpstreamError) as caught:
            self.api.confirm(Q, IDEM)
        self.assertNotIn(KEY, repr(caught.exception))
        self.conn.request.assert_called_once()
        self.conn.close.assert_called()

    def test_malformed_responses(self):
        for wire in (b"", b"\xff", b'{"a":1,"a":2}', b"[]", b"{}", b"x" * 8_388_609):
            self.send(wire)
            with self.assertRaises(UpstreamError):
                self.api.balance()

    def test_in_stock_prices_and_limits(self):
        item = dict(
            country="RU",
            days=30,
            min_count=1,
            max_count=1000,
            currency="RUB",
            price_minor=1600,
            fixed_count=None,
        )
        data = dict(
            product="static",
            currency="RUB",
            purchase_available=True,
            max_count=50,
            countries=[dict(country="RU", addresses=1), dict(country="DE", addresses=0)],
            purchase_products=[
                item,
                dict(item, country="DE"),
                dict(item, days=7, price_minor=900, fixed_count=1),
                dict(item, days=60, min_count=10),
            ],
        )
        self.send(data)
        self.assertEqual(
            self.api.catalog(),
            [
                dict(country="RU", days=7, max_count=1, udp=True, cost_minor=900),
                dict(country="RU", days=30, max_count=50, udp=True, cost_minor=1600),
            ],
        )
        self.send(dict(data, udp_initial_available=False))
        self.assertFalse(any(row["udp"] for row in self.api.catalog()))
        self.send(dict(data, purchase_available=False))
        self.assertEqual(self.api.catalog(), [])
        self.send(dict(data, purchase_products=[item, dict(item, price_minor=1)]))
        with self.assertRaises(UpstreamError):
            self.api.catalog()

    def test_purchase_validation(self):
        self.send(QUOTE)
        self.assertEqual(self.api.quote(BUY, REF)["cost_minor"], 1600)
        self.assertEqual(
            json.loads(self.conn.request.call_args.kwargs["body"]), dict(BUY, customer_ref=REF)
        )
        for change in (
            dict(customer_ref=None),
            dict(customer_ref="other"),
            dict(kind="renew"),
            dict(count=True),
            dict(count=2),
            dict(amount_minor=0),
            dict(amount_minor=1.1),
            dict(proxy_ids=[PID]),
            dict(expires_at=1),
            dict(currency="USD"),
            dict(quote_id="quote"),
            dict(days=7),
            dict(test_mode=True),
        ):
            self.send(dict(QUOTE, **change))
            with self.assertRaises(UpstreamError):
                self.api.quote(BUY, REF)
        self.conn.request.reset_mock()
        for sel in (
            dict(BUY, count=True),
            dict(BUY, days=0),
            dict(BUY, customer_ref="another"),
            dict(kind="udp", proxy_ids=[PID, PID]),
            dict(kind="udp", proxy_ids=["unknown"]),
        ):
            with self.assertRaises(UpstreamError):
                self.api.quote(sel, REF)
        self.conn.request.assert_not_called()

    def test_udp_totals_and_exact_access(self):
        bundle = dict(
            QUOTE,
            amount_minor=3100,
            proxy_amount_minor=1600,
            udp_amount_minor=1500,
            udp=dict(mode="connect", lines=[], amount_minor=1500, per_access_minor=1500),
        )
        self.send(bundle)
        self.assertEqual(self.api.quote(dict(BUY, udp=True), REF)["cost_minor"], 3100)
        self.send(dict(bundle, amount_minor=1600))
        with self.assertRaises(UpstreamError):
            self.api.quote(dict(BUY, udp=True), REF)
        self.send(QUOTE)
        with self.assertRaises(UpstreamError):
            self.api.quote(dict(BUY, udp=True), REF)
        self.send(dict(QUOTE, kind="renew", proxy_ids=[PID]))
        self.api.quote(dict(kind="renew", days=7, proxy_ids=[PID]), REF)
        udp = dict(
            QUOTE,
            kind="udp",
            amount_minor=50,
            proxy_amount_minor=0,
            udp_amount_minor=50,
            proxy_ids=[PID],
            udp=dict(mode="extend", amount_minor=50, lines=[dict(order=PID, price_minor=50)]),
        )
        sel = dict(kind="udp", proxy_ids=[PID], udp_mode="extend")
        self.send(udp)
        self.assertEqual(self.api.quote(sel, REF)["cost_minor"], 50)
        self.send(dict(udp, udp=dict(mode="extend", lines=[dict(order=PID, price_minor=49)])))
        with self.assertRaises(UpstreamError):
            self.api.quote(sel, REF)
        self.send(dict(udp, proxy_ids=["bott-another1"]))
        with self.assertRaises(UpstreamError):
            self.api.quote(sel, REF)

    def test_confirm_status_and_explicit_recovery(self):
        self.send(OPERATION)
        result = self.api.confirm(Q, IDEM)
        self.assertEqual(result["proxy_ids"], [PID])
        self.assertEqual(self.conn.request.call_args.args, ("POST", "/v1/me/static/confirm"))
        params = self.conn.request.call_args.kwargs
        self.assertEqual(params["headers"]["Idempotency-Key"], IDEM)
        self.assertEqual(json.loads(params["body"]), {"quote_id": Q})
        self.assertEqual(self.api.operation(OP), result)
        self.assertEqual(self.conn.request.call_args.args, ("GET", "/v1/me/static/operations/" + OP))
        self.assertEqual(self.api.reconcile(OP), result)
        self.assertEqual(
            self.conn.request.call_args.args, ("POST", "/v1/me/static/operations/" + OP + "/reconcile")
        )
        self.assertEqual(self.conn.request.call_args.kwargs["body"], b"{}")
        self.send(dict(OPERATION, state="DEBIT_UNKNOWN", needs_attention=True, proxy_ids=[], items=[]))
        self.assertEqual(self.api.operation(OP)["state"], "DEBIT_UNKNOWN")
        for change in (
            dict(customer_ref=None),
            dict(quote_id="q-" + "1" * 32),
            dict(needs_attention=True),
            dict(state="DECLINED"),
            dict(state="ISSUED"),
            dict(proxy_ids=[PID, PID]),
            dict(items=[]),
            dict(items=[dict(proxy_id=PID, status="failed")]),
        ):
            self.send(dict(OPERATION, **change))
            with self.assertRaises(UpstreamError):
                self.api.confirm(Q, IDEM)
        self.send(dict(OPERATION, operation_id="op-" + "3" * 32))
        with self.assertRaises(UpstreamError):
            self.api.reconcile(OP)

    def test_credentials_for_authorized_customer(self):
        end = int(time.time()) + 3600
        row = dict(
            proxy_id=PID,
            active=True,
            host="gateway.invalid",
            port=3130,
            login="alice",
            password="example",
            country="RU",
            expires=end,
            udp=dict(state="active", until=end),
        )
        self.send(dict(customer_ref=REF, proxies=[row, dict(row, proxy_id="bott-inactive", active=False)]))
        self.assertEqual(
            self.api.proxies(REF),
            [
                dict(
                    id=PID,
                    expires_at=end,
                    udp_until=end,
                    country="RU",
                    http="gateway.invalid:3130:alice:example",
                    socks5="gateway.invalid:1081:alice:example",
                )
            ],
        )
        self.assertIn("customer_ref=shop%2Bmember%401", self.conn.request.call_args.args[1])
        for rows, ref in (
            ([row], "someone"),
            ([dict(row, customer_ref="another")], REF),
            ([dict(row, login="wrong\nname")], REF),
            ([row, row], REF),
        ):
            self.send(dict(customer_ref=ref, proxies=rows))
            with self.assertRaises(UpstreamError):
                self.api.proxies(REF)
