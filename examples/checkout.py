"""Hosted payment page integration. Use with the merchant's authenticated provider SDK."""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import Protocol

from soxy_store import Client


@dataclass(frozen=True)
class Invoice:
    id: str
    account: str
    order_id: str
    amount_minor: int
    currency: str
    state: str
    url: str
    expires_at: int


class Gateway(Protocol):
    """Normalize create/get from your PSP. Map only final captured funds to 'paid'."""

    account: str
    name: str

    def issue(
        self, *, idempotency_key: str, order_id: str, amount_minor: int, currency: str, expires_at: int
    ) -> Invoice: ...

    def fetch(self, invoice_id: str) -> Invoice: ...


def _check(invoice, gateway, order):
    if (
        not invoice.id
        or invoice.account != gateway.account
        or invoice.order_id != order["id"]
        or type(invoice.amount_minor) is not int
        or invoice.amount_minor != order["amount_minor"]
        or invoice.currency != order["currency"]
    ):
        raise ValueError("Invoice mismatch")


def prepare(shop: Client, gateway: Gateway, buyer: str, order_id: str, save_once) -> dict:
    """Call from a logged-in checkout handler. One gateway and account per order."""
    order = shop.order(order_id, buyer)
    if order["state"] != "awaiting_payment":
        raise ValueError("This order is not payable")
    if order["checkout_url"]:
        return order
    account = shop.account()
    if not account.get("worker_ready") or account["balance_minor"] < order["wholesale_minor"]:
        raise ValueError("Try again later")
    deadline = order["expires_at"] - 5
    if deadline <= time.time():
        raise ValueError("Invoice expired")
    invoice = gateway.issue(
        idempotency_key=order_id,
        order_id=order_id,
        amount_minor=order["amount_minor"],
        currency=order["currency"],
        expires_at=deadline,
    )
    _check(invoice, gateway, order)
    if invoice.state != "pending" or not time.time() < invoice.expires_at <= deadline:
        raise ValueError("Check the original invoice")
    # Persist a one-to-one binding before exposing the invoice. Reject any conflicting binding.
    save_once(gateway.name, gateway.account, invoice.id, order_id, buyer)
    return shop.checkout(order_id, buyer, checkout_url=invoice.url)


def verified_event(shop: Client, gateway: Gateway, invoice_id: str, lookup) -> dict:
    """Run after webhook signature verification. Retry delivery until durably acknowledged."""
    order_id, buyer = lookup(gateway.name, gateway.account, invoice_id)
    order = shop.order(order_id, buyer)
    payment = gateway.fetch(invoice_id)
    _check(payment, gateway, order)
    if payment.id != invoice_id or payment.state != "paid":
        raise ValueError("Payment is not confirmed")
    # Preserve the same receipt for redeliveries regardless of webhook event ID.
    ref = hashlib.sha256("\0".join([gateway.name, gateway.account, invoice_id]).encode()).hexdigest()
    return shop.settle(
        order_id,
        buyer,
        reference="psp:" + ref,
        amount_minor=payment.amount_minor,
        currency=payment.currency,
    )
