"""Facts, features and condition evaluation (Rule Language §1.3-§2). Pure functions, no I/O."""
import unicodedata
from datetime import date

OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MFS, CARD, TR, LOGIN = {"MFS_CASHOUT"}, {"CARD_TXN"}, {"TRANSFER"}, {"LOGIN"}


def jt(x):
    """JSON type tag: booleans are not numbers."""
    if x is None: return "null"
    if isinstance(x, bool): return "bool"
    if isinstance(x, (int, float)): return "num"
    if isinstance(x, str): return "str"
    if isinstance(x, list): return "list"
    return "obj"


def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def path(ev, p):
    cur = ev
    for part in p.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


KEYS = {
    "account": "account_id", "customer": "customer.id", "card": "card_id",
    "device": "device_id", "payee": "counterparty.account_id",
}
failed = lambda e: e.get("success") is False
ok_login = lambda e: e.get("success") is True

# name: (event types, key, window minutes or None, current counts, aggregate, field, filter)
FEATURES = {
    "f.agents_90m": (MFS, "account", 90, True, "distinct", "agent_id", None),
    "f.bills_20m": ({"BILL_PAY"}, "account", 20, False, "count", None, None),
    "f.card_30m": (CARD, "card", 30, False, "count", None, None),
    "f.card_cnt_5m": (CARD, "card", 5, False, "count", None, None),
    "f.card_count_10m": (CARD, "card", 10, False, "count", None, None),
    "f.card_max_120m": (CARD, "card", 120, True, "max", "amount", None),
    "f.card_max_30m": (CARD, "card", 30, False, "max", "amount", None),
    "f.card_txn_15m": (CARD, "card", 15, False, "count", None, None),
    "f.cash_count_60m": (MFS, "customer", 60, False, "count", None, None),
    "f.cash_max_45m": (MFS, "account", 45, False, "max", "amount", None),
    "f.cashouts_10m": (MFS, "account", 10, False, "count", None, None),
    "f.cp_senders_30m": (TR, "payee", 30, True, "distinct", "account_id", None),
    "f.cust_amt_60m": ({"TRANSFER", "LOGIN"}, "customer", 60, False, "sum", "amount", None),
    "f.dev_big_60m": ({"TRANSFER", "MFS_CASHOUT"}, "device", 60, False, "count", None,
                      lambda e: is_int(e.get("amount")) and e["amount"] >= 10000),
    "f.dev_fail_30m": (LOGIN, "device", 30, False, "count", None, failed),
    "f.dev_people_60m": ({"LOGIN", "TRANSFER"}, "device", 60, False, "distinct", "customer.id", None),
    "f.devices_60m": (LOGIN, "customer", 60, False, "distinct", "device_id", None),
    "f.failed_25m": (LOGIN, "customer", 25, False, "count", None, failed),
    "f.last_memo": (TR, "account", None, False, "latest", "memo", None),
    "f.last_out_memo": ({"TRANSFER", "MFS_CASHOUT"}, "account", None, False, "latest", "memo", None),
    "f.last_reset_method": ({"PASSWORD_RESET"}, "customer", None, False, "latest", "method", None),
    "f.mins_since_device_change": ({"DEVICE_CHANGE"}, "customer", None, False, "mins", None, None),
    "f.mins_since_fail": (LOGIN, "customer", None, False, "mins", None, failed),
    "f.mins_since_login": (LOGIN, "customer", None, False, "mins", None, ok_login),
    "f.mins_since_out": (OUT, "account", None, False, "mins", None, None),
    "f.mins_since_reset": ({"PASSWORD_RESET"}, "customer", None, False, "mins", None, None),
    "f.mins_since_sim_swap": ({"SIM_SWAP"}, "customer", None, False, "mins", None, None),
    "f.new_device": ({"DEVICE_CHANGE"}, "customer", None, False, "latest", "new_device_id", None),
    "f.out_cnt_60m": (OUT, "account", 60, False, "count", None, None),
    "f.out_new_sum_90m": (TR, "account", 90, False, "sum", "amount",
                          lambda e: path(e, "counterparty.first_seen") is None),
    "f.out_sum_30m_inc": (OUT, "account", 30, True, "sum", "amount", None),
    "f.payers_60m": (TR, "payee", 60, False, "distinct", "account_id", None),
    "f.senders_15m": (TR, "payee", 15, True, "distinct", "account_id", None),
    "f.senders_to_cp_60m": (TR, "payee", 60, True, "distinct", "account_id", None),
    "f.small_card_10m": (CARD, "card", 10, False, "count", None,
                         lambda e: is_int(e.get("amount")) and e["amount"] <= 100),
    "f.tr_max_60m": (TR, "account", 60, False, "max", "amount", None),
}
for n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{n}m"] = (LOGIN, "customer", n, False, "count", None, failed)
for n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{n}m"] = (OUT, "account", n, False, "count", None, None)
for n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{n}m"] = (OUT, "account", n, False, "sum", "amount", None)

BUILTINS = {"account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
            "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
            "counterparty.mins_since_beneficiary_add"}


def feature(name, ev, t, history):
    """history: list of (event, ts_seconds) already processed, in seq order."""
    types, key, win, inc, agg, field, flt = FEATURES[name]
    k = path(ev, KEYS[key])
    if k is None:
        return None
    cands = [(e, te) for e, te in history
             if e["type"] in types and path(e, KEYS[key]) == k and jt(path(e, KEYS[key])) == jt(k)
             and (flt is None or flt(e)) and (win is None or te >= t - win * 60)]
    if inc and ev["type"] in types and (flt is None or flt(ev)):
        cands.append((ev, t))
    if agg == "count":
        return len(cands)
    if agg == "sum":
        return sum(e["amount"] for e, _ in cands if is_int(e.get("amount")))
    if agg == "max":
        vals = [e["amount"] for e, _ in cands if is_int(e.get("amount"))]
        return max(vals) if vals else None
    if agg == "distinct":
        import json
        return len({json.dumps([jt(v), v]) for e, _ in cands if (v := path(e, field)) is not None})
    if not cands:
        return None
    e, te = cands[-1]
    return path(e, field) if agg == "latest" else (t - te) // 60


def builtin(name, ev, t, s):
    """s: the Session (balances, fraud payees, history). Only called for money-out events."""
    typ, cp = ev["type"], ev.get("counterparty") or {}
    if name == "account.balance":
        return s.avail[ev["account_id"]]
    if name == "txn.hour":
        return int(ev["ts"][11:13])  # ts is always +06:00, i.e. Dhaka clock
    if name == "txn.geo_is_home":
        return None if ev.get("geo") is None else ev["geo"] == path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        return ev["amount"] * 100 // max(1, path(ev, "customer.avg_monthly_out") or 0)
    if typ != "TRANSFER":
        return None
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        return None if fs is None else (date.fromisoformat(ev["ts"][:10]) - date.fromisoformat(fs)).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in s.fraud_payees
    if name == "counterparty.mins_since_beneficiary_add":
        cust = path(ev, "customer.id")
        last = None
        for e, te in s.history:
            if e["type"] == "BENEFICIARY_ADD" and path(e, "customer.id") == cust \
                    and path(e, "beneficiary.account_id") == cp.get("account_id"):
                last = te
        return None if last is None else (t - last) // 60
    return None


class Facts:
    """Lazy, cached fact lookup for one event."""
    def __init__(self, ev, t, session):
        self.ev, self.t, self.s, self.cache = ev, t, session, {}

    def get(self, name):
        if name not in self.cache:
            if name.startswith("event."):
                v = path(self.ev, name[6:])
            elif name in FEATURES:
                v = feature(name, self.ev, self.t, self.s.history)
            elif name in BUILTINS:
                v = builtin(name, self.ev, self.t, self.s)
            else:
                v = None  # not in the keyword table: missing
            self.cache[name] = v
        return self.cache[name]


def nfc(s):
    return unicodedata.normalize("NFC", s).lower()


def holds(c, facts):
    if "all" in c: return all(holds(x, facts) for x in c["all"])
    if "any" in c: return any(holds(x, facts) for x in c["any"])
    if "not" in c: return not holds(c["not"], facts)
    v, op, val = facts.get(c["fact"]), c["op"], c.get("value")
    if op == "is_missing": return v is None
    if v is None: return False
    if op in ("eq", "neq"):
        if jt(v) != jt(val): return False
        return (v == val) if op == "eq" else (v != val)
    if op in ("gt", "gte", "lt", "lte"):
        if jt(v) != "num" or jt(val) != "num": return False
        return {"gt": v > val, "gte": v >= val, "lt": v < val, "lte": v <= val}[op]
    if op in ("in", "not_in"):
        if not isinstance(val, list): return False
        hit = any(jt(e) == jt(v) and e == v for e in val)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(v, str) or not isinstance(val, list): return False
        s = nfc(v)
        return any(isinstance(e, str) and nfc(e) in s for e in val)
    return False


def read_facts(c, out):
    """Collect every fact keyword a condition reads."""
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])): read_facts(x, out)
    elif "not" in c: read_facts(c["not"], out)
    elif "fact" in c: out.append(c["fact"])
    return out
