"""Shared plumbing of the generated management methods (admin_gen.py)."""
from __future__ import annotations

import urllib.parse
from datetime import datetime, timezone
from typing import Any


def _q(v: Any) -> str:
    """A query value: a list is comma-joined, a bool is true/false."""
    if isinstance(v, (list, tuple)):
        return ",".join(_q(x) for x in v)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _iso(v: Any) -> Any:
    """ISO-8601 UTC with milliseconds; a string that does not parse is sent as it is."""
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v[:-1] + "+00:00" if v.endswith("Z") else v)
        except ValueError:
            return v
    if isinstance(v, datetime):
        v = (v if v.tzinfo else v.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        return v.strftime("%Y-%m-%dT%H:%M:%S.") + f"{v.microsecond // 1000:03d}Z"
    return v


def _params(params: dict | None, o: dict) -> dict:
    p = {**o.get("defaults", {}), **(params or {})}
    return {k: _iso(v) if k in o.get("time", ()) else v for k, v in p.items()}


def _query(p: dict, o: dict, rest: bool) -> dict:
    q = dict(o.get("fixed", {}))
    for k, v in p.items():
        if v is not None and not (rest and k not in o.get("query", ())):
            q[o.get("rename", {}).get(k, k)] = _q(v)
    return q


def call(c: Any, method: str, path: str, args: list, params: dict | None, o: dict, org: str | None = None) -> Any:
    """One management call: path ids are quoted into the `{}` holes; o["body"] is none (params are the
    query), rest (params outside o["query"] are the JSON body) or whole (params are the body)."""
    for a in args:
        path = path.replace("{}", urllib.parse.quote(str(a), safe=""), 1)
    p = _params(params, o)
    mode = o.get("body", "none")
    body = None if mode == "none" else p if mode == "whole" else {k: v for k, v in p.items() if k not in o.get("query", ())}
    if mode == "whole" and params is None:
        body = {}
    from . import _uuid7
    return c._send(method, c._mgmt(path, _query(p, o, mode != "none"), org), body,
                   idem=_uuid7() if method in ("POST", "PUT", "PATCH") else None)


def pager(c: Any, path: str, params: dict | None, o: dict, org: str | None = None):
    """Every item of a list, page by page; the filters go with every page."""
    return c.paginate(path, _query(_params(params, o), o, False), org)
