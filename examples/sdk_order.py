"""Read the retail catalog or request an unpaid quote. No payment or purchase calls."""

from __future__ import annotations

import argparse
import json
import os
import sys
from uuid import UUID

from soxy_store import APIError, Client


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action")
    sub.add_parser("catalog", help="Read the retail catalog (default)")
    quote = sub.add_parser("quote", help="Create or look up an unpaid order")
    quote.add_argument("country", help="Two-letter country from the live catalog")
    quote.add_argument("days", type=int)
    quote.add_argument("count", type=int)
    quote.add_argument("--udp", action="store_true")
    args = parser.parse_args()
    try:
        # Never pass the merchant token to a buyer or include it in a URL.
        shop = Client(os.environ["SOXY_PUBLIC_URL"], os.environ["SOXY_STORE_TOKEN"], timeout=60)
        if args.action == "quote":
            # Use a persisted UUID for the purchase intent. A retry must reuse it.
            order = shop.create_order(
                os.environ["SOXY_EXAMPLE_BUYER"],
                idempotency_key=UUID(os.environ["SOXY_EXAMPLE_KEY"]),
                country=args.country,
                days=args.days,
                count=args.count,
                udp=args.udp,
            )
            # Keep internal accounting and buyer data out of terminal output.
            fields = ("id", "state", "amount_minor", "currency", "expires_at")
            result = {key: order[key] for key in fields}
        else:
            result = shop.catalog()
        print(json.dumps(result, indent=2))
    except (KeyError, ValueError):
        print("Check environment variables and order parameters in docs/API.md.", file=sys.stderr)
        return 2
    except APIError as error:
        print(
            f"Store API request failed (HTTP status {error.status}). Keep the original UUID.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
