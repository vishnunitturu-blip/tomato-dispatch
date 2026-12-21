"""Run against an isolated evaluation instance with WEBHOOK_SECRET set."""
import asyncio
import hmac
import json
import math
import os
import sys
import time
import uuid
from collections import Counter

import httpx

BASE = os.getenv("BASE_URL","http://127.0.0.1:8000")
CENTER = dict(lat=13.05,lng=80.24)


def headers(actor):
    return {"Authorization":"Bearer "+actor["token"]}


def signed(oid, amount=100, stamp=None):
    raw = json.dumps(dict(id=uuid.uuid4().hex,type="payment.succeeded",
                          data=dict(order_id=oid,amount=amount))).encode()
    t = str(stamp or int(time.time()))
    sig = hmac.digest(os.environ["WEBHOOK_SECRET"].encode(),t.encode()+b"."+raw,"sha256").hex()
    return dict(content=raw,headers={"Content-Type":"application/json","X-Signature":f"t={t},v1={sig}"})


async def run(count):
    start = time.monotonic()
    async with httpx.AsyncClient(base_url=BASE,trust_env=False,timeout=20,limits=httpx.Limits(max_connections=40)) as c:
        async def call(path, actor=None, data=None, **kw):
            if actor:
                kw.setdefault("headers",{}).update(headers(actor))
            method = "GET" if data is None and "content" not in kw else "POST"
            r = await c.request(method,"/api/"+path,json=data,**kw)
            r.raise_for_status()
            return r.json()

        actors = await call("eval/actors",data=dict(riders=100,customers=count,restaurants=5,
                                                   near=CENTER,rider_capacity=2))
        riders = actors["riders"]
        winners, delivered, peaks, created = {}, set(), Counter(), set()
        slots = asyncio.Semaphore(12)

        async def place(i):
            async with slots:
                shop = actors["restaurants"][i%5]
                o = await call("orders",actors["customers"][i],
                               dict(restaurant_id=shop["id"],total=100,
                                    delivery_location=dict(lat=13.06,lng=80.25)),
                               headers={"Idempotency-Key":str(i)})
                oid = o["id"]
                created.add(oid)
                await call("payments/webhook",**signed(oid))
                for state in ("ACCEPTED","READY"):
                    await call(f"orders/{oid}/status",shop,dict(status=state))

        async def move(i, rider):
            rid = rider["id"]
            path = "riders/"+rid
            next_ping = 0
            active = {}
            while len(delivered)<count:
                now = time.monotonic()
                if now >= next_ping:
                    phase = i + (now-start)/30
                    await call(path+"/location",rider,dict(lat=13.05+.005*math.sin(phase),
                                                          lng=80.24+.005*math.cos(phase)))
                    next_ping = now+5
                for offer in (await call(path+"/offers",rider))["offers"]:
                    oid = offer["order_id"]
                    result = await call(path+"/offers/"+offer["offer_id"]+"/accept",rider,{})
                    assert result["rider_id"] == rid and result["id"] == oid and oid not in winners
                    winners[oid] = rid
                    active[oid] = time.monotonic()
                    peaks[rid] = max(peaks[rid],len(active))
                    assert peaks[rid] <= rider["capacity"]
                    await call(f"orders/{oid}/status",rider,dict(status="PICKED_UP"))
                for oid, when in list(active.items()):
                    if time.monotonic()-when >= 6:
                        await call(f"orders/{oid}/status",rider,dict(status="DELIVERED"))
                        delivered.add(oid)
                        del active[oid]
                await asyncio.sleep(1)

        async with asyncio.timeout(120):
            await asyncio.gather(*(move(i,r) for i,r in enumerate(riders)),
                                 *(place(i) for i in range(count)))
        assert created == set(winners) == delivered and len(created) == count
        print(f"{count} delivered | 100 riders | peak load {max(peaks.values())} | "
              f"0 duplicate winners | {time.monotonic()-start:.2f}s")


if __name__ == "__main__":
    asyncio.run(run(int(sys.argv[1]) if len(sys.argv)>1 else 200))
