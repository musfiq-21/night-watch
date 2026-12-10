# Night Watch

Real-time rule engine for BYTE CITY Mission 01. Standard-library Python server; `anthropic` is only used to compile English rules.

## Run
    ANTHROPIC_API_KEY=... PORT=8000 python3 server.py

Must run as **one process** (state is in memory). Env: `NW_MODEL` (default `claude-opus-5-5`), `NW_EFFORT` (default `low`), `NW_COMPILE_TIMEOUT` (default 6.5 s).

## Test (server running)
    python3 replay.py night0.json http://127.0.0.1:8000
    python3 selftest.py http://127.0.0.1:8000

## Files
- `server.py`: HTTP server, validation, per-night ordering (gap timeout), idempotency, ledger and decision pipeline (§10.2)
- `engine.py`: features, built-in facts, condition evaluation (Rule Language §1.3-§2)
- `compiler.py`: English to compiled rule via Claude, cached by text. `rules_cache.json` is seeded with the Night 0 rules.
- `rule_language.txt`: the rule-language spec, used as the compiler prompt

RULES_UPDATE is ACKed at once and compiled in the background; the next event that needs rules waits for the compile.
