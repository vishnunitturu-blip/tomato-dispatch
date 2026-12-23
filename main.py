from contextlib import asynccontextmanager
import json
import os
import sqlite3
import threading
import time

from fastapi import FastAPI, Depends, Header, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from starlette.exceptions import HTTPException

import dispatch
import support
from models import Actors, Change, Create, Event, Point, Question
from security import auth, limit, token, verify
from store import db, order, require, uid, write, init
from tracking import authorized, events, snapshot


@asynccontextmanager
async def lifespan(app):
    init()
    stop = threading.Event()
    thread = threading.Thread(target=dispatch.worker, args=(stop,), daemon=True)
    thread.start()
    app.state.worker = thread
    try:
        yield
    finally:
        stop.set()
        thread.join(10)


app = FastAPI(title="Tomato Dispatch", version="1.0.0", lifespan=lifespan)


def error(status, message):
    return JSONResponse({"error":{"code":status, "message":message}}, status_code=status)


@app.exception_handler(HTTPException)
async def http_error(request, exc):
    return error(exc.status_code, exc.detail)


@app.exception_handler(RequestValidationError)
async def invalid(request, exc):
    return error(422, "Invalid input: " + ", ".join(".".join(map(str,e["loc"])) for e in exc.errors()))


@app.exception_handler(sqlite3.Error)
async def storage_error(request, exc):
    import logging
    logging.exception("Database request failed")
    return error(503, "storage_unavailable")


@app.exception_handler(Exception)
async def internal_error(request, exc):
    return error(500, "internal_error")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/docs")


@app.get("/health")
def health():
    require(app.state.worker.is_alive(), 503, "worker_down")
    db().execute("SELECT 1 FROM jobs LIMIT 1")
    return {"ok":True}


@app.post("/api/eval/actors")
def actors(body: Actors):
    require(os.getenv("ENABLE_EVAL") == "1", 404, "disabled")
    limit("seed", 60)
    result = {}
    with write() as q:
        for role in ("rider","restaurant","customer"):
            group = result[role+"s"] = []
            for _ in range(getattr(body, role+"s")):
                aid = uid()
                entry = dict(id=aid, token=token(aid, role))
                if role == "rider":
                    entry["capacity"] = body.rider_capacity
                q("INSERT INTO actors(id,role,capacity,lat,lng) VALUES(?,?,?,?,?)",
                  (aid, role, entry.get("capacity"), body.near.lat, body.near.lng))
                group.append(entry)
    return result


@app.post("/api/orders", status_code=201)
def place(body: Create, idempotency_key: str = Header(min_length=1, max_length=128), user=Depends(auth)):
    cid = user["sub"]
    require(user["role"] == "customer" and body.customer_id in (None,cid), 403, "customer_required")
    require(idempotency_key.strip(), 422, "empty_key")
    payload = json.dumps(body.model_dump(), sort_keys=True)
    with write() as q:
        old = q("SELECT * FROM orders WHERE customer_id=? AND idem=?", (cid,idempotency_key)).fetchone()
        if old:
            require(old["payload"] == payload, 409, "key_reused")
            return snapshot(old)
        require(q("SELECT 1 FROM actors WHERE id=? AND role='restaurant'",
                  (body.restaurant_id,)).fetchone(), 404, "restaurant_not_found")
        point = body.delivery_location.model_dump() if body.delivery_location else q(
            "SELECT lat,lng FROM actors WHERE id=?", (cid,)).fetchone()
        oid, now = uid(), time.time()
        q("""INSERT INTO orders(id,customer_id,restaurant_id,status,total,lat,lng,created,changed,idem,payload)
             VALUES(?,?,?,'PLACED',?,?,?,?,?,?,?)""",
          (oid,cid,body.restaurant_id,body.total,point["lat"],point["lng"],now,now,idempotency_key,payload))
        return snapshot(order(oid))


@app.post("/api/payments/webhook")
async def payment(request: Request, body: Event, x_signature: str = Header()):
    verify(await request.body(), x_signature)
    from starlette.concurrency import run_in_threadpool
    return await run_in_threadpool(record, body)


def record(body):
    with write() as q:
        o = order(body.data.order_id)
        require(not o["paid"] and not q("SELECT 1 FROM payments WHERE id=?", (body.id,)).fetchone(),
                409, "payment_replayed")
        require(o["status"] == "PLACED" and o["total"] == body.data.amount, 409, "payment_mismatch")
        q("INSERT INTO payments VALUES(?,?)", (body.id,o["id"]))
        q("UPDATE orders SET paid=1 WHERE id=?", (o["id"],))
        return {"received":True}


@app.post("/api/orders/{id}/status")
def transition(id: str, body: Change, user=Depends(auth)):
    with write() as q:
        o = authorized(id,user)
        new = body.status
        role = user["role"]
        if new == "CANCELLED":
            require(role in ("admin","restaurant","customer"),403,"cannot_cancel")
            allowed = ("PLACED",) if role == "customer" else ("PLACED","ACCEPTED","READY")
            require(o["status"] in allowed,409,"cannot_cancel_now")
            q("DELETE FROM jobs WHERE order_id=?", (id,))
            q("UPDATE offers SET state='cancelled' WHERE order_id=? AND state='open'", (id,))
        else:
            owner = "restaurant" if new in ("ACCEPTED","READY") else "rider"
            require(role in ("admin",owner),403,"wrong_role")
            previous = {"ACCEPTED":"PLACED","READY":"ACCEPTED","PICKED_UP":"READY","DELIVERED":"PICKED_UP"}
            require(o["status"] == previous[new],409,"illegal_transition")
            require(o["paid"],409,"payment_required")
            require(owner != "rider" or o["rider_id"],409,"not_assigned")
            if new == "READY":
                q("INSERT INTO jobs VALUES(?,?)", (id,time.time()))
        q("UPDATE orders SET status=?,changed=? WHERE id=?", (new,time.time(),id))
        return snapshot(order(id))


def rider(user, rid):
    require(user["role"] == "rider" and user["sub"] == rid,403,"wrong_rider")


@app.post("/api/riders/{id}/location")
def location(id: str, point: Point, user=Depends(auth)):
    rider(user,id)
    limit(("gps",id),120)
    with write() as q:
        now = time.time()
        key = q("UPDATE actors SET lat=?,lng=?,seen=? WHERE id=? RETURNING key",
                (point.lat,point.lng,now,id)).fetchone()
        require(key,404,"unknown_rider")
        q("INSERT OR REPLACE INTO geo VALUES(?,?,?,?,?)",
          (key[0],point.lat,point.lat,point.lng,point.lng))
    return {"online":True,"seen":now}


@app.get("/api/riders/{id}/route")
def route(id: str, user=Depends(auth)):
    """Return this rider's active trips with compatible two-order batches."""
    rider(user,id)
    return dispatch.route(id)


@app.get("/api/riders/{id}/offers")
def offers(id: str, user=Depends(auth)):
    rider(user,id)
    rows = db().execute("""SELECT id offer_id,order_id FROM offers
                          WHERE rider_id=? AND state='open' AND expires>?""",(id,time.time()))
    return {"offers":[dict(r) for r in rows]}


@app.post("/api/riders/{id}/offers/{offerId}/accept")
def claim(id: str, offerId: str, user=Depends(auth)):
    rider(user,id)
    return snapshot(dispatch.accept(id,offerId))


@app.get("/api/orders/{id}")
def read(id: str, user=Depends(auth)):
    return snapshot(authorized(id,user))


@app.get("/api/orders/{id}/track", response_class=StreamingResponse,
         responses={200:{"content":{"text/event-stream":{}}}})
def track(id: str, user=Depends(auth)):
    authorized(id,user)
    require(user["role"] in ("customer","admin"),403,"customer_required")
    return StreamingResponse(events(id,user["exp"]),media_type="text/event-stream",
                             headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


@app.post("/api/support/ask")
def ask(body: Question, user=Depends(auth)):
    limit(("support",user["sub"]),60)
    return support.ask(body.order_id,body.question,user)
