"""Short-lived confirmations and interprocess duplicate protection for local submissions."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from core.orders import InvalidOrder, OrderRequest

CONFIRM_TTL = 60
DUPLICATE_TTL = 600


class OrderConflict(InvalidOrder):
    pass


_CONFLICT = "相同订单正在提交或近期已提交，请先在官方 App 核对"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _recipients(order, account, buyers):
    return {
        _digest([identity, order.ticket_id, buyer])
        for identity in (("env", order.env_file.casefold()), ("account", account))
        for buyer in buyers or ("",)
    }


class OrderGuard:
    """Only opaque digests are stored. No raw login, payment or buyer data."""

    def __init__(self, root, clock=time.time):
        self.root = Path(root)
        self.path = self.root / "config" / "order_guard.sqlite3"
        self.clock = clock

    @contextmanager
    def _transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        try:
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("CREATE TABLE IF NOT EXISTS confirmations "
                             "(token TEXT PRIMARY KEY, intent TEXT NOT NULL, expires REAL NOT NULL)")
                conn.execute("CREATE TABLE IF NOT EXISTS submissions "
                             "(recipient TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL)")
                now = self.clock()
                conn.execute("DELETE FROM confirmations WHERE expires <= ?", (now,))
                conn.execute("DELETE FROM submissions WHERE expires <= ?", (now,))
                yield conn
        finally:
            conn.close()

    def issue(self, order: OrderRequest, account: str) -> str:
        token = secrets.token_urlsafe(32)
        with self._transaction() as conn:
            conn.execute("INSERT INTO confirmations VALUES (?, ?, ?)",
                         (_digest(token), _digest([asdict(order), account]), self.clock() + CONFIRM_TTL))
        return token

    def consume(self, order, account, token):
        if not isinstance(token, str) or not 1 <= len(token) <= 128:
            raise OrderConflict("请先模拟并确认本次订单")
        with self._transaction() as conn:
            used = conn.execute("DELETE FROM confirmations WHERE token=? AND intent=?",
                                (_digest(token), _digest([asdict(order), account])))
            if used.rowcount != 1:
                raise OrderConflict("确认已失效、已使用或订单信息发生变化，请重新模拟")
            keys = _recipients(order, account, order.purchaser_ids)
            placeholders = ",".join("?" for _ in keys)
            duplicate = conn.execute(
                f"SELECT 1 FROM submissions WHERE recipient IN ({placeholders}) LIMIT 1", tuple(keys)
            ).fetchone()
        # Even a rejected duplicate consumes its one-time confirmation.
        if duplicate:
            raise OrderConflict(_CONFLICT)

    def claim(self, order, account, buyers):
        # Protect the recipient even if a second request reorders or regroups the same buyers.
        owner = secrets.token_hex(16)
        keys = _recipients(order, account, buyers)
        try:
            with self._transaction() as conn:
                conn.executemany("INSERT INTO submissions VALUES (?, ?, ?)",
                                 ((k, owner, self.clock() + DUPLICATE_TTL) for k in keys))
        except sqlite3.IntegrityError as exc:
            raise OrderConflict(_CONFLICT) from exc
        return owner

    def renew(self, owner, wait):
        """Cover long configured backoffs, and stop if a lease has already expired."""
        with self._transaction() as conn:
            deadline = self.clock() + max(DUPLICATE_TTL, wait + 30)
            return bool(conn.execute("UPDATE submissions SET expires=? WHERE owner=?",
                                     (deadline, owner)).rowcount)

    def finish(self, owner, outcome):
        # A crash after claim also leaves a protective hold.
        with self._transaction() as conn:
            if outcome in ("unknown", "success"):
                conn.execute("UPDATE submissions SET expires=? WHERE owner=?",
                             (self.clock() + DUPLICATE_TTL, owner))
            else:
                conn.execute("DELETE FROM submissions WHERE owner=?", (owner,))
