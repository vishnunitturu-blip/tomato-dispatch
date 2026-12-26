"""Black-box HTTP checks. Each run launches an isolated server and temporary DB."""
import concurrent.futures
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import unittest

import httpx
from simulate import headers, signed


class API(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port = str(sock.getsockname()[1])
        os.environ.update(ENABLE_EVAL="1", JWT_SECRET=secrets.token_hex(32),
                          WEBHOOK_SECRET=secrets.token_hex(24), DB_PATH=tmp.name+"/test.db")
        proc = subprocess.Popen([sys.executable,"-m","uvicorn","main:app","--port",port,
                                 "--log-level","warning"])
        cls.addClassCleanup(proc.wait,10)
        cls.addClassCleanup(proc.terminate)
        cls.c = httpx.Client(base_url=f"http://127.0.0.1:{port}/api/",trust_env=False,timeout=8)
        cls.addClassCleanup(cls.c.close)
        for _ in range(100):
            try:
                if cls.c.get("/../health").is_success:
                    return
            except httpx.ConnectError:
                pass
            time.sleep(.1)
        raise RuntimeError("Server failed to start")

    def seed(self, lat, cap=1):
        self.lat = lat
        group = self.c.post("eval/actors",json=dict(riders=2,restaurants=1,customers=2,
                           rider_capacity=cap,near=dict(lat=lat,lng=80))).raise_for_status().json()
        self.shop = group["restaurants"][0]
        self.me,self.other = group["customers"]
        self.a,self.b = group["riders"]

    def place(self, key="x", amount=100):
        return self.c.post("orders",headers={**headers(self.me),"Idempotency-Key":key},
                           json=dict(restaurant_id=self.shop["id"],total=amount,
                                     delivery_location=dict(lat=self.lat+.02,lng=80)))

    def change(self, oid, state, actor=None):
        return self.c.post(f"orders/{oid}/status",headers=headers(actor or self.shop),json=dict(status=state))

    def ready(self,key="x"):
        oid = self.place(key).raise_for_status().json()["id"]
        self.c.post("payments/webhook",**signed(oid)).raise_for_status()
        for state in ("ACCEPTED","READY"):
            self.change(oid,state).raise_for_status()
        return oid

    def ping(self,rider,offset):
        return self.c.post("riders/"+rider["id"]+"/location",headers=headers(rider),
                           json=dict(lat=self.lat+offset,lng=80))

    def offers(self,rider):
        return self.c.get("riders/"+rider["id"]+"/offers",headers=headers(rider)).json()["offers"]

    def wait(self,rider,seconds=5):
        end = time.monotonic()+seconds
        while time.monotonic()<end:
            offers = self.offers(rider)
            if offers:
                return offers[0]
            time.sleep(.1)
        self.fail("No offer")

    def accept(self,rider,offer):
        return self.c.post("riders/"+rider["id"]+"/offers/"+offer["offer_id"]+"/accept",
                           headers=headers(rider))

    def test_payment_auth_and_retries(self):
        self.seed(11)
        with concurrent.futures.ThreadPoolExecutor(12) as pool:
            ids = {r.json()["id"] for r in pool.map(lambda _: self.place(),range(12))}
        self.assertEqual(len(ids),1)
        oid = ids.pop()
        self.assertEqual(self.place(amount=101).status_code,409)
        self.assertEqual(self.change(oid,"ACCEPTED").status_code,409)
        self.assertEqual(self.change(oid,"READY").status_code,409)
        self.assertEqual(self.c.get("orders/"+oid).status_code,401)
        self.assertEqual(self.c.get("orders/"+oid+"/track",headers=headers(self.other)).status_code,403)
        self.assertEqual(self.ping(self.a,100).status_code,422)
        event = signed(oid)
        post = lambda data: self.c.post("payments/webhook",**data).status_code
        self.assertEqual(post({**event,"content":event["content"]+b" "}),401)
        self.assertEqual(post(signed(oid,stamp=int(time.time())-400)),401)
        self.assertEqual(post(signed(oid,101)),409)
        self.assertEqual(post(event),200)
        self.assertEqual(post(event),409)
        self.assertEqual(self.change(oid,"ACCEPTED",self.me).status_code,403)
        self.change(oid,"CANCELLED",self.me).raise_for_status()
        self.assertEqual(self.change(oid,"ACCEPTED").status_code,409)

    def test_capacity_and_race(self):
        self.seed(12)
        self.ping(self.a,0).raise_for_status()
        self.ping(self.b,.1).raise_for_status()
        first = self.ready()
        offer = self.wait(self.a)
        second = self.ready("next")
        with concurrent.futures.ThreadPoolExecutor(20) as pool:
            results = list(pool.map(lambda _: self.accept(self.a,offer).status_code, range(20)))
        self.assertEqual(results.count(200),1)
        self.assertEqual(results.count(409),19)
        time.sleep(1.2)
        self.assertFalse(self.offers(self.a) or self.offers(self.b))
        self.change(first,"PICKED_UP",self.a).raise_for_status()
        self.assertEqual(self.change(first,"CANCELLED").status_code,409)
        self.change(first,"DELIVERED",self.a).raise_for_status()
        self.assertEqual(self.wait(self.a)["order_id"],second)
        self.change(second,"CANCELLED").raise_for_status()
        self.assertFalse(self.offers(self.a))

    def test_timeout_and_offline(self):
        self.seed(13)
        self.ping(self.a,0)
        self.ping(self.b,.01)
        oid = self.ready()
        old = self.wait(self.a)
        new = self.wait(self.b,33)
        self.assertEqual(new["order_id"],oid)
        self.assertEqual(self.accept(self.a,old).status_code,409)
        self.accept(self.b,new).raise_for_status()
        time.sleep(31.5)
        reply = self.c.post("support/ask",headers=headers(self.me),
                            json=dict(order_id=oid,question="why is it late?")).json()
        self.assertEqual(reply["delay_reason"],"DISPATCH_PENDING")
        self.assertEqual(reply["intent"],"delay")
        # Both riders have stopped pinging.
        time.sleep(1.2)
        self.assertFalse(self.offers(self.a) or self.offers(self.b))

        self.ping(self.a,0)
        replacement = self.wait(self.a)
        self.assertEqual(replacement["order_id"],oid)
        self.assertEqual(self.change(oid,"PICKED_UP",self.b).status_code,403)
        self.accept(self.a,replacement).raise_for_status()

    def test_tracking(self):
        self.seed(14)
        self.ping(self.a,.01)
        oid = self.ready()
        self.accept(self.a,self.wait(self.a)).raise_for_status()
        with self.c.stream("GET",f"orders/{oid}/track",headers=headers(self.me)) as stream:
            data = (json.loads(line[6:]) for line in stream.iter_lines() if line.startswith("data: "))
            first = next(data)
            self.ping(self.a,0)
            self.assertLess(next(data)["eta_seconds"],first["eta_seconds"])
            self.change(oid,"PICKED_UP",self.a).raise_for_status()
            self.assertEqual(next(data)["status"],"PICKED_UP")
            self.change(oid,"DELIVERED",self.a).raise_for_status()
            self.assertEqual(next(data)["eta_seconds"],0)
        reply = self.c.post("support/ask",headers=headers(self.me),
                            json=dict(order_id=oid,question="where is my order?")).json()
        self.assertIn("DELIVERED",reply["answer"])
        self.assertEqual(reply["intent"],"track")

    def test_parallel_workers(self):
        # Use two independent SQLite connections to race workers on the same queue.
        import dispatch
        from store import db
        self.seed(15,2)
        ids = {self.ready(str(i)) for i in range(4)}
        self.ping(self.a,0).raise_for_status()
        self.ping(self.b,.01).raise_for_status()
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            for _ in range(15):
                list(pool.map(lambda _: dispatch.tick(), range(4)))
                pending = [(r,x) for r in (self.a,self.b) for x in self.offers(r)]
                if len(pending) == 4:
                    break
                time.sleep(.1)
            self.assertEqual({o["order_id"] for _,o in pending},ids)
            self.assertEqual(len(pending),4)
            results = list(pool.map(lambda pair: self.accept(*pair).status_code,pending*2))
        self.assertEqual(sorted(results),[200]*4+[409]*4)
        counts = db().execute("""SELECT rider_id,count(*) FROM orders WHERE restaurant_id=?
                                GROUP BY rider_id""",(self.shop["id"],)).fetchall()
        self.assertEqual(sorted(n for _,n in counts),[2,2])

    def test_route_batching(self):
        self.seed(16,2)
        self.ping(self.a,0).raise_for_status()
        ids = {self.ready("near"),self.ready("same")}
        for _ in range(2):
            self.accept(self.a,self.wait(self.a)).raise_for_status()
        path = "riders/"+self.a["id"]+"/route"
        self.assertEqual(self.c.get(path,headers=headers(self.b)).status_code,403)
        trips = self.c.get(path,headers=headers(self.a)).json()["trips"]
        self.assertEqual(len(trips),1)
        self.assertTrue(trips[0]["batched"])
        self.assertEqual({x["order_id"] for x in trips[0]["dropoffs"]},ids)
        self.change(next(iter(ids)),"CANCELLED").raise_for_status()
        self.assertFalse(self.c.get(path,headers=headers(self.a)).json()["trips"][0]["batched"])

    def test_surge_radius(self):
        self.seed(17)
        self.ping(self.a,.06).raise_for_status()
        self.ping(self.b,.09).raise_for_status()
        ids = [self.ready(str(i)) for i in range(10)]
        self.assertFalse(self.offers(self.a))
        self.assertIn(self.wait(self.a,7)["order_id"],ids)
        self.assertFalse(self.offers(self.b))
        for oid in ids:
            self.change(oid,"CANCELLED").raise_for_status()

    def test_support_and_admin(self):
        from security import token
        self.seed(18)
        oid = self.place().raise_for_status().json()["id"]
        query = {"order_id":oid,"question":"Why is it late?"}
        other = self.c.post("support/ask",headers=headers(self.other),json=query)
        self.assertEqual(other.status_code,403)
        admin = {"token":token("operator","admin")}
        reply = self.c.post("support/ask",headers=headers(admin),json=query).raise_for_status().json()
        self.assertEqual(reply["delay_reason"],"PAYMENT_PENDING")
        self.assertEqual(reply["order"]["status"],"PLACED")
        self.assertEqual(self.change(oid,"ACCEPTED",admin).status_code,409)
        self.change(oid,"CANCELLED",admin).raise_for_status()

    def test_support_scope(self):
        self.seed(20)
        oid = self.place().json()["id"]
        def ask(question):
            return self.c.post("support/ask",headers=headers(self.me),json=dict(question=question))
        reply = ask("Where is my order?").raise_for_status().json()
        self.assertEqual(reply["order"]["id"],oid)
        self.assertEqual(reply["tool_calls"],["find_active_order","get_order_status","classify_delay"])
        for msg in ("Cancel my order","My food is cold"):
            self.assertEqual(ask(msg).json()["intent"],"unknown")
        self.place("two").raise_for_status()
        self.assertEqual(ask("Why is it late?").status_code,422)

    def test_no_reassignment_after_pickup(self):
        from store import write
        import dispatch
        self.seed(21)
        self.ping(self.a,0)
        oid = self.ready()
        self.accept(self.a,self.wait(self.a)).raise_for_status()
        self.change(oid,"PICKED_UP",self.a).raise_for_status()
        with write() as q:
            q("UPDATE actors SET seen=seen-61 WHERE id=?", (self.a["id"],))
        dispatch.recover_silent_riders()
        response = self.c.get("orders/"+oid,headers=headers(self.me)).json()
        self.assertEqual(response["rider_id"],self.a["id"])
        self.change(oid,"DELIVERED",self.a).raise_for_status()

    def test_rate_limit_is_per_actor(self):
        self.seed(19)
        oid = self.place().raise_for_status().json()["id"]
        query = {"order_id":oid,"question":"Where is my order?"}
        for _ in range(60):
            self.c.post("support/ask",headers=headers(self.me),json=query).raise_for_status()
        blocked = self.c.post("support/ask",headers=headers(self.me),json=query)
        self.assertEqual(blocked.status_code,429)
        self.assertEqual(blocked.json()["error"]["message"],"rate_limited")
        self.c.post("support/ask",headers=headers(self.shop),json=query).raise_for_status()
