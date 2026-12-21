from collections import deque
import hmac
import os
import re
import threading
import time

import jwt
from fastapi import Depends
from fastapi.security import HTTPBearer

from store import require

KEY = os.environ["JWT_SECRET"]
SECRET = os.environ["WEBHOOK_SECRET"].encode()
if len(KEY.encode()) < 32 or not SECRET:
    raise RuntimeError("Set independent JWT_SECRET (32+ bytes) and WEBHOOK_SECRET")

windows = {}
lock = threading.Lock()


def limit(key, maximum):
    now = time.monotonic()
    with lock:
        if len(windows) > 5000:
            for k in list(windows):
                if windows[k][-1] <= now-60:
                    del windows[k]
        hits = windows.setdefault(key, deque())
        while hits and hits[0] <= now-60:
            hits.popleft()
        require(len(hits) < maximum, 429, "rate_limited")
        hits.append(now)


def token(actor, role):
    return jwt.encode(dict(sub=actor, role=role, exp=int(time.time())+86400), KEY, algorithm="HS256")


def auth(creds=Depends(HTTPBearer(auto_error=False))):
    require(creds, 401, "missing_token")
    try:
        return jwt.decode(creds.credentials, KEY, algorithms=["HS256"],
                          options={"require":["exp","role","sub"]})
    except jwt.InvalidTokenError:
        require(False, 401, "invalid_token")


def verify(raw, signature):
    match = re.fullmatch(r"t=([0-9]{1,12}),v1=([0-9a-fA-F]{64})", signature)
    require(match, 401, "bad_signature")
    stamp, supplied = match.groups()
    expected = hmac.digest(SECRET, stamp.encode()+b"."+raw, "sha256").hex()
    require(hmac.compare_digest(expected, supplied.lower()), 401, "bad_signature")
    require(abs(time.time()-int(stamp)) <= 300, 401, "stale_signature")


if __name__ == "__main__":
    print(token("operator", "admin"))
