import logging
import math
import time

from store import db, distance, order, require, uid, write

RADIUS = 5
ACTIVE = "SELECT count(*) FROM orders WHERE rider_id=a.id AND status IN ('READY','PICKED_UP')"


def nearest(q, oid, now):
    pickup = q("""SELECT a.* FROM actors a JOIN orders o ON o.restaurant_id=a.id
                  WHERE o.id=?""", (oid,)).fetchone()
    x, y = pickup["lat"], pickup["lng"]
    dx = RADIUS / 110
    dy = dx / max(.0001, math.cos(math.radians(min(90, abs(x)+dx))))
    if abs(y)+dy >= 180:
        dy = 360
    rows = q(f"""SELECT a.*, (SELECT max(expires) FROM offers
                 WHERE order_id=? AND rider_id=a.id) last_try
        FROM geo g CROSS JOIN actors a ON a.rowid=g.key
        WHERE g.minlat<=? AND g.maxlat>=? AND g.minlng<=? AND g.maxlng>=?
        AND a.seen>? AND ({ACTIVE}) + (SELECT count(*) FROM offers
          WHERE rider_id=a.id AND state='open' AND expires>?) < a.capacity""",
        (oid, x+dx, x-dx, y+dy, y-dy, now-60, now))
    # Try every fresh candidate before recycling expired attempts.
    candidates = ((r["last_try"] or 0, distance(pickup, r), r["id"]) for r in rows)
    return min((c for c in candidates if c[1] <= RADIUS), default=None)


def tick():
    if not db().execute("SELECT 1 FROM jobs WHERE due<=? LIMIT 1", (time.time(),)).fetchone():
        return False
    with write() as q:
        jobs = q("SELECT order_id FROM jobs WHERE due<=? ORDER BY due LIMIT 12",
                 (time.time(),)).fetchall()
        for (oid,) in jobs:
            now = time.time()
            q("UPDATE offers SET state='expired' WHERE order_id=? AND state='open' AND expires<=?",
              (oid, now))
            best = nearest(q, oid, now)
            due = now + (30 if best else 1)
            if best:
                q("INSERT INTO offers VALUES(?,?,?,?,'open')", (uid(), oid, best[2], due))
            q("UPDATE jobs SET due=? WHERE order_id=?", (due, oid))
    return True


def worker(stop):
    while not stop.is_set():
        try:
            stop.wait(.005 if tick() else .1)
        except Exception:
            logging.exception("Dispatch transaction rolled back")
            stop.wait(1)


def accept(rid, offer_id):
    with write() as q:
        now = time.time()
        offer = q("SELECT * FROM offers WHERE id=? AND rider_id=?", (offer_id, rid)).fetchone()
        require(offer, 404, "offer_not_found")
        require(offer["state"] == "open" and now < offer["expires"], 409, "offer_closed")
        free = q(f"SELECT 1 FROM actors a WHERE id=? AND seen>? AND ({ACTIVE}) < capacity",
                 (rid, now-60)).fetchone()
        require(free, 409, "offline_or_full")
        oid = offer["order_id"]
        changed = q("""UPDATE orders SET rider_id=?,changed=? WHERE id=?
                     AND status='READY' AND rider_id IS NULL""", (rid, now, oid))
        require(changed.rowcount == 1, 409, "order_unavailable")
        q("UPDATE offers SET state='won' WHERE id=?", (offer_id,))
        q("DELETE FROM jobs WHERE order_id=?", (oid,))
        return order(oid)
