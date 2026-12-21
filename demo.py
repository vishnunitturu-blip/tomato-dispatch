"""End-to-end smoke test for a running server. No token or secret output."""
import os
import time
import uuid
import json
import httpx
from simulate import BASE, CENTER, headers, signed


def smoke():
    with httpx.Client(base_url=BASE.rstrip("/")+"/api/",trust_env=False,timeout=15) as client:
        def post(path, body, actor=None, **extra):
            h = headers(actor) if actor else {}
            return client.post(path, json=body, headers={**h,**extra}).raise_for_status().json()

        group = post("eval/actors",dict(riders=1,restaurants=1,customers=1,near=CENTER,rider_capacity=2))
        customer,shop,rider = [group[k][0] for k in ("customers","restaurants","riders")]
        courier = "riders/"+rider["id"]
        post(courier+"/location",CENTER,rider)
        o = post("orders",dict(restaurant_id=shop["id"],items=[dict(price=50,quantity=2)],
                               delivery_location=dict(lat=13.06,lng=80.24)),customer,
                 **{"Idempotency-Key":uuid.uuid4().hex})
        path = "orders/"+o["id"]
        print(o["id"],o["status"])
        client.post("payments/webhook",**signed(o["id"],o["total"])).raise_for_status()
        for status in ("ACCEPTED","READY"):
            print(post(path+"/status",dict(status=status),shop)["status"])
        deadline = time.monotonic()+8
        while time.monotonic()<deadline:
            offers = client.get(courier+"/offers",headers=headers(rider)).raise_for_status().json()["offers"]
            if any(x["order_id"] == o["id"] for x in offers):
                break
            time.sleep(.2)
        else:
            raise RuntimeError("No matching offer. Use an isolated server without competing riders.")
        offer = next(x for x in offers if x["order_id"] == o["id"])
        post(courier+"/offers/"+offer["offer_id"]+"/accept",{},rider)
        with client.stream("GET",path+"/track",headers=headers(customer)) as stream:
            stream.raise_for_status()
            updates = (json.loads(l[6:]) for l in stream.iter_lines() if l.startswith("data: "))
            print("Initial ETA",next(updates)["eta_seconds"])
            post(path+"/status",dict(status="PICKED_UP"),rider)
            assert next(updates)["status"] == "PICKED_UP"
            post(courier+"/location",dict(lat=13.055,lng=80.24),rider)
            print("Updated ETA",next(updates)["eta_seconds"])
            print(post("support/ask",dict(order_id=o["id"],question="Where is my order?"),customer)["answer"])
            post(path+"/status",dict(status="DELIVERED"),rider)
            assert next(updates)["status"] == "DELIVERED"
            print("DELIVERED")


if __name__ == "__main__":
    smoke()
