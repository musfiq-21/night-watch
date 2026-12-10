"""Replay a night file (Night_Watch_Night_0.json format) against a running service and diff the answers.

usage: python3 replay.py [night.json] [base_url]
Each run uses a fresh session_id so you can replay against the same server repeatedly.
Also runs a few extra checks (duplicate, payload mismatch, validation errors) at the end.
"""
import json, sys, time, uuid, threading, urllib.request, urllib.error

night = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "night0.json"))
BASE = (sys.argv[2] if len(sys.argv) > 2 else "http://127.0.0.1:8000").rstrip("/")
SID = f"T-{uuid.uuid4().hex[:8]}"
fails = 0


def post(ev):
    data = ev if isinstance(ev, bytes) else json.dumps(ev).encode()
    req = urllib.request.Request(BASE + "/decide", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def compare(label, got, status, body):
    global fails
    gs, gb = got
    diffs = [] if gs == status else [f"status {gs} != {status}"]
    for k, v in body.items():
        if k == "explanation": continue
        if k == "facts":
            for fk, fv in v.items():
                if (gb.get("facts") or {}).get(fk, "<absent>") != fv:
                    diffs.append(f"facts.{fk}: {(gb.get('facts') or {}).get(fk, '<absent>')!r} != {fv!r}")
        elif gb.get(k) != v:
            diffs.append(f"{k}: {gb.get(k)!r} != {v!r}")
    fails += bool(diffs)
    print(("FAIL " if diffs else "ok   ") + label + ("\n       " + "\n       ".join(diffs) if diffs else ""))


def with_sid(ev):
    return {**ev, "session_id": SID}


deliveries = night["deliveries"]
waves = [w for w in night.get("waves", []) if w["kind"] == "ooo"]
i, wave_no = 0, 0
while i < len(deliveries):
    d = deliveries[i]
    if d["wave"] != "ooo":
        compare(f"seq {d['event']['seq']} {d['event']['type']}", post(with_sid(d["event"])), d["status"], d["body"])
        i += 1
        continue
    group = []
    while i < len(deliveries) and deliveries[i]["wave"] == "ooo" and deliveries[i].get("block") == d.get("block"):
        group.append(deliveries[i]); i += 1
    order = waves[wave_no]["order"] if wave_no < len(waves) else [g["event"]["seq"] for g in group]
    wave_no += 1
    by_seq = {g["event"]["seq"]: g for g in group}
    results = {}
    threads = []
    for seq in order:  # send in the wave's order, ~50 ms apart, all in flight together
        th = threading.Thread(target=lambda s=seq: results.__setitem__(s, post(with_sid(by_seq[s]["event"]))))
        th.start(); threads.append(th); time.sleep(0.05)
    for th in threads: th.join()
    for seq in order:
        g = by_seq[seq]
        compare(f"seq {seq} {g['event']['type']} (ooo)", results[seq], g["status"], g["body"])

# ---- extra checks on the same night
first = with_sid(deliveries[1]["event"])
compare("duplicate seq 2 repeats answer", post(first), deliveries[1]["status"], deliveries[1]["body"])
compare("payload mismatch", post({**first, "geo": "Elsewhere"}), 409, {"error": "PAYLOAD_MISMATCH"})
compare("malformed json", post(b"{nope"), 400, {"error": "MALFORMED_JSON"})
compare("unknown type", post({**first, "seq": 99, "type": "WIRE"}), 400, {"error": "UNKNOWN_TYPE"})
compare("unknown session", post({**first, "session_id": "nope"}), 400, {"error": "UNKNOWN_SESSION"})
compare("missing field", post({k: v for k, v in first.items() if k != "device_id"} | {"seq": 99}), 400,
        {"error": "MISSING_FIELD"})
tr = with_sid(next(d["event"] for d in deliveries if d["event"]["type"] == "TRANSFER"))
compare("non-positive amount", post({**tr, "seq": 99, "amount": 0}), 400, {"error": "INVALID_FIELD"})
compare("unknown account", post({**tr, "seq": 99, "account_id": "A-nope"}), 400, {"error": "UNKNOWN_ACCOUNT"})
print(f"\n{fails} failing check group(s)")
sys.exit(1 if fails else 0)
