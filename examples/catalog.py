"""One catalog for a merchant's own products and proxy quotes, priced in RUB.

Resolve buyer_id on the server. Persist the UUID with the buyer and selection
before calling checkout. Each checkout handles one product and returns an
offer for confirmation. Payment and fulfilment are separate steps.
"""

from uuid import UUID

from soxy_store import Client


class Catalog:
    def __init__(self, shop: Client, local_items, local_checkout):
        self.shop = shop
        self.local_items = local_items
        self.local_checkout = local_checkout

    def _local(self, buyer_id):
        for row in self.local_items(buyer_id):
            yield {
                "id": "local:" + row["sku"],
                "kind": "local",
                "title": row["title"],
                "price_minor": row["price_minor"],
                "currency": "RUB",
                "max_count": row["max_count"],
                "udp": False,
            }

    def _proxies(self):
        for row in self.shop.catalog()["items"]:
            country, days = row["country"], row["days"]
            yield {
                "id": f"proxy:{country}:{days}",
                "kind": "proxy",
                "title": f"HTTP / SOCKS5 · {country} · {days} d",
                "price_minor": row["price_minor"],
                "currency": "RUB",
                "max_count": row["max_count"],
                "udp": row["udp"],
                "country": country,
                "days": days,
            }

    def items(self, buyer_id: str) -> list[dict]:
        return [*self._local(buyer_id), *self._proxies()]

    def checkout(self, buyer_id: str, selection: dict, *, idempotency_key: str | UUID):
        """Accept only the item ID, quantity and optional UDP choice from the UI."""
        if type(selection) is not dict or not isinstance(selection.get("id"), str):
            raise ValueError("Invalid selection")
        item_id, count = selection["id"], selection.get("count")
        local = item_id.startswith("local:")
        fields = {"id", "count"} if local else {"id", "count", "udp"}
        udp = selection.get("udp", False)
        if selection.keys() - fields or type(count) is not int or count < 1 or type(udp) is not bool:
            raise ValueError("Invalid selection")

        # Re-read only the relevant catalog. Local checkout never contacts the Store API.
        rows = self._local(buyer_id) if local else self._proxies()
        matches = [row for row in rows if row["id"] == item_id]
        if len(matches) != 1 or count > matches[0]["max_count"] or (udp and not matches[0]["udp"]):
            raise ValueError("Item unavailable")
        item = matches[0]
        key = str(UUID(str(idempotency_key)))
        if local:
            return self.local_checkout(
                buyer_id=buyer_id, sku=item["id"].removeprefix("local:"), count=count, idempotency_key=key
            )

        order = self.shop.create_order(
            buyer_id, idempotency_key=key, country=item["country"], days=item["days"], count=count, udp=udp
        )
        return {field: order[field] for field in ("id", "state", "amount_minor", "currency", "expires_at")}
