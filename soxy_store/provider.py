"""Server-side client for the public Proxy Soxy API (v1)."""

from __future__ import annotations

import hashlib
import http.client
import re
import time
from urllib.parse import urlencode

from .transport import exchange, read_object, tls


class UpstreamError(Exception):
    """Safe application error. Provider text, tokens and credentials stay private."""

    def __init__(self, code: str = "unavailable", status: int = 503):
        self.code = code
        self.status = status
        super().__init__(code)


_REF = r"[A-Za-z0-9._@+-]{1,64}"
_PROXY = r"bott-[a-z0-9]{6,32}"
_COUNTRY = r"[A-Z]{2}"
_QUOTE = r"q-[a-f0-9]{32}"
_OP = r"op-[a-f0-9]{32}"
_STATES = {
    "CREATED",
    "PREFLIGHT",
    "DEBIT_PENDING",
    "DEBIT_UNKNOWN",
    "PAID",
    "PAID_HELD",
    "APPLYING",
    "COMPLETED",
    "DECLINED",
    "MANUAL_REVIEW",
}
_ERRORS = {
    400: "invalid_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    409: "conflict",
    429: "rate_limited",
}


def _require(ok):
    if not ok:
        raise UpstreamError("invalid_response", 502)


def _input(ok):
    if not ok:
        raise UpstreamError("invalid_selection", 400)


def _matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _integer(value, minimum=1, maximum=2**53 - 1):
    return type(value) is int and minimum <= value <= maximum


def _ids(ids, minimum=0):
    return (
        isinstance(ids, list)
        and minimum <= len(ids) <= 100
        and all(_matches(_PROXY, x) for x in ids)
        and len(ids) == len(set(ids))
    )


def _money(data):
    total = data.get("amount_minor")
    _require(data.get("currency") == "RUB" and _integer(total))
    udp = data.get("udp")
    kind = data.get("kind")
    if kind == "udp" or any(k in data for k in ("udp_amount_minor", "proxy_amount_minor", "udp")):
        base, extra = data.get("proxy_amount_minor"), data.get("udp_amount_minor")
        _require(
            kind in ("udp", "purchase")
            and _integer(base, 0)
            and _integer(extra)
            and (base == 0) == (kind == "udp")
            and base + extra == total
        )
        if udp is not None:
            _require(isinstance(udp, dict) and udp.get("enabled", True) is True)
            if "amount_minor" in udp:
                _require(_integer(udp["amount_minor"]) and udp["amount_minor"] == extra)
            lines = udp.get("lines", [])
            _require(isinstance(lines, list))
            if lines:
                _require(all(isinstance(x, dict) and _integer(x.get("price_minor")) for x in lines))
                _require(sum(x["price_minor"] for x in lines) == extra)
                if kind == "udp":
                    selected = [x.get("order") for x in lines]
                    _require(_ids(selected, 1))
                    if data.get("proxy_ids"):
                        _require(set(selected) == set(data["proxy_ids"]))
    return total


def _operation(data, *, quote_id=None, operation_id=None):
    oid, qid = data.get("operation_id"), data.get("quote_id")
    ref, state, kind = data.get("customer_ref"), data.get("state"), data.get("kind")
    attention, ids = data.get("needs_attention"), data.get("proxy_ids")
    _require(_matches(_OP, oid) and (operation_id is None or oid == operation_id))
    _require(qid is None or (_matches(_QUOTE, qid) and (quote_id is None or qid == quote_id)))
    _require(isinstance(state, str) and state in _STATES and type(attention) is bool)
    _require(kind in ("purchase", "renew", "udp") and data.get("test_mode") is False)
    _require(_ids(ids) and (ref is None or _matches(_REF, ref)))
    if state == "COMPLETED":
        _require(ids and ref and not attention)
        if "items" in data:
            items = data["items"]
            _require(
                isinstance(items, list)
                and len(items) == len(ids)
                and all(
                    isinstance(x, dict) and x.get("status") == "ok" and _matches(_PROXY, x.get("proxy_id"))
                    for x in items
                )
                and {x["proxy_id"] for x in items} == set(ids)
            )
        if "core_proxy_ids" in data:
            _require(_ids(data["core_proxy_ids"]) and set(data["core_proxy_ids"]) == set(ids))
    elif state == "DECLINED":
        _require(not attention and not ids and not data.get("items") and not data.get("core_proxy_ids"))
    return dict(
        operation_id=oid,
        state=state,
        kind=kind,
        needs_attention=attention,
        customer_ref=ref,
        quote_id=qid,
        cost_minor=_money(data),
        proxy_ids=ids,
    )


class Provider:
    """One immutable Bearer key per client. No automatic retries or redirects."""

    __slots__ = ("_key", "_timeout")

    def __init__(self, api_key: str, *, timeout: float = 45):
        if not _matches(r"psx_live_[A-Za-z0-9_-]{8,160}", api_key):
            raise UpstreamError("invalid_key", 400)
        _input(type(timeout) in (float, int) and 0 < timeout <= 120)
        self._key = api_key
        self._timeout = timeout

    def _request(self, method, path, body=None, idem=None):
        try:
            conn = http.client.HTTPSConnection("api.soxydata.com", timeout=self._timeout, context=tls())
            with exchange(conn, method, "/v1" + path, self._key, body, idem) as response:
                if response.status in _ERRORS:
                    raise UpstreamError(_ERRORS[response.status], response.status)
                if not 200 <= response.status < 300:
                    raise UpstreamError()
                result = read_object(response)
        except (OSError, http.client.HTTPException):
            raise UpstreamError() from None
        except (ValueError, RecursionError):
            raise UpstreamError("invalid_response", 502) from None
        _require(isinstance(result, dict) and "error" not in result)
        return result

    def identity(self) -> str:
        data = self._request("GET", "/whoami")
        partner, customer = data.get("partner_id"), data.get("customer_id")
        if (
            data.get("role") != "client"
            or data.get("environment") != "live"
            or "sandbox" not in data
            or data["sandbox"] is not None
            or data.get("module_assertion_required")
            or data.get("channel") == "bott"
            or not _matches(r"prt-[a-z0-9]{1,64}", partner)
            or not _matches(r"cus-[a-z0-9]{1,64}", customer)
        ):
            raise UpstreamError("invalid_account", 403)
        # Reissuing a key keeps the same payer. A different tenant must not inherit orders.
        return hashlib.sha256(f"{partner}/{customer}".encode()).hexdigest()

    def balance(self) -> int:
        data = self._request("GET", "/me/static/balance")
        _require(
            data.get("currency") == "RUB"
            and data.get("test_mode") is False
            and _integer(data.get("balance_minor"), 0)
        )
        return data["balance_minor"]

    def catalog(self) -> list[dict]:
        data = self._request("GET", "/me/static/catalog")
        _require(
            data.get("product") == "static"
            and data.get("currency") == "RUB"
            and data.get("test_mode", False) is False
        )
        if data.get("purchase_available") is False:
            return []
        _require(
            data.get("purchase_available") is True
            and _integer(data.get("max_count"))
            and isinstance(data.get("countries"), list)
            and isinstance(data.get("purchase_products"), list)
        )
        available = set()
        for row in data["countries"]:
            _require(isinstance(row, dict) and _matches(_COUNTRY, row.get("country")))
            # addresses may be a 0/1 availability indicator, never a guaranteed quantity.
            if row.get("available") is not False and _integer(row.get("addresses")):
                available.add(row["country"])
        options = {}
        for row in data["purchase_products"]:
            _require(isinstance(row, dict))
            country, days = row.get("country"), row.get("days")
            _require(
                _matches(_COUNTRY, country)
                and _integer(days)
                and row.get("currency") == "RUB"
                and _integer(row.get("price_minor"))
                and _integer(row.get("min_count"))
                and _integer(row.get("max_count"))
            )
            if country not in available or row["min_count"] > 1:
                continue
            fixed = row.get("fixed_count")
            if fixed is not None and (not _integer(fixed) or fixed != 1):
                continue
            _require((country, days) not in options)
            # UDP is quoted separately. Only the server quote confirms current eligibility.
            udp = all(
                item.get("udp_initial_available", True) is True and item.get("udp", True) is True
                for item in (data, row)
            )
            options[country, days] = dict(
                country=country,
                days=days,
                udp=udp,
                max_count=min(100, data["max_count"], row["max_count"], fixed or 100),
                cost_minor=row["price_minor"],
            )
        return [options[key] for key in sorted(options)]

    def quote(self, selection: dict, customer_ref: str) -> dict:
        _input(isinstance(selection, dict) and _matches(_REF, customer_ref))
        kind = selection.get("kind")
        if kind == "purchase":
            _input(
                set(selection) == {"kind", "country", "days", "count", "udp"}
                and _matches(_COUNTRY, selection["country"])
                and _integer(selection["days"])
                and _integer(selection["count"], 1, 100)
                and type(selection["udp"]) is bool
            )
            count = selection["count"]
        else:
            _input(_ids(selection.get("proxy_ids"), 1))
            if kind == "renew":
                _input(set(selection) == {"kind", "days", "proxy_ids"} and _integer(selection["days"]))
            else:
                _input(
                    kind == "udp"
                    and set(selection) <= {"kind", "proxy_ids", "udp_mode"}
                    and selection.get("udp_mode", "connect") in ("connect", "extend")
                )
            count = len(selection["proxy_ids"])
        data = self._request("POST", "/me/static/quotes", dict(selection, customer_ref=customer_ref))
        _require(
            _matches(_QUOTE, data.get("quote_id"))
            and _integer(data.get("expires_at"))
            and data.get("test_mode") is False
            and data.get("kind") == kind
            and data.get("customer_ref") == customer_ref
            and _integer(data.get("count"))
            and data["count"] == count
            and _ids(data.get("proxy_ids"))
        )
        _require(set(data["proxy_ids"]) == set(selection.get("proxy_ids", [])))
        for key in ("country", "days"):
            if key in data:
                _require(data[key] == selection.get(key))
        has_udp = kind == "udp" or selection.get("udp", False)
        _require(has_udp == ("udp_amount_minor" in data))
        total = _money(data)
        if has_udp and data.get("udp") is not None:
            udp = data["udp"]
            _require(udp.get("mode", "connect") == selection.get("udp_mode", "connect"))
            if "per_access_minor" in udp:
                _require(
                    _integer(udp["per_access_minor"])
                    and udp["per_access_minor"] * count == data["udp_amount_minor"]
                )
        if data["expires_at"] <= int(time.time()):
            raise UpstreamError("quote_expired", 409)
        return dict(quote_id=data["quote_id"], expires_at=data["expires_at"], cost_minor=total)

    def confirm(self, quote_id: str, idempotency_key: str) -> dict:
        _input(_matches(_QUOTE, quote_id) and _matches(r"[A-Za-z0-9._-]{8,128}", idempotency_key))
        data = self._request("POST", "/me/static/confirm", {"quote_id": quote_id}, idempotency_key)
        return _operation(data, quote_id=quote_id)

    def operation(self, operation_id: str) -> dict:
        _input(_matches(_OP, operation_id))
        data = self._request("GET", f"/me/static/operations/{operation_id}")
        return _operation(data, operation_id=operation_id)

    def reconcile(self, operation_id: str) -> dict:
        _input(_matches(_OP, operation_id))
        data = self._request("POST", f"/me/static/operations/{operation_id}/reconcile", {})
        return _operation(data, operation_id=operation_id)

    def proxies(self, customer_ref: str) -> list[dict]:
        _input(_matches(_REF, customer_ref))
        data = self._request("GET", "/me/static/proxies?" + urlencode({"customer_ref": customer_ref}))
        _require(data.get("customer_ref") == customer_ref and isinstance(data.get("proxies"), list))
        results, seen = [], set()
        now = int(time.time())
        for row in data["proxies"]:
            _require(isinstance(row, dict) and row.get("customer_ref", customer_ref) == customer_ref)
            pid, country, expires = row.get("proxy_id"), row.get("country"), row.get("expires")
            _require(_matches(_PROXY, pid) and pid not in seen and type(row.get("active")) is bool)
            seen.add(pid)
            if not row["active"]:
                continue
            _require(_integer(expires))
            if expires <= now:
                continue
            host, port = row.get("host"), row.get("port")
            login, password = row.get("login"), row.get("password")
            _require(
                _matches(_COUNTRY, country)
                and _integer(port, 1, 65535)
                and _matches(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}", host)
                and _matches(r"[!-9;-~]{1,256}", login)
                and _matches(r"[!-9;-~]{1,256}", password)
            )
            udp = row.get("udp")
            _require(isinstance(udp, dict))
            until = udp.get("until") if udp.get("state") == "active" else None
            if udp.get("state") == "active":
                _require(_integer(until) and now < until <= expires)
            results.append(
                dict(
                    id=pid,
                    country=country,
                    expires_at=expires,
                    udp_until=until,
                    http=f"{host}:{port}:{login}:{password}",
                    socks5=f"{host}:1081:{login}:{password}",
                )
            )
        return results

    def rotation_catalog(self):
        data = self._request("GET", "/me/rotation/catalog")
        _require(data.get("product") == "rotation" and data.get("currency") == "RUB"
                 and data.get("test_mode") is False and data.get("access_scope") == "pool"
                 and type(data.get("purchase_enabled")) is bool and isinstance(data.get("packages"), list))
        if not data["purchase_enabled"]:
            return []
        rows = []
        for item in data["packages"]:
            _require(isinstance(item, dict))
            package = item.get("package_id")
            _require(package in ("gb-1", "gb-10", "gb-50", "unlimited-30")
                     and item.get("currency") == "RUB" and _integer(item.get("amount_minor")))
            unit, n = package.split("-")
            _require(item.get("kind") == unit and item.get("gb") == (int(n) if unit == "gb" else None)
                     and item.get("days") == (30 if unit == "unlimited" else None))
            rows.append(dict(package_id=package, cost_minor=item["amount_minor"]))
        _require(len({r["package_id"] for r in rows}) == len(rows))
        return rows

    def rotation_quote(self, package, ref):
        _input(_matches(_REF, ref) and package in ("gb-1", "gb-10", "gb-50", "unlimited-30"))
        data = self._request("POST", "/me/rotation/quotes", {"package_id": package, "customer_ref": ref})
        _require(data.get("test_mode") is False and data.get("kind") == "rotation"
                 and data.get("purchase_available") is True and data.get("customer_ref") == ref
                 and data.get("package_id") == package and _matches(_QUOTE, data.get("quote_id"))
                 and _integer(data.get("expires_at"), int(time.time()) + 1))
        return dict(quote_id=data["quote_id"], cost_minor=_money(data), expires_at=data["expires_at"])

    def rotation_operation(self, *, op=None, quote=None, idem=None, recover=False):
        if op:
            _input(_matches(_OP, op))
            path = "/me/rotation/operations/" + op
            data = self._request("POST", path + "/reconcile", {}) if recover else self._request("GET", path)
        else:
            _input(_matches(_QUOTE, quote) and _matches(r"[A-Za-z0-9._-]{8,128}", idem))
            data = self._request("POST", "/me/rotation/confirm", {"quote_id": quote}, idem)
        state, access = data.get("state"), data.get("access_id")
        _require(data.get("kind") == "rotation" and data.get("test_mode") is False
                 and _matches(_OP, data.get("operation_id")) and (not op or data["operation_id"] == op)
                 and _matches(_QUOTE, data.get("quote_id")) and (not quote or data["quote_id"] == quote)
                 and _matches(_REF, data.get("customer_ref")) and isinstance(state, str) and state in _STATES
                 and type(data.get("needs_attention")) is bool
                 and (_matches(r"ord-[a-z0-9]{12,32}", access) if state == "COMPLETED" else access is None))
        return dict(kind="rotation", operation_id=data["operation_id"], quote_id=data["quote_id"],
                    state=state, customer_ref=data["customer_ref"], cost_minor=_money(data),
                    needs_attention=data["needs_attention"], package_id=data.get("package_id"),
                    proxy_ids=[access] if access else [])

    def rotation_portfolio(self, ref, wanted):
        """Read only this buyer once per page and match the original sale before displaying details."""
        _input(_matches(_REF, ref))
        result = {}
        cursor = 0
        while len(result) < len(wanted):
            page = self._request("GET", "/me/rotation/proxies?" + urlencode(dict(customer_ref=ref, cursor=cursor)))
            rows = page.get("proxies")
            _require(page.get("customer_ref") == ref and isinstance(rows, list) and len(rows) <= 20)
            for data in rows:
                _require(isinstance(data, dict) and data.get("customer_ref") == ref)
                access = data.get("access_id")
                _require(_matches(r"ord-[a-z0-9]{12,32}", access) and access not in result)
                if access in wanted:
                    op, package = wanted[access]
                    result[access] = self._rotation_access(data, op, ref, access, package)
            if page.get("next_cursor") is None:
                break
            _require(page["next_cursor"] == cursor + 20 and cursor < 10000)
            cursor += 20
        return result

    @staticmethod
    def _rotation_access(data, op, ref, access, package):
        _require(_matches(_OP, op))
        p = data.get("pool")
        _require(data.get("kind") == "rotation" and data.get("test_mode") is False
                 and data.get("state") == "COMPLETED" and data.get("operation_id") == op
                 and data.get("customer_ref") == ref and data.get("access_id") == access
                 and data.get("package_id") == package and isinstance(p, dict))
        t = p.get("traffic")
        _require(isinstance(t, dict) and type(p.get("active")) is bool and type(p.get("editable")) is bool
                 and (p.get("country") is None or _matches(_COUNTRY, p.get("country"))))
        choices = p.get("countries", [])
        _require(isinstance(choices, list) and all(_matches(_COUNTRY, x) for x in choices))
        gb = package.startswith("gb-")
        _require(t.get("unlimited") is (not gb) and _integer(t.get("updated_at")))
        if gb:
            _require(_integer(t.get("remaining_bytes"), 0) and t.get("total_bytes") == int(package[3:]) * 2**30
                     and t["remaining_bytes"] <= t["total_bytes"] and t.get("expires_at") is None)
        else:
            _require(_integer(t.get("expires_at")) and t.get("remaining_bytes") is None)
        out = dict(kind="rotation", package_id=package, active=p["active"], country=p.get("country"),
                   editable=p["editable"], countries=choices, remaining_bytes=t.get("remaining_bytes"),
                   total_bytes=t.get("total_bytes"), expires_at=t.get("expires_at"), updated_at=t["updated_at"])
        if p["active"]:
            c = data.get("credentials")
            _require(isinstance(c, dict) and c.get("host") == "rotate.psnode.me" and c.get("http_port") == 3129
                     and c.get("socks5_port") == 1081 and _matches(r"[A-Za-z0-9_-]{1,80}", c.get("login"))
                     and _matches(r"[A-Za-z0-9_-]{1,128}", c.get("password")))
            for key, port in (("http", 3129), ("socks5", 1081)):
                out[key] = f"rotate.psnode.me:{port}:{c['login']}:{c['password']}"
        return out

    def rotation_country(self, op, access, before, country, idem):
        _input(_matches(_OP, op) and _matches(r"ord-[a-z0-9]{12,32}", access))
        _input(all(cc is None or _matches(_COUNTRY, cc) for cc in (before, country)))
        _input(_matches(r"[A-Za-z0-9._-]{8,128}", idem))
        data = self._request("POST", "/me/rotation/operations/" + op + "/country",
                             dict(access_id=access, country=country, expected_country=before), idem)
        _require(data.get("access_id") == access and "country" in data and data["country"] == country)
        return {"country": country}
