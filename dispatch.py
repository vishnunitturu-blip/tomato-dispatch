import logging
import math
import time

from store import db, distance, order, require, uid, write

RADIUS = 5
ACTIVE = "SELECT count(*) FROM orders WHERE rider_id=a.id AND status IN ('READY','PICKED_UP')"


def nearest(q, oid, now, radius=RADIUS):
    pickup = q("""SELECT a.* FROM actors a JOIN orders o ON o.restaurant_id=a.id
                  WHERE o.id=?""", (oid,)).fetchone()
    x, y = pickup["lat"], pickup["lng"]
    dx = radius / 110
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
    return min((c for c in candidates if c[1] <= radius), default=None)


STALE = """SELECT o.id FROM orders o JOIN actors a ON a.id=o.rider_id
           WHERE o.status='READY' AND a.seen<=? LIMIT 12"""


def recover_silent_riders():
    cutoff = time.time() - 60
    if not db().execute(STALE, (cutoff,)).fetchone():
        return
    # Recheck under the same writer lock used by pickup, cancellation and GPS.
    with write() as q:
        for (oid,) in q(STALE, (cutoff,)).fetchall():
            q("UPDATE offers SET state='expired' WHERE order_id=? AND state='won'", (oid,))
            q("UPDATE orders SET rider_id=NULL,changed=? WHERE id=?", (time.time(), oid))
            q("INSERT INTO jobs VALUES(?,?)", (oid, time.time()))


def tick():
    if not db().execute("SELECT 1 FROM jobs WHERE due<=? LIMIT 1", (time.time(),)).fetchone():
        return False
    with write() as q:
        jobs = q("SELECT order_id FROM jobs WHERE due<=? ORDER BY due LIMIT 12",
                 (time.time(),)).fetchall()
        # Count only unreserved backlog. Never widen a fresh order's radius.
        surge = q("""SELECT 1 FROM jobs j JOIN orders o ON o.id=j.order_id
                     WHERE o.changed<=? AND NOT EXISTS (
                         SELECT 1 FROM offers f WHERE f.order_id=j.order_id
                         AND f.state='open' AND f.expires>?)
                     LIMIT 1 OFFSET 9""", (time.time()-3, time.time())).fetchone()
        for (oid,) in jobs:
            now = time.time()
            q("UPDATE offers SET state='expired' WHERE order_id=? AND state='open' AND expires<=?",
              (oid, now))
            radius = 8 if surge and now-order(oid)["changed"] >= 3 else RADIUS
            best = nearest(q, oid, now, radius)
            due = now + (30 if best else 1)
            if best:
                q("INSERT INTO offers VALUES(?,?,?,?,'open')", (uid(), oid, best[2], due))
            q("UPDATE jobs SET due=? WHERE order_id=?", (due, oid))
    return True


def worker(stop):
    next_check = 0
    while not stop.is_set():
        try:
            if time.monotonic() >= next_check:
                recover_silent_riders()
                next_check = time.monotonic() + 1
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


def route(rid):
    """Group nearby drops at one pickup and choose the shorter delivery order."""
    rows = db().execute("""SELECT o.id,o.status,o.restaurant_id,o.lat,o.lng,
                          a.lat AS shop_lat,a.lng AS shop_lng
                          FROM orders o JOIN actors a ON a.id=o.restaurant_id
                          WHERE o.rider_id=? AND o.status IN ('READY','PICKED_UP')
                          ORDER BY o.created,o.id""", (rid,)).fetchall()
    remaining = list(rows)
    trips = []
    while remaining:
        first = remaining.pop(0)
        shop = {"lat":first["shop_lat"], "lng":first["shop_lng"]}
        drops = [first]
        choices = [(distance(first,r),i) for i,r in enumerate(remaining)
                   if r["restaurant_id"] == first["restaurant_id"] and
                   r["status"] == first["status"] and distance(first,r) <= 1]
        if choices:
            _, index = min(choices)
            drops.append(remaining.pop(index))
            drops.sort(key=lambda r: distance(shop,r))
        km = distance(shop,drops[0])
        if len(drops) == 2:
            km += distance(*drops)
        trips.append(dict(restaurant_id=first["restaurant_id"], pickup=shop,
                          status=first["status"], batched=len(drops)==2,
                          dropoffs=[dict(order_id=r["id"],lat=r["lat"],lng=r["lng"]) for r in drops],
                          estimated_km_from_pickup=round(km,3)))
    return {"trips":trips}
