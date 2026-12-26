"""Offline browser acceptance. Install this package and run python tests/browser_widget.py with Playwright."""

import os
import secrets
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect, sync_playwright

STATIC = Path(__file__).resolve().parents[1] / "soxy_store" / "static"
STORE = "https://store.invalid"
HOST = "https://merchant.invalid"


class LocalInventory:
    """Only the supplier is simulated in the server and SDK integration test."""

    def __init__(self):
        self.ref = None
        self.confirmations = 0

    def identity(self):
        return "fixture"

    def balance(self):
        return 200000

    def catalog(self):
        return [
            dict(country=country, days=days, max_count=100, udp=True, cost_minor=price)
            for country in ("DE", "RU", "NL")
            for days, price in ((7, 1000), (30, 2000), (90, 5000))
        ]

    def quote(self, selection, customer_ref):
        self.ref = customer_ref
        assert selection == dict(kind="purchase", country="NL", days=30, count=1, udp=True)
        return dict(quote_id="quote", expires_at=int(time.time()) + 240, cost_minor=3500)

    def confirm(self, quote, key):
        self.confirmations += 1
        return dict(
            operation_id="operation",
            quote_id=quote,
            state="COMPLETED",
            cost_minor=3500,
            kind="purchase",
            needs_attention=False,
            customer_ref=self.ref,
            proxy_ids=["asset"],
        )

    def proxies(self, customer_ref):
        assert self.ref == customer_ref
        until = int(time.time()) + 3600
        return [
            dict(
                id="asset",
                country="NL",
                expires_at=until,
                udp_until=until,
                http="example.invalid:3130",
                socks5="example.invalid:1081",
            )
        ]


class Widget(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = sync_playwright().start()
        cls.browser = getattr(cls.engine, os.environ.get("PW_BROWSER", "chromium")).launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.engine.stop()

    def setUp(self):
        self.context = self.browser.new_context(service_workers="block", device_scale_factor=2)
        self.page = self.context.new_page()
        self.page.set_default_timeout(3500)
        self.token = secrets.token_urlsafe(32)
        self.url = STORE + "/widget/#token=" + self.token
        self.origin, self.language = HOST, "ru"
        self.orders, self.keys, self.posts = {}, {}, []
        self.brand, self.title, self.logo_calls = {}, "Northline", []
        self.cursor_pages, self.cursors = {}, []
        self.page.add_init_script("""
            window.cspViolations = [];
            window.addEventListener("securitypolicyviolation", e => window.cspViolations.push(e.violatedDirective));
        """)
        self.proxies = []
        self.failure = None
        self.errors = []
        self.context.route("**/*", self.http)
        self.page.on("pageerror", lambda e: self.errors.append(e.name))
        self.page.on("console", lambda m: self.assertNotIn(self.token, m.text))

    def tearDown(self):
        self.context.close()
        self.assertEqual(self.errors, [])

    def http(self, route):
        req = route.request
        self.assertNotIn(self.token, req.url)
        self.assertNotIn(self.token, req.headers.get("referer", ""))
        path = urlsplit(req.url).path
        if req.url == HOST + "/":
            return route.fulfill(
                content_type="text/html",
                body=(
                    "<!doctype html><style>body{margin:0}</style><main></main>"
                    f'<script src="{STORE}/widget/embed.js"></script>'
                ),
            )
        if req.url == STORE + "/other":
            return route.fulfill(content_type="text/html", body="<p>Second frame</p>")
        self.assertTrue(req.url.startswith(STORE + "/"))
        if path.startswith("/widget/"):
            name = path.split("/")[-1] or "shop.html"
            self.assertIn(name, {"embed.js", "shop.js", "shop.css", "shop.html"})
            policy = (
                "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self' " + HOST
            )
            return route.fulfill(path=STATIC / name, headers={"Content-Security-Policy": policy})
        if path.startswith("/brand/"):
            self.assertNotIn("authorization", req.headers)
            self.assertNotIn("referer", req.headers)
            self.logo_calls.append(path)
            if path != "/brand/logo.svg":
                return route.fulfill(status=404, body="")
            return route.fulfill(
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40"><circle r="20" cx="20" cy="20" fill="#ffd65b"/></svg>',
            )
        self.assertTrue(req.headers.get("authorization") == "Bearer " + self.token)
        self.assertNotIn("cookie", req.headers)
        self.assertIn(req.method, ("GET", "POST"))
        if path == "/v1/session":
            if self.failure == "session":
                return route.fulfill(status=401, json={"error": "session_expired"})
            return route.fulfill(
                json=dict(title=self.title, buyer_label="Anna", language=self.language, origin=self.origin, **self.brand)
            )
        if path == "/v1/catalog":
            return route.fulfill(
                json={
                    "items": [
                        dict(country=country, days=days, price_minor=price, max_count=3, udp=days == 30)
                        for country in ("RU", "DE", "NL", "GB", "AE", "US", "PL", "TR", "FR")
                        for days, price in ((7, 1700), (30, 2000), (90, 5400))
                    ]
                }
            )
        if path == "/v1/proxies":
            return route.fulfill(json={"items": self.proxies})
        if path == "/v1/orders" and req.method == "POST":
            key = req.headers["idempotency-key"]
            self.assertEqual(uuid.UUID(key).version, 4)
            self.posts.append((key, req.post_data_json))
            if self.failure == "limit":
                self.failure = None
                return route.fulfill(status=409, json={"error": "limit"})
            if key not in self.keys:
                oid = self.keys[key] = uuid.uuid4().hex
                self.orders[oid] = dict(
                    id=oid,
                    amount_minor=5350,
                    state="awaiting_payment",
                    expires_at=int(time.time()) + 240,
                    selection=req.post_data_json,
                    checkout_url=None,
                    currency="RUB",
                )
            data = self.orders[self.keys[key]]
            self.assertEqual(data["selection"], req.post_data_json)
            if self.failure == "lost":
                self.failure = None
                return route.abort("failed")
            return route.fulfill(json=data)
        self.assertEqual(req.method, "GET")
        if path == "/v1/orders":
            if self.cursor_pages:
                cursor = int(parse_qs(urlsplit(req.url).query).get("after", ["0"])[0])
                self.cursors.append(cursor)
                if self.failure == "orders":
                    self.failure = None
                    return route.fulfill(status=503, json={"error": "unavailable"})
                index, after = self.cursor_pages[cursor]
                return route.fulfill(json={"items": list(self.orders.values())[index:index+50], "next": after})
            return route.fulfill(json={"items": list(self.orders.values())})
        self.assertTrue(path.startswith("/v1/orders/"))
        return route.fulfill(json=self.orders[path.split("/")[-1]])

    def test_empty_rotation_and_static_retry_then_mixed_access(self):
        self.brand = {"rotation": True}
        self.page.set_viewport_size({"width": 320, "height": 720})
        offers = []
        self.page.route(STORE + "/v1/catalog", lambda route: route.fulfill(json={"items": []}))
        self.page.route(STORE + "/v1/rotation/catalog", lambda route: route.fulfill(json={"items": offers}))
        self.page.goto(self.url)
        expect(self.page.get_by_text("Сейчас нет доступных тарифов.")).to_be_visible()
        offers.append({"kind": "rotation", "package_id": "gb-1", "price_minor": 1320})
        self.page.get_by_role("button", name="Обновить", exact=True).click()
        expect(self.page.get_by_role("button", name="1 ГБ")).to_be_visible()
        expect(self.page.locator(".empty")).to_have_count(0)
        item = {
            "kind": "rotation", "package_id": "gb-1", "id": uuid.uuid4().hex, "active": True,
            "country": None, "remaining_bytes": 2**30, "editable": False, "http": "example.invalid:3129",
        }
        mixed = {"static_unavailable": True, "items": [item]}
        self.page.route(STORE + "/v1/proxies", lambda route: route.fulfill(json=mixed))
        self.page.get_by_role("button", name="Мои прокси").click()
        expect(self.page.locator(".proxy-card code")).to_have_text("example.invalid:3129")
        expect(self.page.get_by_text("Не удалось получить данные статики.")).to_be_visible()
        mixed.pop("static_unavailable")
        self.page.locator(".cards").get_by_role("button", name="Обновить", exact=True).click()
        expect(self.page.get_by_text("Не удалось получить данные статики.")).to_have_count(0)
        expect(self.page.locator(".proxy-card code")).to_have_text("example.invalid:3129")

    def test_rotation_picker_and_country(self):
        self.brand = {"rotation": True}
        offers = [
            {"kind": "rotation", "package_id": plan, "price_minor": 5350}
            for plan in ("gb-1", "gb-10", "gb-50", "unlimited-30")
        ]
        page = self.page
        page.route(STORE + "/v1/rotation/catalog", lambda route: route.fulfill(json={"items": offers}))
        for language, width in [("ru", 320), ("en", 1120)]:
            with self.subTest(language=language):
                self.language = language
                page.goto("about:blank")
                page.set_viewport_size({"width": width, "height": 780})
                item = dict(kind="rotation", package_id="gb-10", active=True, editable=True,
                            country=None, countries=["DE", "FR"], remaining_bytes=2**30,
                            id=uuid.uuid4().hex, http="example.invalid:3129", socks5="example.invalid:1081")
                self.proxies = [item]
                changes = []

                def change(route):
                    req = route.request
                    self.assertEqual(req.method, "POST")
                    self.assertEqual(uuid.UUID(req.headers["idempotency-key"]).version, 4)
                    changes.append(req.post_data_json)
                    item["country"] = changes[-1]["country"]
                    return route.fulfill(json={"country": item["country"]})

                page.route(STORE + "/v1/rotation/" + item["id"] + "/country", change)
                page.goto(self.url)
                section = page.locator(".config").filter(has_text="Ротационные" if language == "ru" else "Rotating")
                expect(section.get_by_role("button")).to_have_count(4)
                section.get_by_role("button").nth(1).click()
                expect(page.locator("dialog .total strong")).to_be_visible()
                self.assertEqual(self.posts[-1][1], {"kind": "rotation", "package_id": "gb-10"})
                page.locator("dialog").get_by_role("button", name="Закрыть" if language == "ru" else "Close").click()
                page.get_by_role("button", name="Мои прокси" if language == "ru" else "My proxies").click()
                card = page.locator(".proxy-card")
                expect(card.locator("code")).to_have_text("example.invalid:3129")
                card.get_by_text("SOCKS5", exact=True).click()
                expect(card.locator("code")).to_have_text("example.invalid:1081")
                expect(card).to_contain_text("Осталось" if language == "ru" else "Remaining")
                for choice in ("DE", ""):
                    old = item["country"]
                    card.locator("select").select_option(choice)
                    card.get_by_role("button", name="Сменить страну" if language == "ru" else "Change country").click()
                    expect(card.get_by_role("button", name="Сменить страну" if language == "ru" else "Change country")).to_be_enabled()
                    expect(card.locator("select")).to_have_value(choice)
                    self.assertEqual(changes[-1], {"expected_country": old, "country": choice or None})
                self.assertEqual(len(changes), 2)
                self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))

    def mount(self, split=False):
        self.page.set_viewport_size({"width": 1040, "height": 810})
        self.page.goto(HOST)
        self.page.evaluate(
            """([url,token,split])=>{
          window.events = [];
          window.store = ProxySoxy.mount({target:'main',url:split?url.split('#')[0]:url,
            token:split?token:undefined, onCheckout:data=>window.events.push(data)});
        }""",
            [self.url, self.token, split],
        )
        frame = self.page.frame_locator("main iframe")
        expect(frame.locator(".config")).to_be_visible()
        return frame

    def snapshot(self, name):
        folder = os.getenv("WIDGET_SHOTS")
        if folder:
            self.page.wait_for_timeout(200)
            self.page.screenshot(path=str(Path(folder) / (name + ".png")))

    def test_brand_under_content_policy(self):
        self.brand = {"accent": "#ffd65b", "logo_url": STORE + "/brand/logo.svg"}
        self.title = "Northline Studio " * 4
        page = self.page
        page.set_viewport_size({"width": 320, "height": 720})
        page.goto(self.url)
        expect(page.locator(".identity strong")).to_have_text(self.title.strip())
        expect(page.locator(".mark img")).to_be_visible()
        expect(page.locator(".mark svg")).to_have_count(0)
        expect(page.locator(".config .primary")).to_have_css("color", "rgb(0, 0, 0)")
        self.assertIn("rgb(255, 214, 91)", page.locator(".config .primary").evaluate(
            "b=>getComputedStyle(b).backgroundImage"
        ))
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.get_by_role("button", name="EN", exact=True).click()
        page.get_by_role("button", name="Orders", exact=True).click()
        expect(page.locator(".identity img")).to_be_visible()
        self.assertEqual(self.logo_calls, ["/brand/logo.svg"])
        self.assertEqual(page.evaluate("window.cspViolations"), [])

        self.brand = {"accent": "#150735", "logo_url": STORE + "/brand/unavailable.svg"}
        page.goto("about:blank")
        page.goto(self.url)
        expect(page.locator(".config .primary")).to_have_css("color", "rgb(255, 255, 255)")
        expect(page.locator(".mark svg")).to_be_visible()
        self.assertEqual(self.logo_calls[-1], "/brand/unavailable.svg")
        self.assertEqual(page.evaluate("window.cspViolations"), [])

        self.brand = {"accent": "#ffffee; color:red", "logo_url": "https://other.invalid/img.svg"}
        page.goto("about:blank")
        page.goto(self.url)
        expect(page.locator(".config")).to_be_visible()
        expect(page.locator(".mark svg")).to_be_visible()
        expect(page.locator("html.branded")).to_have_count(0)
        self.assertEqual(page.evaluate("window.cspViolations"), [])
        self.assertEqual(len(self.logo_calls), 2)
        self.assertEqual(self.posts, [])

    def test_order_cursor_navigation(self):
        for i in range(103):
            oid = uuid.uuid4().hex
            self.orders[oid] = dict(
                id=oid, amount_minor=4000 + i, currency="RUB", state="processing",
                selection=dict(kind="purchase", country="NL", days=30, count=1),
            )
        order_ids = list(self.orders)
        # Simulate the API's decreasing, non-contiguous order sequence.
        self.cursor_pages = {0: (0, 730), 730: (50, 340), 340: (100, None)}
        page = self.page
        page.set_viewport_size({"width": 320, "height": 700})
        page.goto(self.url)
        page.get_by_role("button", name="Заказы", exact=True).click()
        newer = page.get_by_role("button", name="Предыдущая страница")
        older = page.get_by_role("button", name="Следующая страница")
        cards = page.locator(".order-card")
        expect(cards).to_have_count(50)
        expect(newer.first).to_be_disabled()
        expect(cards.first).to_contain_text(order_ids[0])
        self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        self.failure = "orders"
        older.first.click()
        expect(page.get_by_role("alert")).to_be_visible()
        expect(cards.first).to_contain_text(order_ids[0])
        page.get_by_role("button", name="Повторить запрос").click()
        expect(cards.first).to_contain_text(order_ids[50])
        expect(page.locator(".order-pages span").first).to_have_text("Стр. 2")
        cards.first.click()
        expect(page.locator("dialog .badge")).to_be_visible()
        self.orders[order_ids[50]]["state"] = "issued"
        page.get_by_text("Обновить статус").click()
        expect(page.locator("dialog .badge")).to_have_text("Выполнен")
        page.get_by_role("button", name="Закрыть", exact=True).click()
        expect(cards.first).to_contain_text("Выполнен")
        expect(cards.first).to_contain_text(order_ids[50])
        page.set_viewport_size({"width": 1040, "height": 760})
        older.last.click()
        expect(cards).to_have_count(3)
        expect(cards.last).to_contain_text(order_ids[102])
        expect(older.first).to_be_disabled()
        newer.first.click()
        expect(cards.first).to_contain_text(order_ids[50])
        newer.first.click()
        expect(cards.first).to_contain_text(order_ids[0])
        self.assertEqual(self.cursors, [0, 730, 730, 730, 340, 730, 0])
        page.get_by_role("button", name="EN", exact=True).click()
        page.get_by_role("button", name="Next page").first.click()
        expect(page.locator(".order-pages span").first).to_have_text("Page 2")
        self.assertEqual(self.posts, [])
        self.assertEqual(page.evaluate("window.cspViolations"), [])


    def test_embedded_checkout_and_delivery(self):
        page, shop = self.page, self.mount()
        self.assertEqual(page.frames[1].url, STORE + "/widget/")
        self.assertTrue(
            page.evaluate("token => !document.documentElement.outerHTML.includes(token)", self.token)
        )
        page.evaluate("""() => {
          const second = document.createElement('iframe');
          second.src='https://store.invalid/other';
          document.body.append(second);
        }""")
        page.frame_locator("body>iframe").get_by_text("Second frame").wait_for()
        page.frames[2].evaluate("""() => parent.postMessage({type:'proxysoxy.checkout',
          order_id:'a'.repeat(32),amount_minor:5350,currency:'RUB'},'https://merchant.invalid')""")
        shop.locator(".option", has_text="Германия").click()
        shop.get_by_role("button", name="30 дн.", exact=True).click()
        shop.get_by_role("button", name="Больше").click()
        shop.get_by_role("switch").click()
        expect(shop.locator(".total strong")).to_have_text("40,00 ₽")
        page.locator("body>iframe").evaluate("frame => frame.remove()")
        self.assertTrue(
            page.frames[1].evaluate(
                "document.querySelector('.config .primary').getBoundingClientRect().bottom <= innerHeight"
            )
        )
        self.snapshot("desktop")
        self.assertEqual(page.evaluate("events"), [])
        self.failure = "lost"
        shop.locator(".config .primary").click()
        shop.get_by_text("Повторить запрос", exact=True).click()
        expect(shop.locator("dialog .total strong")).to_have_text("53,50 ₽")
        self.assertEqual(len(self.orders), 1)
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(self.posts[0][1], dict(kind="purchase", country="DE", count=2, days=30, udp=True))
        self.assertEqual(page.evaluate("events"), [])
        oid = next(iter(self.orders))
        shop.locator("dialog .primary").click()
        page.wait_for_function("events.length === 1")
        self.assertEqual(
            page.evaluate("events"),
            [dict(type="proxysoxy.checkout", order_id=oid, amount_minor=5350, currency="RUB")],
        )
        self.assertEqual(self.orders[oid]["state"], "awaiting_payment")
        self.orders[oid]["state"] = "processing"
        shop.get_by_text("Обновить статус").click()
        expect(shop.locator("dialog .badge")).to_have_text("В обработке")
        self.orders[oid]["state"] = "issued"
        self.proxies = [
            dict(
                id=uuid.uuid4().hex,
                country="DE",
                expires_at=int(time.time()) + 50000,
                udp_until=term,
                http="one.invalid:3130",
                socks5="two.invalid:1081",
            )
            for term in (None, int(time.time()) + 300)
        ]
        shop.get_by_text("Обновить статус").click()
        shop.locator("dialog .primary").click()
        first = shop.locator(".proxy-card").first
        expect(first.locator("code")).to_have_text(self.proxies[0]["http"])
        first.get_by_text("SOCKS5").click()
        expect(first.locator("code")).to_have_text(self.proxies[0]["socks5"])
        for index, label, expected in (
            (0, "Продлить", dict(kind="renew", days=30)),
            (0, "Подключить UDP", dict(kind="udp")),
            (1, "Продлить UDP", dict(kind="udp", udp_mode="extend")),
        ):
            shop.locator(".proxy-card").nth(index).get_by_text(label, exact=True).click()
            if "days" in expected:
                shop.locator("dialog").get_by_text("30 дн.", exact=True).click()
            shop.locator("dialog .primary").click()
            expect(shop.locator("dialog .badge")).to_have_text("Ожидает оплаты")
            self.assertEqual(self.posts[-1][1], dict(expected, proxy_ids=[self.proxies[index]["id"]]))
            shop.get_by_role("button", name="Закрыть").click()
        shop.get_by_role("button", name="Заказы", exact=True).click()
        expect(shop.locator(".order-card")).to_have_count(4)
        expect(shop.locator(".order-card").first).to_contain_text("Германия")
        self.assertEqual(len(page.evaluate("events")), 1)
        page.evaluate("store.destroy()")
        expect(page.locator("main iframe")).to_have_count(0)

    def test_mobile_telegram(self):
        page = self.page
        self.language, self.origin = "en", ""
        page.set_viewport_size({"width": 375, "height": 760})
        page.goto(self.url + "&tgWebAppVersion=8.0")
        expect(page.locator(".config")).to_be_visible()
        self.assertEqual(page.url, STORE + "/widget/")
        page.locator(".country-banner").click()
        page.locator("dialog input[type=search]").fill("emir")
        page.locator("dialog .option").click()
        expect(page.locator(".country-banner")).to_contain_text("United Arab Emirates")
        expect(page.get_by_role("switch")).not_to_be_visible()
        page.get_by_text("30 days", exact=True).click()
        page.get_by_role("switch").click()
        page.locator("input[type=number]").fill("99")
        page.locator("input[type=number]").blur()
        expect(page.locator("input[type=number]")).to_have_value("3")
        self.snapshot("mobile")
        for width in (320, 360, 390, 430, 700, 701, 768):
            page.set_viewport_size({"width": width, "height": 800})
            self.assertTrue(page.evaluate("document.documentElement.scrollWidth <= innerWidth"))
        page.set_viewport_size({"width": 360, "height": 740})
        self.failure = "limit"
        page.locator(".config .primary").click()
        expect(page.get_by_role("alert")).to_contain_text("limit")
        page.get_by_role("button", name="Decrease").click()
        page.locator(".config .primary").click()
        expect(page.locator("dialog")).to_contain_text("/proxy_pay")
        self.assertNotEqual(self.posts[0][0], self.posts[1][0])
        self.assertEqual(self.posts[-1][1], dict(kind="purchase", country="AE", count=2, days=30, udp=True))
        order = next(iter(self.orders.values()))
        order["checkout_url"] = "http://merchant.invalid/bill"
        page.get_by_text("Refresh status").click()
        expect(page.locator("dialog a")).to_have_count(0)
        order["checkout_url"] = "https://merchant.invalid/bill"
        page.get_by_text("Refresh status").click()
        expect(page.locator("dialog a")).to_have_attribute("href", order["checkout_url"])
        order["state"] = "expired"
        page.get_by_text("Refresh status").click()
        expect(page.locator("dialog .badge")).to_have_text("Expired")
        expect(page.locator("dialog a")).to_have_count(0)
        page.get_by_role("button", name="Close", exact=True).click()
        page.get_by_role("button", name="RU", exact=True).click()
        expect(page.locator("h1")).to_have_text("Статические прокси")
        self.assertEqual(
            page.evaluate("[localStorage.length,sessionStorage.length,document.cookie]"), [0, 0, ""]
        )

    def test_local_store_and_sdk(self):
        from werkzeug.serving import WSGIRequestHandler, make_server

        from soxy_store.client import Client
        from soxy_store.server import create_app
        from soxy_store.store import Store

        class Quiet(WSGIRequestHandler):
            def log(self, *args, **kwargs):
                pass

        provider = LocalInventory()
        page = self.page
        self.context.unroute("**/*")
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "orders.sqlite", provider)
            local = make_server(
                "127.0.0.1",
                0,
                lambda environ, start: app(environ, start),
                request_handler=Quiet,
                threaded=True,
            )
            url = f"http://127.0.0.1:{local.server_port}"

            def site(environ, start):
                start("200 OK", [("Content-Type", "text/html; charset=utf-8")])
                doc = (
                    '<!doctype html><meta name="viewport" content="width=device-width">'
                    "<style>body{margin:0}</style><main></main>"
                    f'<script src="{url}/widget/embed.js"></script>'
                )
                return [doc.encode()]

            host = make_server("127.0.0.1", 0, site, request_handler=Quiet, threaded=True)
            owner = f"http://127.0.0.1:{host.server_port}"
            secret = secrets.token_urlsafe(36)
            app = create_app(
                store,
                {
                    "SOXY_PUBLIC_URL": url,
                    "SOXY_STORE_TOKEN": secret,
                    "SOXY_EMBED_ORIGINS": owner,
                    "SOXY_TITLE": "Northline Proxy",
                },
            )
            merchant = Client(url, secret)

            def local_only(route):
                if route.request.url.startswith((url + "/", owner + "/")):
                    return route.continue_()
                self.errors.append("external request")
                return route.abort()

            self.context.route("**/*", local_only)
            thread = threading.Thread(target=local.serve_forever, daemon=True)
            site_thread = threading.Thread(target=host.serve_forever, daemon=True)
            site_thread.start()
            thread.start()
            try:
                session = merchant.session("sample", origin=owner)
                page.set_viewport_size({"width": 390, "height": 650})
                page.goto(owner)
                page.evaluate(
                    """url=>{
                    window.events=[];
                    ProxySoxy.mount({target:'main',url,height:650,onCheckout:event=>events.push(event)});
                }""",
                    session["url"],
                )
                shop = page.frame_locator("iframe")
                shop.locator(".country-banner").click()
                shop.locator("dialog .option", has_text="Нидерланды").click()
                shop.get_by_text("30 дн.", exact=True).click()
                shop.get_by_role("switch").click()
                expect(shop.locator(".total strong")).to_have_text("24,00 ₽")
                self.assertEqual(page.frames[1].url, url + "/widget/")
                if os.getenv("WIDGET_DOC_SCREENSHOT"):
                    page.wait_for_timeout(250)
                    page.locator("iframe").screenshot(path=os.environ["WIDGET_DOC_SCREENSHOT"])
                shop.locator(".config .primary").click()
                expect(shop.locator("dialog .total strong")).to_have_text("42,00 ₽")
                shop.locator("dialog .primary").click()
                page.wait_for_function("events.length === 1")
                event = page.evaluate("events[0]")
                oid = event["order_id"]
                order = merchant.order(oid, "sample")
                self.assertEqual(
                    event, dict(type="proxysoxy.checkout", order_id=oid, currency="RUB", amount_minor=4200)
                )
                self.assertEqual(order["amount_minor"], event["amount_minor"])
                self.assertEqual(order["state"], "awaiting_payment")
                self.assertEqual(provider.confirmations, 0)
                self.assertEqual(merchant.orders("other")["items"], [])
                # Only this test merchant issues a synthetic receipt, never the browser.
                args = dict(reference=uuid.uuid4().hex, amount_minor=order["amount_minor"])
                self.assertEqual(merchant.settle(oid, "sample", **args)["state"], "processing")
                self.assertEqual(store.drain(), 1)
                self.assertEqual(merchant.settle(oid, "sample", **args)["state"], "issued")
                self.assertEqual(store.drain(), 0)
                self.assertEqual(provider.confirmations, 1)
                shop.get_by_text("Обновить статус").click()
                expect(shop.locator("dialog .badge")).to_have_text("Выполнен")
                shop.locator("dialog .primary").click()
                expect(shop.locator("code")).to_have_text("example.invalid:3130")
                self.assertEqual(merchant.proxies("other")["items"], [])
            finally:
                host.shutdown()
                host.server_close()
                site_thread.join(timeout=3)
                local.shutdown()
                thread.join(timeout=3)
                local.server_close()

    def test_refused_session_and_wrong_parent(self):
        self.failure = "session"
        self.page.goto(self.url)
        expect(self.page.locator("#store .empty")).to_be_visible()
        self.assertEqual(self.page.url, STORE + "/widget/")
        self.failure = None
        self.origin = "https://elsewhere.invalid"
        frame = self.mount(split=True)
        frame.locator(".config .primary").click()
        expect(frame.locator("dialog .badge")).to_be_visible()
        if self.page.frames[1].evaluate("Boolean(location.ancestorOrigins?.length)"):
            expect(frame.locator("dialog .primary")).to_have_count(0)
        else:
            frame.locator("dialog .primary").click()
        self.assertEqual(self.page.evaluate("events"), [])


if __name__ == "__main__":
    unittest.main()
