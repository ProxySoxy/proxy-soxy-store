"""Серверный клиент Proxy Soxy Store на Python 3.11+.

Храните Bearer-ключ только на сервере. Методы возвращают JSON-объекты.
В асинхронном приложении используйте await asyncio.to_thread(client.catalog).
Повтор записи после тайм-аута требует сверки исходного заказа.
"""

from __future__ import annotations

import http.client
import math
import re
from ipaddress import ip_address
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from .transport import exchange, read_object, tls

__all__ = ["APIError", "Client"]

Result = dict[str, Any]
_STATES = {
    "awaiting_payment",
    "processing",
    "issued",
    "review",
    "declined",
    "expired",
    "cancelled",
}


class APIError(Exception):
    """status равен 0 при ошибке транспорта. code предназначен для обработки в коде."""

    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        # Не включаем ответ сервера, URL, код ошибки из тела или входные данные.
        super().__init__(f"Ошибка Store API (HTTP {status})" if status else "Нет ответа Store API")


def _text(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError("Ожидалась непустая строка")
    return value


def _positive(value: int) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("Ожидалось целое положительное число")
    return value


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", _text(value)):
        raise ValueError("Некорректный идентификатор заказа или прокси")
    return value


def _parse_url(value: str, *, base: bool = False):
    try:
        if not isinstance(value, str) or re.search(r"[\\\s\x00-\x1f\x7f]", value):
            raise ValueError
        url = urlsplit(value)
        if not url.hostname or "@" in url.netloc or "%" in url.netloc or url.netloc.endswith(":"):
            raise ValueError
        if url.port == 0:
            raise ValueError
        if url.scheme != "https" and not (
            base and url.scheme == "http" and ip_address(url.hostname).is_loopback
        ):
            raise ValueError
        if base:
            if "?" in value or "#" in value or not re.fullmatch(r"(?:/[A-Za-z0-9_~-]+)*/?", url.path):
                raise ValueError
            if url.path.rstrip("/").endswith("/v1"):
                raise ValueError
        return url
    except (ValueError, UnicodeError):
        raise ValueError("Проверьте адрес сервиса и протокол подключения") from None


def _checked_order(data: Result, buyer_id: str | None, order_id: str | None = None) -> Result:
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("buyer_id"), str)
        or (buyer_id is not None and data["buyer_id"] != buyer_id)
        or not isinstance(data.get("id"), str)
        or not re.fullmatch(r"[a-f0-9]{32}", data["id"])
        or (order_id is not None and data["id"] != order_id)
        or data.get("currency") != "RUB"
        or type(data.get("amount_minor")) is not int
        or data["amount_minor"] <= 0
        or type(data.get("expires_at")) is not int
        or not isinstance(data.get("state"), str)
        or data["state"] not in _STATES
    ):
        raise APIError(200, "invalid_order")
    return data


class Client:
    """base_url указывает на корень сервиса без /v1. Один запрос на каждый вызов."""

    def __init__(self, base_url: str, token: str, *, timeout: float = 10):
        self._url = _parse_url(base_url, base=True)
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise ValueError("Недопустимый ключ Store API")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Проверьте тайм-аут")
        self._token = token
        self._timeout = timeout

    def _request(self, path: str, data: Result | None = None, *, key: str | None = None) -> Result:
        url = self._url
        status = 0
        try:
            if url.scheme == "https":
                conn = http.client.HTTPSConnection(
                    url.hostname, port=url.port, timeout=self._timeout, context=tls()
                )
            else:
                conn = http.client.HTTPConnection(url.hostname, port=url.port, timeout=self._timeout)
            with exchange(
                conn,
                "GET" if data is None else "POST",
                url.path.rstrip("/") + "/v1" + path,
                self._token,
                data,
                key,
            ) as response:
                status = response.status
                if 300 <= status < 400:
                    raise APIError(status, "redirect")
                result = read_object(response)
        except (OSError, http.client.HTTPException, OverflowError):
            raise APIError(0, "transport") from None
        except (ValueError, RecursionError):
            raise APIError(status, "invalid_response") from None
        if not 200 <= status < 300 or "error" in result:
            code = result.get("error")
            if not isinstance(code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                code = "invalid_response"
            raise APIError(status, code)
        return result

    def account(self) -> Result:
        """Оптовый баланс магазина. Эти данные предназначены только для продавца."""
        return self._request("/account")

    def catalog(self) -> Result:
        return self._request("/catalog")

    def session(self, buyer_id: str, *, origin: str = "", language: str = "ru") -> Result:
        """buyer_id берите из своей авторизации. Не журналируйте URL с временным токеном."""
        if language not in ("ru", "en") or not isinstance(origin, str):
            raise ValueError("Проверьте язык и origin")
        return self._request(
            "/sessions",
            {"buyer_id": _text(buyer_id), "origin": origin, "language": language},
        )

    def rotation_catalog(self) -> Result:
        return self._request("/rotation/catalog")

    def create_rotation(self, buyer_id: str, package_id: str, *, idempotency_key: str | UUID) -> Result:
        if package_id not in ("gb-1", "gb-10", "gb-50", "unlimited-30"):
            raise ValueError("Invalid rotation package")
        body = dict(buyer_id=_text(buyer_id), kind="rotation", package_id=package_id)
        return _checked_order(self._request("/orders", body, key=str(UUID(str(idempotency_key)))), buyer_id)

    def set_country(self, buyer_id, asset, expected_country, country, *, idempotency_key: str | UUID) -> Result:
        if any(c is not None and not re.fullmatch(r"[A-Z]{2}", _text(c)) for c in (expected_country, country)):
            raise ValueError("Invalid country")
        body = dict(buyer_id=_text(buyer_id), expected_country=expected_country, country=country)
        return self._request("/rotation/" + _identifier(asset) + "/country", body,
                             key=str(UUID(str(idempotency_key))))

    def create_order(
        self,
        buyer_id: str,
        *,
        idempotency_key: str | UUID,
        kind: str = "purchase",
        country: str | None = None,
        days: int | None = None,
        count: int = 1,
        udp: bool = False,
        proxy_ids: list[str] | None = None,
        udp_mode: str | None = None,
    ) -> Result:
        """Сохраните UUID до первого запроса. Для того же намерения используйте тот же UUID."""
        try:
            key = str(UUID(str(idempotency_key)))
        except ValueError:
            raise ValueError("Для заказа требуется ключ идемпотентности UUID") from None
        payload = {"buyer_id": _text(buyer_id), "kind": kind}
        if kind == "purchase":
            if (
                not re.fullmatch(r"[A-Z]{2}", _text(country))
                or type(udp) is not bool
                or proxy_ids is not None
                or udp_mode is not None
            ):
                raise ValueError("Проверьте параметры покупки")
            payload.update(country=country, days=_positive(days), count=_positive(count), udp=udp)
        elif kind in ("renew", "udp"):
            if (
                country is not None
                or count != 1
                or udp is not False
                or not isinstance(proxy_ids, list)
                or not proxy_ids
            ):
                raise ValueError("Укажите список прокси для выбранной операции")
            payload["proxy_ids"] = [_identifier(i) for i in proxy_ids]
            if len(set(proxy_ids)) != len(proxy_ids):
                raise ValueError("Список прокси содержит повторы")
            if kind == "renew":
                if udp_mode is not None:
                    raise ValueError("Параметр udp_mode доступен только для UDP")
                payload["days"] = _positive(days)
            elif days is not None or udp_mode not in (None, "connect", "extend"):
                raise ValueError("Проверьте параметры подключения UDP")
            elif udp_mode:
                payload["udp_mode"] = udp_mode
        else:
            raise ValueError("Неизвестный тип заказа")
        return _checked_order(self._request("/orders", payload, key=key), buyer_id)

    def order(self, order_id: str, buyer_id: str) -> Result:
        path = "/orders/" + _identifier(order_id) + "?" + urlencode({"buyer_id": _text(buyer_id)})
        return _checked_order(self._request(path), buyer_id, order_id)

    def orders(
        self,
        buyer_id: str | None = None,
        *,
        state: str | None = None,
        after: int | None = None,
    ) -> Result:
        """Без buyer_id возвращается список всего магазина. Не передавайте его покупателю."""
        if state is not None and state not in _STATES:
            raise ValueError("Неизвестное состояние заказа")
        filters = {}
        if buyer_id is not None:
            filters["buyer_id"] = _text(buyer_id)
        if state is not None:
            filters["state"] = state
        if after is not None:
            filters["after"] = _positive(after)
        query = urlencode(filters)
        result = self._request("/orders" + ("?" + query if query else ""))
        cursor = result.get("next")
        if not isinstance(result.get("items"), list) or (
            cursor is not None and (type(cursor) is not int or cursor <= 0)
        ):
            raise APIError(200, "invalid_response")
        for item in result["items"]:
            _checked_order(item, buyer_id)
        return result

    def proxies(self, buyer_id: str) -> Result:
        """Возвращает реквизиты доступа. Показывайте их только авторизованному владельцу."""
        return self._request("/proxies?" + urlencode({"buyer_id": _text(buyer_id)}))

    def _action(self, action: str, order_id: str, buyer_id: str, **fields: Any) -> Result:
        path = "/orders/" + _identifier(order_id) + "/" + action
        result = self._request(path, dict(buyer_id=_text(buyer_id), **fields))
        return _checked_order(result, buyer_id, order_id)

    def settle(
        self,
        order_id: str,
        buyer_id: str,
        *,
        reference: str,
        amount_minor: int,
        currency: str = "RUB",
    ) -> Result:
        """Только после проверки платежа продавцом. reference — постоянный ID проводки."""
        if currency != "RUB":
            raise ValueError("Ожидалась сумма в копейках RUB")
        result = self._action(
            "settle",
            order_id,
            buyer_id,
            reference=_text(reference),
            amount_minor=_positive(amount_minor),
            currency=currency,
        )
        if result["amount_minor"] != amount_minor:
            raise APIError(200, "amount_mismatch")
        return result

    def checkout(self, order_id: str, buyer_id: str, *, checkout_url: str) -> Result:
        _parse_url(checkout_url)
        return self._action("checkout", order_id, buyer_id, checkout_url=checkout_url)

    def cancel(self, order_id: str, buyer_id: str) -> Result:
        return self._action("cancel", order_id, buyer_id)

    def recover(self, order_id: str, buyer_id: str) -> Result:
        """Сверяет ранее оплаченную операцию. Не списывайте деньги повторно."""
        return self._action("recover", order_id, buyer_id)
