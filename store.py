import math
import os
import sqlite3
import threading
from contextlib import contextmanager
from uuid import uuid4

from fastapi import HTTPException

local = threading.local()


def uid():
    return uuid4().hex


def require(condition, code, reason):
    if not condition:
        raise HTTPException(code, reason)


def db():
    if not hasattr(local, "conn"):
        conn = sqlite3.connect(os.getenv("DB_PATH", "tomato.db"), timeout=8, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=NORMAL")
        local.conn = conn
    return local.conn


@contextmanager
def write():
    conn = db()
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn.execute


def init():
    db().executescript("""
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS actors(
      key INTEGER PRIMARY KEY, id TEXT UNIQUE, role TEXT, capacity INTEGER, lat REAL, lng REAL, seen REAL);
    CREATE VIRTUAL TABLE IF NOT EXISTS geo USING rtree(key,minlat,maxlat,minlng,maxlng);
    CREATE TABLE IF NOT EXISTS orders(
      id TEXT PRIMARY KEY, customer_id TEXT REFERENCES actors(id), restaurant_id TEXT REFERENCES actors(id),
      rider_id TEXT REFERENCES actors(id), status TEXT, total INTEGER, paid INTEGER DEFAULT 0,
      lat REAL, lng REAL, created REAL, changed REAL, idem TEXT, payload TEXT,
      UNIQUE(customer_id,idem));
    CREATE INDEX IF NOT EXISTS ready_riders ON orders(rider_id) WHERE status='READY';
    CREATE INDEX IF NOT EXISTS active ON orders(rider_id,status);
    CREATE TABLE IF NOT EXISTS payments(id TEXT PRIMARY KEY, order_id TEXT UNIQUE REFERENCES orders);
    CREATE TABLE IF NOT EXISTS jobs(order_id TEXT PRIMARY KEY REFERENCES orders, due REAL);
    CREATE INDEX IF NOT EXISTS due ON jobs(due);
    CREATE TABLE IF NOT EXISTS offers(
      id TEXT PRIMARY KEY, order_id TEXT REFERENCES orders, rider_id TEXT REFERENCES actors(id),
      expires REAL, state TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS exclusive_offer ON offers(order_id)
      WHERE state IN ('open','won');
    CREATE INDEX IF NOT EXISTS reservations ON offers(rider_id,state,expires);
    CREATE INDEX IF NOT EXISTS attempts ON offers(order_id,rider_id,expires);
    """)


def order(oid):
    row = db().execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    require(row, 404, "order_not_found")
    return dict(row)


def distance(a, b):
    x, y = math.radians(a["lat"]), math.radians(b["lat"])
    delta = math.radians(a["lng"] - b["lng"])
    h = math.sin((x-y)/2)**2 + math.cos(x)*math.cos(y)*math.sin(delta/2)**2
    return 12742 * math.asin(math.sqrt(min(1, h)))
