import asyncio
import json
import math
import time

from store import db, distance, order, require


def authorized(oid, user):
    o = order(oid)
    require(user["role"] == "admin" or o.get(user["role"]+"_id") == user["sub"],
            403, "wrong_owner")
    return o


def snapshot(o):
    result = {k: o[k] for k in ("id", "status", "total", "restaurant_id", "rider_id", "changed")}
    result.update(paid=bool(o["paid"]), rider_location=None, eta_seconds=None)
    if o["status"] == "DELIVERED":
        result["eta_seconds"] = 0
    if o["rider_id"] and o["status"] in ("READY", "PICKED_UP"):
        rider = db().execute("SELECT lat,lng,seen FROM actors WHERE id=?", (o["rider_id"],)).fetchone()
        if rider["seen"] > time.time()-60:
            result["rider_location"] = dict(rider)
            km = distance(rider, o)
            handling = 0
            if o["status"] == "READY":
                shop = db().execute("SELECT * FROM actors WHERE id=?", (o["restaurant_id"],)).fetchone()
                km = distance(rider, shop) + distance(shop, o)
                handling = 90
            result["eta_seconds"] = handling + math.ceil(km * 1.25 * 3600 / 24)
    return result


async def events(oid, exp):
    previous = None
    heartbeat = 0
    while time.time() < exp:
        data = snapshot(order(oid))
        if data != previous:
            yield "data: " + json.dumps(data) + "\n\n"
            previous = data
            heartbeat = time.time()+15
        elif time.time() >= heartbeat:
            yield ": ping\n\n"
            heartbeat = time.time()+15
        if data["status"] in ("DELIVERED", "CANCELLED"):
            break
        await asyncio.sleep(.4)
