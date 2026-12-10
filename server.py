"""Night Watch: GET /health, POST /decide. Standard library only (asyncio HTTP server).

Run with ONE process: all state is in memory.  PORT env var, default 8000.
"""
import asyncio, json, os, re, logging
from datetime import datetime, date

import engine
from engine import OUT, IN, Facts, holds, read_facts, FEATURES, BUILTINS
from compiler import compile_ruleset, debug as compiler_debug

log = logging.getLogger("nightwatch")
ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}

# ---------------------------------------------------------------- validation (Problem Statement §7, §8.4)
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
CUSTOMER = {"id": "str", "segment": ("STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"),
            "age_band": ("18-25", "26-35", "36-45", "46-59", "60+"), "account_age_days": "nat",
            "last_active_days": "nat", "avg_monthly_out": "nat", "home_geo": "str"}
ACCOUNT = {"account_id": "str", "customer_id": "str", "balance": "nat"}
C = {"customer": CUSTOMER}
TYPES = {
    "ANALYST_VERDICT": {"ref_seq": "pos", "verdict": ("FRAUD", "LEGIT")},
    "BENEFICIARY_ADD": {**C, "beneficiary": {"account_id": "str", "bank": "str", "name": "str"}},
    "BILL_PAY": {**C, "account_id": "str", "amount": "pos", "biller_category": "str"},
    "CARD_TXN": {**C, "account_id": "str", "amount": "pos", "card_id": "str",
                 "merchant": {"id": "str", "category": "str", "country": "str"}, "entry_mode": ("ONLINE", "POS")},
    "DEVICE_CHANGE": {**C, "old_device_id": "str", "new_device_id": "str"},
    "LOGIN": {**C, "device_id": "str", "geo": "str", "success": "bool"},
    "MFS_CASHOUT": {**C, "account_id": "str", "amount": "pos", "agent_id": "str", "geo": "str", "memo": "str?"},
    "PASSWORD_RESET": {**C, "device_id": "str", "method": "str"},
    "REMITTANCE_IN": {**C, "account_id": "str", "amount": "pos", "source_country": "str"},
    "RULES_UPDATE": {"rules": "obj"},
    "SALARY_CREDIT": {**C, "account_id": "str", "amount": "pos", "source": "str"},
    "SESSION_END": {},
    "SESSION_START": {"config": {"night_start": "ts", "night_end": "ts", "hold_capacity_per_hour": "nat",
                                 "gap_timeout_ms": "nat", "accounts": [ACCOUNT], "rules": "obj"}},
    "SIM_SWAP": {**C},
    "TRANSFER": {**C, "account_id": "str", "amount": "pos", "rail": ("NPSB", "BEFTN", "RTGS", "INTERNAL"),
                 "device_id": "str", "geo": "str", "memo": "str?",
                 "counterparty": {"account_id": "str", "bank": "str", "name": "str", "first_seen": "date?"}},
}


class Bad(Exception):
    def __init__(self, code, status=400):
        self.code, self.status = code, status


def ts_ok(v):
    if not isinstance(v, str) or not TS_RE.match(v): return False
    try: datetime.fromisoformat(v); return True
    except ValueError: return False


def check(obj, spec):
    for k, kind in spec.items():
        optional = isinstance(kind, str) and kind.endswith("?")
        if k not in obj:
            if optional and kind != "date?": continue  # first_seen: key required, null allowed
            raise Bad("MISSING_FIELD")
        v = obj[k]
        if v is None:
            if optional: continue
            raise Bad("MISSING_FIELD")
        kind = kind.rstrip("?") if isinstance(kind, str) else kind
        if isinstance(kind, dict):
            if not isinstance(v, dict): raise Bad("INVALID_FIELD")
            check(v, kind)
        elif isinstance(kind, list):
            if not isinstance(v, list): raise Bad("INVALID_FIELD")
            for x in v:
                if not isinstance(x, dict): raise Bad("INVALID_FIELD")
                check(x, kind[0])
        elif isinstance(kind, tuple):
            if v not in kind or not isinstance(v, str): raise Bad("INVALID_FIELD")
        elif kind == "str":
            if not isinstance(v, str): raise Bad("INVALID_FIELD")
        elif kind in ("pos", "nat"):
            if not engine.is_int(v) or v < (1 if kind == "pos" else 0): raise Bad("INVALID_FIELD")
        elif kind == "bool":
            if not isinstance(v, bool): raise Bad("INVALID_FIELD")
        elif kind == "ts":
            if not ts_ok(v): raise Bad("INVALID_FIELD")
        elif kind == "date":
            try:
                if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v): raise ValueError
                date.fromisoformat(v)
            except ValueError: raise Bad("INVALID_FIELD")
        elif kind == "obj":
            if not isinstance(v, dict): raise Bad("INVALID_FIELD")


def validate(raw):
    try:
        ev = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Bad("MALFORMED_JSON")
    if not isinstance(ev, dict): raise Bad("MALFORMED_JSON")
    for k in ("session_id", "seq", "type", "ts", "received_at"):
        if ev.get(k) is None: raise Bad("MISSING_FIELD")
    if ev["type"] not in TYPES: raise Bad("UNKNOWN_TYPE")
    check(ev, {"session_id": "str", "seq": "pos", "ts": "ts", "received_at": "ts"})
    check(ev, TYPES[ev["type"]])
    return ev


def payload_key(ev):
    # A duplicate is "same seq, same payload"; received_at may differ between deliveries.
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True)


def epoch(ts):
    return int(datetime.fromisoformat(ts).timestamp())


# ---------------------------------------------------------------- one night
class Session:
    def __init__(self, ev):
        cfg = ev["config"]
        self.cap = cfg["hold_capacity_per_hour"]
        self.gap = cfg["gap_timeout_ms"] / 1000
        self.avail = {a["account_id"]: a["balance"] for a in cfg["accounts"]}
        self.frozen, self.fraud_payees = set(), set()
        self.open_holds = {}         # seq -> (account, amount, internal receiver or None)
        self.holds_used = {}         # "YYYY-MM-DDTHH" -> count
        self.history = []            # (event, ts seconds), seq order
        self.events = {}             # seq -> processed event
        self.responses = {1: (200, ACK, payload_key(ev))}
        self.pending = {}            # seq -> (event, key, future)
        self.next = 2
        self.default = cfg["rules"].get("default") or {"decision": "APPROVE", "reason": "NONE"}
        self.rules, self.rules_ready, self.gen, self.ended = [], False, 0, False
        self.rules_task = asyncio.ensure_future(compile_ruleset(cfg["rules"], self.updater(0)))
        self.wake = asyncio.Event()
        self.task = asyncio.ensure_future(self.pump())

    async def submit(self, seq, ev, key):
        if seq in self.responses:
            st, body, k = self.responses[seq]
            if k != key: raise Bad("PAYLOAD_MISMATCH", 409)
            return st, body
        if seq < self.next or self.ended: raise Bad("STALE_SEQ", 409)  # slot given up, or the night is over
        if seq in self.pending:
            _, k, fut = self.pending[seq]
            if k != key: raise Bad("PAYLOAD_MISMATCH", 409)
            return await asyncio.shield(fut)
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = (ev, key, fut)
        self.wake.set()
        return await asyncio.shield(fut)

    async def pump(self):
        """Process events strictly in seq order; give up on a missing seq after gap_timeout_ms."""
        loop, deadline = asyncio.get_running_loop(), None
        while True:
            if self.next in self.pending:
                ev, key, fut = self.pending.pop(self.next)
                try:
                    body = await self.process(ev)
                except Exception:
                    log.exception("process failed seq=%s", self.next)
                    body = dict(ACK)
                self.responses[self.next] = (200, body, key)
                fut.set_result((200, body))
                self.next += 1
                deadline = None
                if ev["type"] == "SESSION_END":
                    self.ended = True
                    return
                continue
            self.wake.clear()
            if not self.pending:
                await self.wake.wait()
                continue
            if deadline is None:
                deadline = loop.time() + self.gap
            rem = deadline - loop.time()
            if rem <= 0:
                log.info("gave up seq=%s", self.next)
                self.next += 1
                deadline = None
                continue
            try:
                await asyncio.wait_for(self.wake.wait(), rem)
            except asyncio.TimeoutError:
                pass

    async def process(self, ev):
        t = epoch(ev["ts"])
        typ = ev["type"]
        if typ == "RULES_UPDATE":
            # ACK at once; the next event that needs rules waits for the compile.
            self.gen += 1
            self.rules_ready = False
            self.rules_task = asyncio.ensure_future(compile_ruleset(ev["rules"], self.updater(self.gen)))
            self.default = ev["rules"].get("default") or self.default
            body = dict(ACK)
        elif typ in OUT or typ in IN:
            body = await self.money(ev, t)
        else:
            if typ == "ANALYST_VERDICT":
                self.verdict(ev)
            body = dict(ACK)
        self.history.append((ev, t))
        self.events[ev["seq"]] = ev
        return body

    def verdict(self, ev):
        ref, fraud = ev["ref_seq"], ev["verdict"] == "FRAUD"
        h = self.open_holds.pop(ref, None)
        if h:
            acct, amt, to = h
            if fraud: self.avail[acct] += amt
            elif to: self.avail[to] += amt
        orig = self.events.get(ref)
        if fraud and orig and orig["type"] == "TRANSFER":
            self.fraud_payees.add(orig["counterparty"]["account_id"])

    async def money(self, ev, t):
        acct, amt, typ = ev["account_id"], ev["amount"], ev["type"]

        def resp(decision, reasons, matched=(), actions=(), facts=None, why=""):
            b = {"decision": decision, "reason_codes": list(reasons), "matched_rules": list(matched),
                 "actions": list(actions), "balance_after": self.avail[acct], "explanation": why}
            if facts is not None: b["facts"] = facts
            return b

        if typ in IN:
            self.avail[acct] += amt
            return resp("APPROVE", ["NONE"], why=f"Incoming {typ} of {amt} credited.")
        if acct in self.frozen:
            return resp("DECLINE", ["ACCOUNT_FROZEN"], why="Source account is frozen.")
        if self.avail[acct] < amt:
            return resp("DECLINE", ["INSUFFICIENT_FUNDS"],
                        why=f"Available balance {self.avail[acct]} is lower than {amt}.")

        rules = await self.get_rules()
        facts = Facts(ev, t, self)
        matched = []
        for r in rules:
            if holds(r["when"], facts):
                matched.append(r)
                if r["stop"]: break
        if matched:
            decision = max((r["decision"] for r in matched), key=SEVERITY.get)
            reasons = list(dict.fromkeys(r["reason"] for r in matched if r["reason"] != "NONE")) or ["NONE"]
        else:
            decision, reasons = self.default["decision"], [self.default["reason"]]

        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.holds_used.get(hour, 0) >= self.cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.holds_used[hour] = self.holds_used.get(hour, 0) + 1
        actions = []
        if decision == "DECLINE" and any(r["decision"] == "DECLINE" and r["freeze"] for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # facts must be read before money moves (account.balance is "just before this event")
        names = dict.fromkeys(n for r in rules for n in read_facts(r["when"], [])
                              if n in FEATURES or n in BUILTINS)
        fact_out = {n: facts.get(n) for n in names}

        receiver = ev["counterparty"]["account_id"] if typ == "TRANSFER" and ev["rail"] == "INTERNAL" else None
        if decision == "APPROVE":
            self.avail[acct] -= amt
            if receiver in self.avail: self.avail[receiver] += amt
        elif decision == "HOLD":
            self.avail[acct] -= amt
            self.open_holds[ev["seq"]] = (acct, amt, receiver if receiver in self.avail else None)

        ids = [r["id"] for r in matched]
        why = (f"{decision} by {', '.join(ids)} ({', '.join(reasons)})" if ids else
               f"{decision}: no rule matched, default applied") + \
              "; facts: " + ", ".join(f"{k}={json.dumps(v)}" for k, v in fact_out.items()) + "."
        return resp(decision, reasons, ids, actions, fact_out, why)

    def updater(self, gen):
        """Background retries swap late-compiled rules in, only while this ruleset is still live."""
        def update(rules):
            if self.ended or gen != self.gen:
                return False
            if rules is not None:
                self.rules, self.rules_ready = rules, True
            return True
        return update

    async def get_rules(self):
        if not self.rules_ready:
            try:
                rules = await self.rules_task
                if not self.rules_ready:  # a background update may have landed meanwhile; it is newer
                    self.rules, self.rules_ready = rules, True
            except Exception:
                log.exception("rules compile failed; keeping previous ruleset")
        return self.rules


SESSIONS = {}


async def decide(raw):
    try:
        ev = validate(raw)
        sid, seq, key = ev["session_id"], ev["seq"], payload_key(ev)
        s = SESSIONS.get(sid)
        if ev["type"] == "SESSION_START":
            if s is None:
                SESSIONS[sid] = Session(ev)
                return 200, ACK
            return await s.submit(seq, ev, key)
        if s is None:
            raise Bad("UNKNOWN_SESSION")
        if ev["type"] in OUT or ev["type"] in IN:
            if ev["account_id"] not in s.avail: raise Bad("UNKNOWN_ACCOUNT")
            if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL" \
                    and ev["counterparty"]["account_id"] not in s.avail:
                raise Bad("UNKNOWN_ACCOUNT")
        return await s.submit(seq, ev, key)
    except Bad as b:
        return b.status, {"error": b.code}


# ---------------------------------------------------------------- tiny HTTP/1.1 server
async def handle(reader, writer):
    try:
        while True:
            line = await reader.readline()
            if not line:
                break
            method, target, _ = line.decode("latin-1").split(" ", 2)
            headers = {}
            while (h := await reader.readline()) not in (b"\r\n", b"\n", b""):
                k, _, v = h.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
            if headers.get("transfer-encoding", "").lower() == "chunked":
                body = b""
                while (size := int((await reader.readline()).split(b";")[0], 16)):
                    body += await reader.readexactly(size)
                    await reader.readline()
                await reader.readline()
            else:
                body = await reader.readexactly(int(headers.get("content-length", 0) or 0))
            p = target.split("?")[0].rstrip("/")
            if method == "GET" and p == "/health":
                status, out = 200, {"status": "ok"}
            elif method == "GET" and p == "/debug":
                status, out = 200, compiler_debug()
            elif method == "POST" and p == "/decide":
                status, out = await decide(body)
            else:
                status, out = 404, {"error": "NOT_FOUND"}
            data = json.dumps(out).encode()
            reason = {200: "OK", 400: "Bad Request", 404: "Not Found", 409: "Conflict",
                      422: "Unprocessable Entity"}[status]
            writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
            await writer.drain()
            if headers.get("connection", "").lower() == "close":
                break
    except (ConnectionError, asyncio.IncompleteReadError, ValueError):
        pass
    finally:
        writer.close()


async def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    port = int(os.environ.get("PORT", 8000))
    srv = await asyncio.start_server(handle, "0.0.0.0", port)
    log.info("listening on %s", port)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
