"""Flags ruleset v2 evaluation (FLG-1..6), mirroring engine/crates/experiment and sdk/node.

Pure: no I/O. Flags are the dicts of the /v1/flags document. The same vectors
(sdk/flags-v2-vectors.json) pin this evaluator to the engine and every other SDK.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

__all__ = ["bucket", "matches", "evaluate", "parse_rfc3339_ms"]

_MASK = (1 << 64) - 1


def bucket(salt: str, flag: str, subject: str) -> float:
    """FNV-1a 64 over salt, flag and subject (each followed by 0xff); top 53 bits as [0, 1)."""
    h = 0xCBF29CE484222325
    for part in (salt, flag, subject):
        for b in part.encode() + b"\xff":
            h = ((h ^ b) * 0x100000001B3) & _MASK
    return (h >> 11) / 2**53


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _same(a: Any, b: Any) -> bool:
    """JSON equality: numbers by value, never a bool against a number."""
    if _num(a) and _num(b):
        return float(a) == float(b)
    if _num(a) or _num(b) or isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


_RFC3339 = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2}):(\d{2})(\.\d+)?(Z|z|[+-]\d{2}:\d{2})$"
)


def parse_rfc3339_ms(s: str) -> int | None:
    """RFC 3339 to Unix ms; None when malformed (the bound is then ignored, like the engine)."""
    m = _RFC3339.match(s or "")
    if not m:
        return None
    frac = (m.group(7) or ".")[1:4].ljust(3, "0")
    try:
        tz = m.group(8).upper().replace("Z", "+00:00")
        dt = datetime.fromisoformat(f"{s[:19].replace('t', 'T').replace(' ', 'T')}{tz}")
    except ValueError:
        return None
    return int(dt.timestamp()) * 1000 + int(frac)


def matches(c: dict, ctx: dict) -> bool:
    """One targeting condition; a missing attribute only satisfies the negative operators."""
    attr, op, want = c.get("attr", ""), c.get("op", ""), c.get("value")
    if attr == "audience":
        actual: Any = list(ctx.get("segments") or [])
    elif attr == "environment":
        actual = ctx.get("environment")
    elif attr == "subject":
        actual = ctx.get("subject") or ""
    elif attr.startswith("trait."):
        actual = (ctx.get("traits") or {}).get(attr[6:])
    else:
        actual = None
    missing = actual is None
    if op in ("exists", "known"):
        return not missing
    if op in ("not_exists", "unknown"):
        return missing
    wants = want if isinstance(want, list) else [want]

    def any_in(a: Any) -> bool:
        xs = a if isinstance(a, list) else [a]
        return any(_same(x, w) for x in xs for w in wants)

    if op in ("not_in", "neq"):
        return missing or not any_in(actual)
    if missing:
        return False
    if op in ("in", "eq"):
        return any_in(actual)
    if op in ("gt", "gte", "lt", "lte"):
        if _num(actual) and _num(want) or isinstance(actual, str) and isinstance(want, str):
            o = (actual > want) - (actual < want)
            return {"gt": o > 0, "gte": o >= 0, "lt": o < 0, "lte": o <= 0}[op]
        return False
    if op == "contains":
        if isinstance(actual, str):
            return isinstance(want, str) and want in actual
        return isinstance(actual, list) and any(_same(x, want) for x in actual)
    return False


def evaluate(flag: dict, ctx: dict) -> dict:
    """Evaluate one flag. ctx: subject (account id once known, else anonymous id),
    personalization (bool), segments, traits, environment, now (Unix ms; absent = no schedule).
    Returns {variant, value, exposure}; exposure is True only for a random assignment."""
    variants = flag.get("variants") or []

    def decide(key: str, exposure: bool) -> dict:
        v = next((x.get("value") for x in variants if x.get("key") == key), None)
        return {"variant": key, "value": key if v is None else v, "exposure": exposure}

    default = decide(flag.get("default_variant", "control"), False)
    total = sum(v.get("weight", 0) for v in variants)
    subject = ctx.get("subject") or ""
    if not ctx.get("personalization") or not flag.get("enabled") or total == 0 or not subject:
        return default
    envs = flag.get("environments") or []
    if envs and ctx.get("environment") not in envs:
        return default
    now = ctx.get("now")
    if now is not None:
        start = parse_rfc3339_ms(flag.get("start_at") or "")
        end = parse_rfc3339_ms(flag.get("end_at") or "")
        if (start is not None and now < start) or (end is not None and now >= end):
            return default
    key = flag.get("key", "")

    def split(pct: float) -> dict:
        if bucket("rollout", key, subject) * 100 >= min(100.0, max(0.0, pct)):
            return default
        at = bucket("variant", key, subject) * total
        for v in variants:
            if at < v.get("weight", 0):
                return decide(v["key"], True)
            at -= v.get("weight", 0)
        return default

    for r in flag.get("rules") or []:
        if all(matches(c, ctx) for c in r.get("conditions") or []):
            if r.get("variant") is not None:
                return decide(r["variant"], False)
            pct = r.get("rollout_pct")
            return split(100.0 if pct is None else pct)
    audience = flag.get("audience")
    if audience and audience not in (ctx.get("segments") or []):
        return default
    pct = flag.get("rollout_pct")
    return split(100.0 if pct is None else pct)
