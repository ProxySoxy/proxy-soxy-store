"""Run both quick starts against the real HTTP app and a temporary offline supplier."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from werkzeug.serving import WSGIRequestHandler, make_server

from soxy_store.server import create_app
from soxy_store.store import Store

ROOT = Path(__file__).resolve().parents[1]
CURL = all(shutil.which(x) for x in ("bash", "curl", "jq"))
SDK = (sys.executable, "-B", "-m", "examples.sdk_order")
HTTP = ("bash", "examples/http.sh")


class Quiet(WSGIRequestHandler):
    def log(self, *args, **kwargs):
        pass


class Examples(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.vendor = Mock()
        self.vendor.identity.return_value = "synthetic"
        self.vendor.balance.return_value = 120000
        self.vendor.catalog.return_value = [
            {"country": "RU", "days": 30, "max_count": 10, "udp": True, "cost_minor": 1600}
        ]
        self.vendor.quote.side_effect = lambda selection, ref: {
            "cost_minor": 3100 if selection["udp"] else 1600,
            "quote_id": uuid4().hex,
            "expires_at": int(time.time()) + 120,
        }
        self.store = Store(Path(tmp.name) / "store.db", self.vendor, require_worker=True)
        self.store.heartbeat()
        self.env = {
            "PATH": os.environ["PATH"],
            "SOXY_STORE_TOKEN": secrets.token_urlsafe(32),
            "SOXY_PUBLIC_URL": "https://shop.example.org",
            "SOXY_EXAMPLE_BUYER": "web_" + uuid4().hex,
            "SOXY_EXAMPLE_KEY": str(uuid4()),
            "SOXY_WIDGET": "0",
        }
        app = create_app(self.store, self.env)
        server = make_server("127.0.0.1", 0, app, request_handler=Quiet)
        self.env["SOXY_PUBLIC_URL"] = f"http://127.0.0.1:{server.server_port}"
        self.thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(self.thread.join)
        self.addCleanup(server.shutdown)

    def invoke(self, command, *args, ok=True):
        result = subprocess.run(
            [*command, *args],
            check=False,
            cwd=ROOT,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        output = result.stdout + result.stderr
        for key in ("SOXY_STORE_TOKEN", "SOXY_EXAMPLE_BUYER", "SOXY_EXAMPLE_KEY"):
            if self.env.get(key):
                self.assertNotIn(self.env[key], output)
        self.assertNotIn("wholesale_minor", output)
        self.vendor.confirm.assert_not_called()
        if ok:
            return json.loads(result.stdout)

    def test_sdk_catalog_by_default_and_explicit_quote(self):
        catalog = self.invoke(SDK)
        self.assertEqual(catalog["items"][0]["price_minor"], 1920)
        self.vendor.quote.assert_not_called()
        order = self.invoke(SDK, "quote", "RU", "30", "1")
        self.assertEqual(order["state"], "awaiting_payment")
        self.assertEqual(order["amount_minor"], 1920)
        self.assertEqual(self.invoke(SDK, "quote", "RU", "30", "1"), order)
        self.vendor.quote.assert_called_once()
        self.assertFalse(self.store.get(self.env["SOXY_EXAMPLE_BUYER"], order["id"])["payment_recorded"])

    @unittest.skipUnless(CURL, "Requires bash, curl and jq")
    def test_http_and_sdk_reuse_the_same_unpaid_order(self):
        self.assertEqual(self.invoke(HTTP), self.invoke(SDK))
        self.vendor.quote.assert_not_called()
        args = ("quote", "RU", "30", "1", "--udp")
        order = self.invoke(HTTP, *args)
        self.assertEqual(order["amount_minor"], 3720)
        self.assertEqual(order["state"], "awaiting_payment")
        self.assertEqual(self.invoke(SDK, *args), order)
        self.invoke(HTTP, "quote", "RU", "30", "1", ok=False)
        self.vendor.quote.assert_called_once()
        self.assertEqual(len(self.store.orders()["items"]), 1)

    def test_no_implicit_new_order_or_payment(self):
        self.env.pop("SOXY_EXAMPLE_KEY")
        for command in (SDK, HTTP) if CURL else (SDK,):
            self.invoke(command, "quote", "RU", "30", "1", ok=False)
            self.invoke(command, "settle", ok=False)
        self.vendor.quote.assert_not_called()
        self.assertEqual(self.store.orders()["items"], [])
