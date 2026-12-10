"""English rule text -> compiled rule, via Claude. Results are cached by exact text.

Env: ANTHROPIC_API_KEY, NW_MODEL (default claude-opus-5-5), NW_EFFORT (default low),
NW_COMPILE_TIMEOUT seconds (default 6.5).
"""
import asyncio, json, os, logging, pathlib, re

log = logging.getLogger("nightwatch.compiler")
HERE = pathlib.Path(__file__).parent
SPEC = (HERE / "rule_language.txt").read_text()
CACHE_FILE = HERE / "rules_cache.json"
CACHE = json.loads(CACHE_FILE.read_text()) if CACHE_FILE.exists() else {}
MODEL = os.environ.get("NW_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("NW_EFFORT", "low")
TIMEOUT = float(os.environ.get("NW_COMPILE_TIMEOUT", "6.5"))

OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}

SYSTEM = f"""You compile one fraud rule, spoken in English by a bank risk desk, into an exact JSON rule.
The full rule language and keyword table follow. Obey them exactly.

<rule_language>
{SPEC}
</rule_language>

Output ONLY one JSON object, no prose, no code fence:
{{"when": <condition>, "decision": "APPROVE"|"HOLD"|"DECLINE", "reason": <reason enum>, "freeze": bool, "stop": bool}}

Instructions:
- condition is {{"fact","op","value"}} | {{"all":[...]}} | {{"any":[...]}} | {{"not": c}}. Keep the grouping the text says.
- Map every phrase to exactly one keyword of the table. Pick the feature whose definition matches every detail:
  event types counted, key (account / customer / card / device / payee), window minutes, whether the current
  event counts ("including this one" -> a feature where the current event also counts).
- If the text mentions something the keyword table does not define (a risk score, a window the table lacks),
  use the fact name "undefined.<short_name>" so it reads as missing. Never substitute a near match.
- Values keep their exact JSON type: numbers as integers, true/false as booleans, quoted strings exactly as quoted
  (case, spacing, Bangla kept). If the text names a type ("the number 1", "the string \\"7000\\""), use that type.
- Enum words: "sent by RTGS" -> "RTGS", "elderly customers" -> "ELDERLY", "aged 60 or more" -> "60+", etc.
- Boundaries: "X or more"/"at least X" gte; "X or less"/"no more than X" lte; "more than X" gt; "less than X" lt.
- "is not equal to"/"is something other than" -> neq. "it is not the case that ..." -> not over that group.
  "is missing or null" -> is_missing (value null). "is one of" -> in, "is none of" -> not_in.
  "contains any of these, ignoring case" -> contains_any.
- An empty list or group is kept empty ("one of an empty list" -> in with []; "all of an empty list" -> {{"all": []}}).
- freeze is true only when the text says to freeze the account. stop is true for "don't check any further rules",
  false for "keep checking the rest".
"""


def valid_cond(c, depth=0):
    if not isinstance(c, dict) or depth > 8: return False
    if "all" in c or "any" in c:
        xs = c.get("all", c.get("any"))
        return len(c) == 1 and isinstance(xs, list) and all(valid_cond(x, depth + 1) for x in xs)
    if "not" in c:
        return len(c) == 1 and valid_cond(c["not"], depth + 1)
    return isinstance(c.get("fact"), str) and c.get("op") in OPS and ("value" in c or c["op"] == "is_missing")


def valid(r):
    return (isinstance(r, dict) and valid_cond(r.get("when")) and r.get("decision") in DECISIONS
            and r.get("reason") in REASONS and isinstance(r.get("freeze"), bool) and isinstance(r.get("stop"), bool))


try:  # import at startup: importing on the first request took >8 s on Render's free CPU
    import anthropic
    _client = anthropic.AsyncAnthropic(timeout=TIMEOUT, max_retries=0)
    log.warning("anthropic %s ready, model=%s, key set=%s", anthropic.__version__, MODEL,
                bool(os.environ.get("ANTHROPIC_API_KEY")))
except Exception as e:
    _client = None
    log.error("anthropic client unavailable: %r", e)


async def llm(text):
    msg = await _client.messages.create(
        model=MODEL, max_tokens=4000,
        output_config={"effort": EFFORT},
        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Rule text:\n{text}"}],
    )
    out = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", out, re.S)
    return json.loads(m.group(0)) if m else None


async def compile_text(text):
    if text in CACHE:
        return CACHE[text]
    try:
        r = await asyncio.wait_for(llm(text), TIMEOUT + 0.5)
    except Exception as e:
        log.error("compile failed (%s: %s): %s", type(e).__name__, e, text[:120])
        return None
    if not valid(r):
        log.error("compile produced invalid rule %r for: %s", r, text[:120])
        return None
    if r["decision"] != "DECLINE":
        r["freeze"] = False
    CACHE[text] = r
    log.info("compiled: %s -> %s", text[:80], json.dumps(r))
    return r


async def compile_ruleset(rs):
    """Enabled rules sorted by (priority, id); a rule that fails to compile is dropped (never matches)."""
    rules = sorted((r for r in rs.get("rules", []) if r.get("enabled")),
                   key=lambda r: (r["priority"], r["id"]))
    compiled = await asyncio.gather(*(compile_text(r["text"]) for r in rules))
    return [{"id": r["id"], **c} for r, c in zip(rules, compiled) if c]
