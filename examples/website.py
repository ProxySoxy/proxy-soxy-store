"""Attach to a Flask website with existing authenticated sessions and CSRF protection."""

from __future__ import annotations

import secrets
from urllib.parse import urlsplit

from flask import abort, render_template_string, request, session

from soxy_store import Client

PAGE = """
<div id="shop"></div>
<dialog id="pay">
  <form method="dialog">
    <p id="question"></p>
    <button value="back">Назад</button>
    <button value="ok">Оплатить с баланса</button>
  </form>
</dialog>
<p id="status" role="status"></p>
<script src="{{ origin }}/widget/embed.js"></script>
<script>
const pay = document.querySelector('#pay'), notice = document.querySelector('#status');
ProxySoxy.mount({
  target: '#shop', url: {{ url|tojson }},
  onCheckout({order_id, amount_minor, currency}) {
    if (pay.open) return;
    document.querySelector('#question').textContent =
      'Списать ' + (amount_minor/100).toFixed(2) + ' ' + currency + ' с вашего баланса?';
    pay.returnValue = 'back';
    pay.onclose = async () => {
      if (pay.returnValue !== 'ok') return;
      try {
        const response = await fetch('/store/pay', {
          method:'POST', headers:{'X-CSRF-Token':{{ csrf|tojson }},'Content-Type':'application/json'},
          body:JSON.stringify({order_id, amount_minor})
        });
        notice.textContent = response.status === 402 ? 'Недостаточно средств.' :
          response.status === 200 ? 'Платёж принят. Откройте «Заказы».' : 'Проверьте статус заказа.';
      } catch {
        notice.textContent = 'Проверьте статус заказа перед повторной оплатой.';
      }
    };
    pay.showModal();
  }
});
</script>
"""


def attach(app, shop: Client, wallet, *, website_origin, store_origin):
    """Use one payment rail per order. This example only permits the merchant wallet."""

    def identity():
        # Set by the site's login handler. Never take this from a query parameter.
        if not session.get("user_id"):
            abort(401)
        return "web_" + str(session["user_id"])

    @app.get("/store")
    def storefront():
        result = shop.session(identity(), origin=website_origin)
        url = urlsplit(result["url"])
        if url.scheme + "://" + url.netloc != store_origin or url.path != "/widget/":
            abort(502)
        csrf = session.setdefault("store_csrf", secrets.token_hex(32))
        return (
            render_template_string(PAGE, url=result["url"], origin=store_origin, csrf=csrf),
            200,
            {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"},
        )

    @app.post("/store/pay")
    def pay():
        buyer = identity()
        token = request.headers.get("X-CSRF-Token", "")
        if (
            request.headers.get("Origin") != website_origin
            or not token.isascii()
            or not token
            or not secrets.compare_digest(token, session.get("store_csrf", ""))
        ):
            abort(403)
        body = request.get_json()
        if (
            type(body) is not dict
            or not isinstance(body.get("order_id"), str)
            or type(body.get("amount_minor")) is not int
        ):
            abort(400)
        try:
            order = shop.order(body["order_id"], buyer)
        except ValueError:
            abort(400)
        if (
            order["state"] != "awaiting_payment"
            or order["checkout_url"]
            or order["amount_minor"] != body["amount_minor"]
        ):
            abort(409)
        account = shop.account()
        if not account.get("worker_ready") or account["balance_minor"] < order["wholesale_minor"]:
            abort(503)
        amount = order["amount_minor"]
        try:
            ref = wallet.debit(
                order_id=order["id"],
                buyer_id=buyer,
                amount_minor=amount,
                currency=order["currency"],
                expires_at=order["expires_at"],
            )
        except ValueError:
            abort(409)
        if not ref:
            return {"error": "insufficient_balance"}, 402
        # A failed response leaves the original debit queued in wallet.flush().
        result = shop.settle(order["id"], buyer, amount_minor=amount, currency="RUB", reference=ref)
        return {"state": result["state"]}, (200 if result["state"] in ("processing", "issued") else 202)
