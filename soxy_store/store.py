"""Independent store ledger. No Telegram token or retail provider credentials."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from .provider import UpstreamError

STATES = ("awaiting_payment", "processing", "issued", "declined", "expired", "cancelled", "review")
ID = r"[a-f0-9]{32}"
BUYER = r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,127}"
MAX_AMOUNT = 10**11
SCHEMA = """
CREATE TABLE IF NOT EXISTS binding (singleton INTEGER PRIMARY KEY CHECK(singleton=1), account TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS customers (
 buyer TEXT PRIMARY KEY, ref TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS sessions (
 token TEXT PRIMARY KEY, buyer TEXT NOT NULL, origin TEXT NOT NULL, language TEXT NOT NULL,
 until INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS session_expiry ON sessions(until);
CREATE TABLE IF NOT EXISTS worker (id INTEGER PRIMARY KEY CHECK(id=1), account TEXT NOT NULL, beat INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS limits (bucket TEXT PRIMARY KEY, start INTEGER NOT NULL, n INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS orders (
 seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, buyer TEXT NOT NULL REFERENCES customers(buyer),
 request_key TEXT NOT NULL, selection TEXT NOT NULL, created INTEGER NOT NULL, expires INTEGER NOT NULL,
 quote TEXT NOT NULL UNIQUE, cost INTEGER NOT NULL, amount INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('awaiting_payment','processing','issued','declined','expired','cancelled','review')),
 checkout TEXT, paid INTEGER, operation TEXT UNIQUE, attempted INTEGER, lease TEXT, until INTEGER DEFAULT 0,
 due INTEGER DEFAULT 0, tries INTEGER DEFAULT 0, issue TEXT, UNIQUE(buyer,request_key));
CREATE INDEX IF NOT EXISTS buyer_orders ON orders(buyer,seq);
CREATE INDEX IF NOT EXISTS work ON orders(state,due);
CREATE TABLE IF NOT EXISTS receipts (
 fingerprint TEXT PRIMARY KEY, sale TEXT NOT NULL REFERENCES orders(id),
 amount INTEGER NOT NULL, currency TEXT NOT NULL, at INTEGER NOT NULL, outcome TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS paid_once ON receipts(sale) WHERE outcome='accepted';
CREATE TABLE IF NOT EXISTS assets (
 id TEXT PRIMARY KEY, buyer TEXT NOT NULL REFERENCES customers(buyer), remote TEXT UNIQUE NOT NULL,
 sale TEXT NOT NULL REFERENCES orders(id));
CREATE INDEX IF NOT EXISTS portfolio ON assets(buyer);
CREATE TABLE IF NOT EXISTS deliveries (
 sale TEXT NOT NULL REFERENCES orders(id), asset TEXT NOT NULL REFERENCES assets(id),
 PRIMARY KEY(sale,asset));
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY, sale TEXT NOT NULL REFERENCES orders(id), state TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS issued_seq ON events(state,seq);
PRAGMA user_version=1;
"""


class StoreError(Exception):
    def __init__(self, code="invalid", status=400):
        super().__init__(code)
        self.code, self.status = code, status


def check(ok, code="invalid", status=400):
    if not ok:
        raise StoreError(code, status)


def string(value, pattern):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def number(value, lower=1, upper=MAX_AMOUNT):
    return type(value) is int and lower <= value <= upper


def digest(s):
    return hashlib.sha256(s.encode()).hexdigest()


def key():
    return uuid.uuid4().hex


def origin_valid(value):
    if not string(value, r"https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?"):
        return False
    try:
        parts = urlsplit(value)
        return (parts.scheme == "https" or parts.hostname in ("localhost", "127.0.0.1")) and (
            parts.port is None or 0 < parts.port <= 65535
        )
    except ValueError:
        return False


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


class Store:
    def __init__(
        self,
        database,
        provider,
        *,
        markups=None,
        prices=None,
        countries=(),
        pricing=None,
        order_limit=100000,
        buyer_limit=300000,
        daily_limit=1000000,
        clock=time.time,
        require_worker=False,
        rotation=False,
    ):
        self.database = Path(database).absolute()
        self.provider, self.clock = provider, clock
        self.markups = {"purchase": 2000, "renew": 2000, "udp": 2000}
        self.markups.update(markups or {})
        check(
            set(self.markups) == {"purchase", "renew", "udp"}
            and all(number(x, 0, 100000) for x in self.markups.values()),
            "invalid_markup",
        )
        check(
            all(number(x) for x in (order_limit, buyer_limit, daily_limit))
            and order_limit <= buyer_limit <= daily_limit,
            "invalid_limits",
        )
        self.prices = {} if prices is None else prices
        check(
            type(self.prices) is dict
            and all(
                string(name, r"[A-Z]{2}/[1-9][0-9]{0,3}(?:\+udp)?") and number(amount)
                for name, amount in self.prices.items()
            ),
            "invalid_prices",
        )
        self.countries = frozenset(countries)
        check(all(string(c, "[A-Z]{2}") for c in self.countries), "invalid_countries")
        check(pricing is None or callable(pricing), "invalid_pricing")
        self.pricing = pricing
        self.caps = order_limit, buyer_limit, daily_limit
        self._lock = Lock()
        self._catalog = None
        self._until = 0
        self._bound = False
        self.rotation = rotation is True
        self.require_worker = require_worker
        self.database.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        check(not self.database.is_symlink(), "invalid_database")
        self.database.touch(mode=0o600, exist_ok=True)
        self.database.chmod(0o600)
        with closing(self.connect()) as db:
            check(db.execute("PRAGMA user_version").fetchone()[0] in (0, 1), "unsupported_schema")
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    def now(self):
        return int(self.clock())

    def connect(self):
        db = sqlite3.connect(self.database, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def transaction(self, write=True):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def bind(self):
        # The provider uses one immutable API key for the life of this process.
        # Fail closed on accidental database reuse with another wholesale account.
        if self._bound:
            return
        with self._lock:
            if self._bound:
                return
            identity = self.provider.identity()
            check(isinstance(identity, str) and identity, "account_unknown", 503)
            with self.transaction() as db:
                db.execute("INSERT OR IGNORE INTO binding VALUES(1,?)", (digest(identity),))
                check(
                    db.execute("SELECT account FROM binding").fetchone()[0] == digest(identity),
                    "account_changed",
                    409,
                )
            self._bound = True

    def heartbeat(self):
        self.bind()
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO worker SELECT 1,account,? FROM binding", (self.now(),))

    def ready(self, db):
        if self.require_worker:
            check(
                db.execute(
                    """SELECT 1 FROM worker w JOIN binding b ON b.account=w.account
                          WHERE w.beat BETWEEN ? AND ?""",
                    (self.now() - 30, self.now()),
                ).fetchone(),
                "worker_unavailable",
                503,
            )

    @staticmethod
    def _last_issued(db):
        return db.execute("SELECT COALESCE(MAX(seq),0) FROM events WHERE state='issued'").fetchone()[0]

    def throttle(self, buyer, action, limit):
        t = self.now()
        bucket = action + ":" + buyer
        with self.transaction() as db:
            db.execute("DELETE FROM limits WHERE start<=?", (t - 60,))
            db.execute(
                """INSERT INTO limits VALUES(?,?,1)
                       ON CONFLICT(bucket) DO UPDATE SET n=n+1""",
                (bucket, t),
            )
            check(
                db.execute("SELECT n FROM limits WHERE bucket=?", (bucket,)).fetchone()[0] <= limit,
                "rate_limited",
                429,
            )

    def session(self, buyer, origin, language):
        check(string(buyer, BUYER) and language in ("ru", "en"))
        check(origin == "" or origin_valid(origin))
        token = secrets.token_urlsafe(32)
        now = self.now()
        with self.transaction() as db:
            db.execute("DELETE FROM sessions WHERE until<=?", (now,))
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?)",
                (digest(token), buyer, origin, language, now + 900),
            )
        return token, now + 900

    def authenticate(self, token):
        with self.transaction(False) as db:
            row = db.execute(
                "SELECT buyer,origin,language,until FROM sessions WHERE token=? AND until>?",
                (digest(token), self.now()),
            ).fetchone()
            check(row, "session_expired", 401)
            return dict(row)

    def retail(self, cost, kind):
        check(number(cost), "invalid_price", 502)
        amount = (cost * (10000 + self.markups[kind]) + 9999) // 10000
        check(number(amount), "invalid_price", 502)
        return amount

    def _price(self, cost, selection):
        # Both catalog and quote use the same policy. A merchant cannot set prices from the browser.
        suggested = self.retail(cost, "purchase" if selection["kind"] == "rotation" else selection["kind"])
        amount = suggested
        if selection["kind"] == "purchase":
            code = f"{selection['country']}/{selection['days']}" + ("+udp" if selection.get("udp") else "")
            if code in self.prices:
                amount = self.prices[code] * selection["count"]
        if self.pricing is not None:
            amount = self.pricing(json.loads(canonical(selection)), cost, amount)
        check(number(amount) and amount >= cost, "price_below_cost", 409)
        return amount

    def catalog(self):
        self.bind()
        with self._lock:
            if self.now() >= self._until:
                items = []
                for item in self.provider.catalog():
                    if self.countries and item["country"] not in self.countries:
                        continue
                    first = dict(
                        kind="purchase", country=item["country"], days=item["days"], count=1, udp=False
                    )
                    try:
                        price = self._price(item["cost_minor"], first)
                    except StoreError as exc:
                        if exc.code != "price_below_cost":
                            raise
                        continue
                    items.append(
                        dict(
                            country=item["country"],
                            days=item["days"],
                            max_count=min(item["max_count"], 100),
                            udp=item["udp"],
                            price_minor=price,
                        )
                    )
                self._catalog = items
                self._until = self.now() + 30
            return {"items": [dict(i) for i in self._catalog], "currency": "RUB"}

    def rotation_catalog(self):
        if not self.rotation:
            return {"items": [], "currency": "RUB"}
        self.bind()
        items = []
        for p in self.provider.rotation_catalog():
            selection = dict(kind="rotation", package_id=p["package_id"])
            price = self._price(p["cost_minor"], selection)
            if p["cost_minor"] <= min(self.caps):
                items.append(dict(selection, price_minor=price))
        return {"items": items, "currency": "RUB"}

    def get_ref(self, db, buyer):
        check(string(buyer, BUYER))
        db.execute("INSERT OR IGNORE INTO customers VALUES(?,?)", (buyer, "c_" + key()))
        return db.execute("SELECT ref FROM customers WHERE buyer=?", (buyer,)).fetchone()[0]

    def _row(self, db, buyer, order):
        check(string(order, ID) and string(buyer, BUYER))
        row = db.execute("SELECT * FROM orders WHERE id=? AND buyer=?", (order, buyer)).fetchone()
        check(row, "not_found", 404)
        return row

    def _view(self, db, r):
        state = r["state"]
        if state == "awaiting_payment" and self.now() >= r["expires"]:
            state = "expired"
        assets = [x[0] for x in db.execute("SELECT asset FROM deliveries WHERE sale=?", (r["id"],))]
        return dict(
            id=r["id"],
            buyer_id=r["buyer"],
            selection=json.loads(r["selection"]),
            amount_minor=r["amount"],
            currency="RUB",
            state=state,
            created_at=r["created"],
            expires_at=r["expires"],
            proxy_ids=assets,
            checkout_url=r["checkout"] if state == "awaiting_payment" else None,
            payment_recorded=r["paid"] is not None,
            issue=r["issue"],
            operation_id=r["operation"],
            wholesale_minor=r["cost"],
        )

    def get(self, buyer, order):
        with self.transaction(False) as db:
            return self._view(db, self._row(db, buyer, order))

    def orders(self, buyer=None, state=None, after=0):
        check(buyer is None or string(buyer, BUYER))
        check(state is None or state in STATES)
        check(number(after, 0, 2**63 - 1))
        with self.transaction(False) as db:
            rows = db.execute(
                """SELECT *, CASE WHEN state='awaiting_payment' AND expires<=?
                THEN 'expired' ELSE state END AS visible FROM orders WHERE
                (? IS NULL OR buyer=?) AND (? IS NULL OR visible=?) AND (?=0 OR seq<?)
                ORDER BY seq DESC LIMIT 51""",
                (self.now(), buyer, buyer, state, state, after, after),
            ).fetchall()
            return dict(
                items=[self._view(db, r) for r in rows[:50]],
                next=rows[49]["seq"] if len(rows) > 50 else None,
            )

    @staticmethod
    def _selection(raw):
        check(type(raw) is dict)
        kind = raw.get("kind")
        if kind == "rotation":
            check(set(raw) == {"kind", "package_id"} and raw["package_id"] in ("gb-1", "gb-10", "gb-50", "unlimited-30"))
            return raw
        check(kind in ("purchase", "renew", "udp"))
        if kind == "purchase":
            check(set(raw) <= {"kind", "country", "days", "count", "udp"})
            check(
                string(raw.get("country"), "[A-Z]{2}")
                and number(raw.get("days"), 1, 3660)
                and number(raw.get("count"), 1, 100)
                and type(raw.get("udp", False)) is bool
            )
            return {**raw, "udp": raw.get("udp", False)}
        check(set(raw) <= {"kind", "proxy_ids", "days" if kind == "renew" else "udp_mode"})
        if kind == "renew":
            check(number(raw.get("days"), 1, 3660))
        else:
            check(raw.get("udp_mode", "connect") in ("connect", "extend"))
        ids = raw.get("proxy_ids")
        check(
            type(ids) is list
            and 1 <= len(ids) <= 100
            and all(string(i, ID) for i in ids)
            and len(ids) == len(set(ids))
        )
        return {**raw, "proxy_ids": sorted(ids)}

    def _target(self, db, buyer, selection):
        if selection["kind"] in ("purchase", "rotation"):
            return selection
        ids = []
        for public in selection["proxy_ids"]:
            a = db.execute("SELECT remote FROM assets WHERE buyer=? AND id=?", (buyer, public)).fetchone()
            check(a, "not_found", 404)
            check(not a[0].startswith("ord-"), "invalid_product")
            ids.append(a[0])
        return {**selection, "proxy_ids": ids}

    def _reserve(self, db, buyer, cost, available):
        t = self.now()
        # Pending checkout totals are local commitments, not a supplier inventory hold.
        rows = db.execute(
            """SELECT buyer,cost,state FROM orders WHERE
              (state='awaiting_payment' AND expires>?) OR state='processing' OR (state='review' AND attempted IS NOT NULL)
              OR (paid>=? AND state='issued')""",
            (t, t - t % 86400),
        ).fetchall()
        total = sum(r["cost"] for r in rows)
        outstanding = sum(r["cost"] for r in rows if r["state"] != "issued")
        per_buyer = sum(r["cost"] for r in rows if r["buyer"] == buyer)
        order, customer, daily = self.caps
        check(cost <= order and cost + per_buyer <= customer and cost + total <= daily, "limit", 409)
        check(available >= outstanding + cost, "insufficient_balance", 409)

    def create(self, buyer, request_key, raw):
        check(string(request_key, r"[a-zA-Z0-9._-]{8,128}") and string(buyer, BUYER))
        selection = self._selection(raw)
        query = canonical(selection)
        hash_key = digest(request_key)

        def prior(db):
            r = db.execute(
                "SELECT * FROM orders WHERE buyer=? AND request_key=?", (buyer, hash_key)
            ).fetchone()
            if r:
                check(r["selection"] == query, "idempotency_conflict", 409)
                return self._view(db, r)

        with self.transaction() as db:
            existing = prior(db)
            if existing:
                return existing
            self.ready(db)
            ref = self.get_ref(db, buyer)
            target = self._target(db, buyer, selection)
        self.bind()
        self.throttle(buyer, "quote", 8)
        if selection["kind"] == "purchase":
            check(
                any(
                    x["country"] == target["country"]
                    and x["days"] == target["days"]
                    and x["max_count"] >= target["count"]
                    and (x["udp"] or not target["udp"])
                    for x in self.catalog()["items"]
                ),
                "product_unavailable",
                409,
            )
        if selection["kind"] == "rotation":
            check(
                any(item["package_id"] == target["package_id"] for item in self.rotation_catalog()["items"]),
                "product_unavailable",
                409,
            )
            quote = self.provider.rotation_quote(target["package_id"], ref)
        else:
            quote = self.provider.quote(target, ref)
        with self.transaction(False) as db:
            issued = self._last_issued(db)
        balance = self.provider.balance()
        price = self._price(quote["cost_minor"], selection)
        deadline = quote["expires_at"] - 10
        with self.transaction() as db:
            existing = prior(db)
            if existing:
                return existing
            self.ready(db)
            check(issued == self._last_issued(db), "balance_changed", 409)
            check(deadline > self.now(), "quote_expired", 409)
            self._reserve(db, buyer, quote["cost_minor"], balance)
            oid = key()
            db.execute(
                """INSERT INTO orders(id,buyer,request_key,selection,created,expires,quote,cost,amount,state)
                       VALUES(?,?,?,?,?,?,?,?,?,'awaiting_payment')""",
                (
                    oid,
                    buyer,
                    hash_key,
                    query,
                    self.now(),
                    deadline,
                    quote["quote_id"],
                    quote["cost_minor"],
                    price,
                ),
            )
            self._event(db, oid, "awaiting_payment")
            return self._view(db, self._row(db, buyer, oid))

    def _event(self, db, order, state):
        db.execute("INSERT INTO events(sale,state,at) VALUES(?,?,?)", (order, state, self.now()))

    def checkout(self, buyer, order, checkout_url):
        with self.transaction() as db:
            row = self._row(db, buyer, order)
            self.ready(db)
            check(row["state"] == "awaiting_payment" and row["expires"] > self.now(), "not_payable", 409)
            check(not row["checkout"] or row["checkout"] == checkout_url, "checkout_exists", 409)
            db.execute("UPDATE orders SET checkout=? WHERE id=?", (checkout_url, order))
            return self._view(db, self._row(db, buyer, order))

    def cancel(self, buyer, order):
        with self.transaction() as db:
            r = self._row(db, buyer, order)
            if r["state"] == "cancelled":
                return self._view(db, r)
            check(r["state"] == "awaiting_payment" and not r["paid"], "not_cancellable", 409)
            db.execute("UPDATE orders SET state='cancelled', checkout=NULL WHERE id=?", (order,))
            self._event(db, order, "cancelled")
            return self._view(db, self._row(db, buyer, order))

    def settle(self, buyer, order, reference, amount_minor, currency):
        """Record a settlement verified by the merchant, before allowing any procurement."""
        check(string(reference, r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,191}"))
        check(number(amount_minor) and string(currency, r"[A-Z]{3}"))
        fingerprint = digest(reference)
        with self.transaction() as db:
            r = self._row(db, buyer, order)
            old = db.execute("SELECT * FROM receipts WHERE fingerprint=?", (fingerprint,)).fetchone()
            if old:
                check(
                    old["sale"] == order and old["currency"] == currency and old["amount"] == amount_minor,
                    "payment_conflict",
                    409,
                )
                check(old["outcome"] == "accepted", old["outcome"], 409)
                return self._view(db, r)
            now = self.now()
            if r["paid"] is not None:
                outcome = "second_payment"
            elif currency != "RUB" or r["amount"] != amount_minor:
                outcome = "payment_mismatch"
            else:
                outcome = "accepted"
            db.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?,?)",
                (fingerprint, order, amount_minor, currency, now, outcome),
            )
            if outcome == "accepted":
                # Never turn an expired or cancelled invoice into an automatic purchase.
                pay_now = r["state"] == "awaiting_payment" and now < r["expires"]
                state = "processing" if pay_now else "review"
                db.execute(
                    "UPDATE orders SET state=?,paid=?,checkout=NULL,issue=? WHERE id=?",
                    (state, now, None if pay_now else "late_payment", order),
                )
                self._event(db, order, state)
                return self._view(db, self._row(db, buyer, order))
            self._event(db, order, outcome)
        # Keep rejected receipts in the audit trail without binding them to a new charge.
        raise StoreError(outcome, 409)

    def _claim(self, buyer, order, manual):
        with self.transaction() as db:
            r = self._row(db, buyer, order)
            now = self.now()
            if r["state"] != "processing" or r["until"] > now or (not manual and r["due"] > now):
                return None
            if r["attempted"] is None and r["expires"] <= now:
                db.execute("UPDATE orders SET state='review',issue='late_dispatch' WHERE id=?", (order,))
                self._event(db, order, "review")
                return None
            lease = key()
            db.execute(
                """UPDATE orders SET until=?,lease=?,attempted=COALESCE(attempted,?),
                       tries=tries+1 WHERE id=?""",
                (now + 150, lease, now, order),
            )
            ref = db.execute("SELECT ref FROM customers WHERE buyer=?", (buyer,)).fetchone()[0]
            target = self._target(db, buyer, json.loads(r["selection"]))
            return r, lease, ref, target

    @staticmethod
    def _verify(r, ref, target, result):
        check(
            (not r["operation"] or r["operation"] == result["operation_id"])
            and result["kind"] == target["kind"]
            and (target["kind"] != "rotation" or result.get("package_id") == target["package_id"])
            and result["cost_minor"] == r["cost"]
            and result["customer_ref"] == ref
            and result.get("quote_id") in (r["quote"], None),
            "operation_mismatch",
            409,
        )
        if result["state"] == "COMPLETED":
            ids = result["proxy_ids"]
            expected = target.get("proxy_ids", [])
            check(
                not result["needs_attention"]
                and len(set(ids)) == len(ids)
                and (
                    len(ids) == target.get("count", 1)
                    if target["kind"] in ("purchase", "rotation")
                    else set(ids) == set(expected)
                ),
                "delivery_mismatch",
                409,
            )

    def _finish(self, r, lease, state, issue=None, operation=None, ids=()):
        with self.transaction() as db:
            row = self._row(db, r["buyer"], r["id"])
            if row["lease"] != lease or row["state"] != "processing":
                return self._view(db, row)
            if state == "issued":
                purchase = json.loads(row["selection"])["kind"] in ("purchase", "rotation")
                for remote in ids:
                    if purchase:
                        db.execute(
                            "INSERT INTO assets VALUES(?,?,?,?)", (key(), r["buyer"], remote, r["id"])
                        )
                    asset = db.execute(
                        "SELECT id FROM assets WHERE buyer=? AND remote=?", (r["buyer"], remote)
                    ).fetchone()
                    check(asset, "delivery_mismatch", 409)
                    db.execute("INSERT INTO deliveries VALUES(?,?)", (r["id"], asset[0]))
            if state == "processing" and row["tries"] >= 20:
                state, issue = "review", "unresolved"
            delay = min(300, 2 ** min(9, row["tries"]))
            db.execute(
                """UPDATE orders SET state=?,lease=NULL,until=0,due=?,issue=?,
                       operation=COALESCE(operation,?) WHERE id=?""",
                (state, self.now() + delay, issue, operation, r["id"]),
            )
            self._event(db, r["id"], state)
            return self._view(db, self._row(db, r["buyer"], r["id"]))

    def recover(self, buyer, order, *, manual=True):
        current = self.get(buyer, order)
        if current["state"] == "review" and manual:
            with self.transaction() as db:
                row = self._row(db, buyer, order)
                if (
                    row["state"] == "review"
                    and row["paid"]
                    and row["attempted"]
                    and row["issue"] == "unresolved"
                ):
                    db.execute(
                        """UPDATE orders SET state='processing',tries=0,due=0,
                                  issue=NULL WHERE id=?""",
                        (order,),
                    )
                    self._event(db, order, "processing")
                    current = self._view(db, self._row(db, buyer, order))
        if current["state"] != "processing":
            return current
        self.bind()
        claim = self._claim(buyer, order, manual)
        if claim is None:
            return self.get(buyer, order)
        r, lease, ref, target = claim
        op = r["operation"]
        try:
            if target["kind"] == "rotation":
                result = self.provider.rotation_operation(op=op, quote=r["quote"], idem="reseller_" + order)
                self._verify(r, ref, target, result)
                if op and result["state"] not in ("COMPLETED", "DECLINED", "MANUAL_REVIEW"):
                    result = self.provider.rotation_operation(op=op, recover=True)
            elif op:
                result = self.provider.operation(op)
                self._verify(r, ref, target, result)
                if result["state"] not in ("COMPLETED", "DECLINED", "MANUAL_REVIEW"):
                    result = self.provider.reconcile(op)
            else:
                # The exact same quote and idempotency key survive crashes and lost replies.
                result = self.provider.confirm(r["quote"], "reseller_" + order)
            self._verify(r, ref, target, result)
            op = result["operation_id"]
            if result["state"] == "COMPLETED":
                return self._finish(r, lease, "issued", operation=op, ids=result["proxy_ids"])
            if result["state"] == "DECLINED" and not result["needs_attention"]:
                return self._finish(r, lease, "declined", "supplier_declined", op)
            if result["state"] == "MANUAL_REVIEW":
                return self._finish(r, lease, "review", "supplier_review", op)
            return self._finish(r, lease, "processing", "pending", op)
        except UpstreamError as e:
            terminal = e.status in (400, 404, 409) or e.code == "invalid_response"
            return self._finish(r, lease, "review" if terminal else "processing", e.code, op)
        except (StoreError, sqlite3.IntegrityError):
            return self._finish(r, lease, "review", "identity_conflict")

    def drain(self, limit=20):
        with self.transaction(False) as db:
            jobs = list(
                db.execute(
                    """SELECT buyer,id FROM orders WHERE state='processing'
                         AND due<=? AND until<=? ORDER BY due,seq LIMIT ?""",
                    (self.now(), self.now(), limit),
                )
            )
        for job in jobs:
            if self.require_worker:
                self.heartbeat()
            self.recover(*job, manual=False)
        return len(jobs)

    def proxies(self, buyer):
        check(string(buyer, BUYER))
        with self.transaction(False) as db:
            assets = dict(db.execute("SELECT remote,id FROM assets WHERE buyer=?", (buyer,)))
            if not assets:
                return {"items": []}
            ref = db.execute("SELECT ref FROM customers WHERE buyer=?", (buyer,)).fetchone()[0]
        self.bind()
        self.throttle(buyer, "access", 12)
        static = {k: v for k, v in assets.items() if not k.startswith("ord-")}
        has_rotation = len(static) < len(assets)
        items = []
        result = {"items": items}
        if static:
            try:
                rows = self.provider.proxies(ref)
            except UpstreamError:
                if not has_rotation:
                    raise
                # A failed static read must not conceal independently verified rotation accesses.
                result["static_unavailable"] = True
            else:
                items.extend(dict(row, id=static[row["id"]]) for row in rows if row["id"] in static)
        if has_rotation:
            with self.transaction(False) as db:
                rows = db.execute("""SELECT a.id,a.remote,o.operation,o.selection FROM assets a
                  JOIN orders o ON o.id=a.sale AND o.buyer=a.buyer WHERE a.buyer=? AND o.state='issued'
                  AND a.remote LIKE 'ord-%'""", (buyer,)).fetchall()
            wanted = {remote: (op, json.loads(raw)["package_id"]) for _, remote, op, raw in rows}
            try:
                portfolio = self.provider.rotation_portfolio(ref, wanted)
            except UpstreamError:
                portfolio = {}
            for item, remote, _, _ in rows:
                row = portfolio.get(remote, dict(kind="rotation", status="unavailable"))
                items.append(dict(row, id=item))
        return result

    def rotation_country(self, buyer, asset, expected, country, idem):
        check(string(buyer, BUYER) and string(asset, ID))
        self.bind()
        self.throttle(buyer, "country", 10)
        with self.transaction(False) as db:
            row = db.execute("""SELECT a.remote,o.operation FROM assets a
              JOIN orders o ON o.id=a.sale AND o.buyer=a.buyer
              WHERE a.buyer=? AND a.id=? AND o.state='issued' AND a.remote LIKE 'ord-%'""", (buyer, asset)).fetchone()
        check(row, "not_found", 404)
        return self.provider.rotation_country(row[1], row[0], expected, country, idem)
