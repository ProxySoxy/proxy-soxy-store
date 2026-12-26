"""SQLite wallet integration for one merchant. Existing user authentication is required."""

from __future__ import annotations

import asyncio
import secrets
import sqlite3
import time
from contextlib import closing

from soxy_store import Client


class Wallet:
    """Keep the debit and the notification queue in the SAME merchant database."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS wallets(
                buyer TEXT PRIMARY KEY, balance_minor INTEGER NOT NULL CHECK(balance_minor>=0));
              CREATE TABLE IF NOT EXISTS proxy_debits(
                sale TEXT PRIMARY KEY, buyer TEXT NOT NULL, amount INTEGER NOT NULL,
                reference TEXT NOT NULL UNIQUE, recorded INTEGER, created INTEGER NOT NULL,
                last_attempt INTEGER NOT NULL DEFAULT 0);
            """)

    async def debit_once(self, **kwargs):
        return await asyncio.to_thread(self.debit, **kwargs)

    def debit(self, *, order_id, buyer_id, amount_minor, currency, expires_at):
        """Pass only verified order details after explicit consent from this buyer."""
        if currency != "RUB" or type(amount_minor) is not int or amount_minor < 1:
            raise ValueError("Invalid payment")
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT buyer,amount,reference FROM proxy_debits WHERE sale=?", (order_id,)
            ).fetchone()
            if prior:
                if prior[:2] != (buyer_id, amount_minor):
                    raise ValueError("Payment conflict")
                return prior[2]
            now = int(time.time())
            if now + 5 >= expires_at:
                raise ValueError("Invoice expired")
            changed = db.execute(
                """UPDATE wallets SET balance_minor=balance_minor-?
                            WHERE buyer=? AND balance_minor>=?""",
                (amount_minor, buyer_id, amount_minor),
            )
            if changed.rowcount != 1:
                return None
            reference = "wallet:" + secrets.token_hex(16)
            db.execute(
                "INSERT INTO proxy_debits VALUES(?,?,?,?,NULL,?,0)",
                (order_id, buyer_id, amount_minor, reference, now),
            )
            return reference

    def flush(self, client: Client, limit=50):
        """Call periodically, including after a crash. Never debits or credits the wallet."""
        with closing(sqlite3.connect(self.path)) as db:
            pending = db.execute(
                """SELECT sale,buyer,amount,reference FROM proxy_debits
                   WHERE recorded IS NULL ORDER BY last_attempt,created LIMIT ?""",
                (limit,),
            ).fetchall()
        from soxy_store import APIError

        failures = []
        for sale, buyer, amount, ref in pending:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("UPDATE proxy_debits SET last_attempt=? WHERE sale=?", (time.time_ns(), sale))
            try:
                result = client.settle(sale, buyer, amount_minor=amount, currency="RUB", reference=ref)
            except APIError as error:
                failures.append((sale, error.code))
                continue
            if result.get("payment_recorded") is not True:
                failures.append((sale, "not_recorded"))
                continue
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "UPDATE proxy_debits SET recorded=? WHERE sale=? AND reference=?",
                    (int(time.time()), sale, ref),
                )
        return failures
