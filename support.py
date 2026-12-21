"""Small local multinomial Naive Bayes intent model with read-only tools."""
from collections import Counter
from math import log
import re
import time
from tracking import authorized, snapshot

TRAIN = {
    "delay": "late late why why delay delayed slow taking long stuck overdue hasn't arrived yet waiting",
    "track": "where where location my order status track rider driver eta arrive when delivery update food",
}
COUNTS = {label: Counter(words.split()) for label, words in TRAIN.items()}
VOCAB = set().union(*COUNTS.values())


def intent(question):
    words = [w for w in re.findall("[a-z']+", question.lower()) if w in VOCAB]
    if not words:
        return "unknown"
    def score(label):
        counts = COUNTS[label]
        return sum(log((counts[w]+1)/(counts.total()+len(VOCAB))) for w in words)
    return max(COUNTS, key=score)


def get_order_status(order_id, user):
    return snapshot(authorized(order_id, user))


def classify_delay(o):
    if o["status"] in ("DELIVERED", "CANCELLED"):
        return "CLOSED", "The order is closed."
    if not o["paid"]:
        return "PAYMENT_PENDING", "Payment has not been confirmed."
    if o["status"] == "PLACED":
        return "RESTAURANT_PENDING", "The restaurant has not accepted yet."
    if o["status"] == "ACCEPTED":
        return "PREPARATION", "The restaurant has not marked the food ready."
    if not o["rider_id"]:
        return "DISPATCH_PENDING", "No rider has accepted yet."
    if not o["rider_location"]:
        return "STALE_LOCATION", "No fresh rider location is available."
    if o["status"] == "READY":
        return "PICKUP_PENDING", "A rider is assigned. Pickup is pending."
    return "IN_TRANSIT", "Delivery is underway."


def ask(oid, question, user):
    label = intent(question)
    o = get_order_status(oid, user)
    code, note = classify_delay(o)
    answer = f"Order {oid} is {o['status']}. {note}"
    if label == "delay":
        answer += " No promised delivery time is recorded, so lateness is unconfirmed."
    if o["rider_location"]:
        p = o["rider_location"]
        answer += f" Rider near {p['lat']:.5f}, {p['lng']:.5f}. Estimated {o['eta_seconds']} seconds remaining."
    return dict(answer=answer, intent=label, order=o, delay_reason=code,
                seconds_in_stage=int(time.time()-o["changed"]),
                tool_calls=["get_order_status", "classify_delay"])
