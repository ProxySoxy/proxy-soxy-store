"""Merchant-hosted REST boundary. The browser never has merchant authority."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, g, request, send_from_directory
from werkzeug.exceptions import HTTPException

from .provider import Provider, UpstreamError
from .store import Store, StoreError, check, origin_valid, string


def configure(env):
    try:
        prices = json.loads(env.get("SOXY_PRICES") or "{}", object_pairs_hook=_unique)
        check(type(prices) is dict, "invalid_prices")
    except (ValueError, RecursionError):
        raise StoreError("invalid_prices") from None
    countries = {country.strip() for country in env.get("SOXY_COUNTRIES", "").split(",") if country.strip()}
    return Store(
        env.get("SOXY_DATABASE", "data/store.sqlite3"),
        Provider(env["SOXY_API_KEY"]),
        require_worker=True,
        rotation=env.get("SOXY_ROTATION") == "1",
        prices=prices,
        countries=countries,
        markups={k: int(env.get("SOXY_MARKUP_" + k.upper(), "2000")) for k in ("purchase", "renew", "udp")},
        order_limit=int(env.get("SOXY_ORDER_LIMIT", "100000")),
        buyer_limit=int(env.get("SOXY_BUYER_LIMIT", "300000")),
        daily_limit=int(env.get("SOXY_DAILY_LIMIT", "1000000")),
    )


def _origins(env, name):
    origins = {s.strip() for s in env.get(name, "").split(",") if s.strip()}
    check(all(origin_valid(s) for s in origins), "invalid_origin")
    return origins


def _unique(pairs):
    data = dict(pairs)
    check(len(data) == len(pairs))
    return data


def create_app(store=None, env=None):
    if env is None:
        env = os.environ
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 16384
    public = env["SOXY_PUBLIC_URL"].rstrip("/")
    secret = env["SOXY_STORE_TOKEN"]
    title = env.get("SOXY_TITLE", "Proxy Store")
    enabled = env.get("SOXY_WIDGET", "1")
    check(enabled in ("0", "1"), "invalid_widget")
    logo = env.get("SOXY_LOGO_URL", "")
    accent = env.get("SOXY_ACCENT", "")
    check(
        not logo
        or (
            public.startswith("https://")
            and logo.startswith(public + "/")
            and string(logo[len(public) :], r"/[A-Za-z0-9_/-]+\.(?:png|webp|jpe?g)")
        ),
        "invalid_logo",
    )
    check(not accent or re.fullmatch(r"#[a-fA-F0-9]{6}", accent), "invalid_accent")
    parents = _origins(env, "SOXY_EMBED_ORIGINS")
    checkout = _origins(env, "SOXY_CHECKOUT_ORIGINS")
    check(
        origin_valid(public)
        and string(secret, r"[A-Za-z0-9._~-]{32,256}")
        and not secret.startswith("psx_")
        and 0 < len(title.strip()) <= 80,
        "invalid_configuration",
    )
    check(all(s.startswith("https://") for s in checkout), "invalid_origin")
    store = store or configure(env)

    @app.after_request
    def headers(response):
        ancestors = " ".join(sorted(parents | {"https://web.telegram.org", "'self'"}))
        response.headers.update(
            {
                "Cache-Control": "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors " + ancestors
                ),
            }
        )
        return response

    @app.errorhandler(Exception)
    def safe_error(exc):
        if isinstance(exc, StoreError):
            return {"error": exc.code}, exc.status
        if isinstance(exc, UpstreamError):
            if exc.status in (401, 403):
                return {"error": "supplier_access" if g.get("merchant") else "unavailable"}, 503
            return {"error": exc.code}, exc.status
        if isinstance(exc, HTTPException):
            return {"error": "request_error"}, exc.code
        if isinstance(exc, sqlite3.OperationalError):
            return {"error": "busy"}, 503
        app.logger.error("Request failure (%s)", type(exc).__name__)
        return {"error": "internal"}, 500

    @app.before_request
    def authorize():
        if enabled == "0" and (
            request.path.startswith("/widget") or request.path in ("/v1/session", "/v1/sessions")
        ):
            raise StoreError("not_found", 404)
        if not request.path.startswith("/v1/"):
            return
        auth = request.headers.get("Authorization", "")
        check(string(auth, r"Bearer [A-Za-z0-9._~-]{32,256}"), "unauthorized", 401)
        token = auth[7:]
        g.merchant = secrets.compare_digest(secret, token)
        if not g.merchant:
            check(enabled == "1", "unauthorized", 401)
            g.session = store.authenticate(token)
        check(all(len(request.args.getlist(k)) == 1 for k in request.args))
        if request.method == "POST":
            check(request.mimetype == "application/json" and not request.args)
            try:
                g.body = json.loads(request.get_data().decode("utf8"), object_pairs_hook=_unique)
            except (ValueError, RecursionError):
                raise StoreError() from None
            check(type(g.body) is dict)
        else:
            g.body = request.args.to_dict()
            check(not request.get_data())
        if not g.merchant:
            check("buyer_id" not in g.body, "forbidden", 403)

    def merchant():
        check(g.merchant, "forbidden", 403)

    def buyer(optional=False):
        if not g.merchant:
            return g.session["buyer"]
        if optional and "buyer_id" not in g.body:
            return None
        check(isinstance(g.body.get("buyer_id"), str))
        return g.body.pop("buyer_id")

    def view(order):
        if not g.merchant:
            for field in ("buyer_id", "issue", "operation_id", "wholesale_minor"):
                order.pop(field, None)
        return order

    @app.get("/widget/")
    @app.get("/widget/<filename>")
    def widget(filename="shop.html"):
        check(filename in ("shop.html", "shop.css", "shop.js", "embed.js"), "not_found", 404)
        return send_from_directory(Path(__file__).parent / "static", filename)

    @app.get("/openapi.yaml")
    def schema():
        return send_from_directory(Path(__file__).parent, "openapi.yaml", mimetype="application/yaml")

    @app.post("/v1/sessions")
    def session():
        merchant()
        who = buyer()
        check(set(g.body) <= {"language", "origin"})
        origin = g.body.get("origin", "")
        check(isinstance(origin, str) and (not origin or origin in parents), "origin_denied", 403)
        token, until = store.session(who, origin, g.body.get("language", "ru"))
        return {"url": public + "/widget/#token=" + token, "expires_at": until}

    @app.get("/v1/session")
    def profile():
        check(not g.merchant, "buyer_required", 403)
        check(not g.body)
        return dict(
            title=title,
            logo_url=logo,
            accent=accent,
            origin=g.session["origin"],
            language=g.session["language"],
            **({"rotation": True} if store.rotation else {}),
            expires_at=g.session["until"],
        )

    @app.get("/v1/account")
    def account():
        merchant()
        check(not g.body)
        store.bind()
        balance = store.provider.balance()
        try:
            with store.transaction(False) as db:
                store.ready(db)
        except StoreError:
            return dict(balance_minor=balance, currency="RUB", worker_ready=False)
        return dict(balance_minor=balance, currency="RUB", worker_ready=True)

    @app.get("/v1/catalog")
    def catalog():
        check(not g.body)
        return store.catalog()

    @app.get("/v1/rotation/catalog")
    def rotation_catalog():
        check(not g.body)
        return store.rotation_catalog()

    @app.post("/v1/rotation/<asset>/country")
    def rotation_country(asset):
        who = buyer()
        check(set(g.body) == {"expected_country", "country"})
        return store.rotation_country(who, asset, g.body["expected_country"], g.body["country"],
                                      request.headers.get("Idempotency-Key"))

    @app.get("/v1/proxies")
    def proxies():
        who = buyer()
        check(not g.body)
        return store.proxies(who)

    @app.post("/v1/orders")
    def create():
        who = buyer()
        return view(store.create(who, request.headers.get("Idempotency-Key"), g.body))

    @app.get("/v1/orders")
    def orders():
        who = buyer(optional=True)
        check(set(g.body) <= {"state", "after"})
        after = g.body.get("after", "0")
        check(string(after, r"[0-9]{1,19}"))
        result = store.orders(who, g.body.get("state"), int(after))
        for order in result["items"]:
            view(order)
        return result

    @app.get("/v1/orders/<oid>")
    def order(oid):
        who = buyer()
        check(not g.body)
        return view(store.get(who, oid))

    @app.post("/v1/orders/<oid>/<action>")
    def act(oid, action):
        merchant()
        who = buyer()
        if action == "settle":
            check(set(g.body) == {"reference", "amount_minor", "currency"})
            return store.settle(who, oid, **g.body)
        if action == "checkout":
            link = g.body.get("checkout_url")
            check(set(g.body) == {"checkout_url"} and string(link, r"[!-~]{1,2048}") and "\\" not in link)
            try:
                parsed = urlsplit(link)
            except ValueError:
                raise StoreError() from None
            check(parsed.scheme == "https" and "https://" + parsed.netloc in checkout, "origin_denied", 403)
            store.bind()
            return store.checkout(who, oid, link)
        check(not g.body)
        if action == "cancel":
            return store.cancel(who, oid)
        if action == "recover":
            return store.recover(who, oid)
        raise StoreError("not_found", 404)

    return app
