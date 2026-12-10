import json, urllib.request, urllib.error


def post(base, ev):
    data = ev if isinstance(ev, bytes) else json.dumps(ev).encode()
    req = urllib.request.Request(base + "/decide", data=data, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())
