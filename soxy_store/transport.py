"""Bounded JSON exchange shared by the SDK and supplier adapter. One request, no redirect."""

from __future__ import annotations

import json
import ssl
from contextlib import contextmanager

MAX_RESPONSE = 8 * 1024 * 1024


def tls():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    return context


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Non-unique JSON field")
    return result


def _invalid(value):
    raise ValueError("Invalid JSON number")


def read_object(response):
    raw = response.read(MAX_RESPONSE + 1)
    if (
        len(raw) > MAX_RESPONSE
        or (isinstance(response.length, int) and response.length > 0)
        or response.headers.get_content_type() != "application/json"
    ):
        raise ValueError("Invalid HTTP payload")
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_invalid)
    if type(result) is not dict:
        raise ValueError("Expected a JSON object")
    return result


@contextmanager
def exchange(connection, method, path, token, body=None, key=None):
    try:
        connection.set_debuglevel(0)
        headers = {"Accept": "application/json", "Authorization": "Bearer " + token}
        payload = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
        if key is not None:
            headers["Idempotency-Key"] = key
        connection.request(method, path, body=payload, headers=headers)
        yield connection.getresponse()
    finally:
        connection.close()
