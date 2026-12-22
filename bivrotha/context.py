"""Request context: bind a request's subject once, and `from_context()` returns it anywhere below (threads, asyncio tasks).

    with with_subject(client, {"anonymous_id": aid}, consent=["analytics"]):
        handler()          # somewhere inside: from_context().track("signed_up")
"""
from __future__ import annotations

import copy
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterable, Iterator

from . import DEFAULT_PURPOSE, Bivrotha

_current: ContextVar["Bound | None"] = ContextVar("bivrotha_context", default=None)


class Bound:
    """A client with the request's subject (and traceparent) filled in."""

    def __init__(self, client: Bivrotha, subject: dict) -> None:
        self.client = client
        self.subject = subject

    def track(self, event: str, props: dict | None = None, purpose: str = DEFAULT_PURPOSE, **kw: Any) -> bool:
        return self.client.track(event, props, kw.pop("subject", None) or self.subject, purpose, **kw)


@contextmanager
def with_subject(client: Bivrotha, subject: dict, consent: Iterable[str] | None = None,
                 traceparent: str | None = None) -> Iterator[Bound]:
    """Runs the block with `from_context()` returning a client bound to `subject`. `consent` is what this visitor granted (default: the client's own)."""
    c = client.for_request(traceparent) if traceparent else copy.copy(client)
    if consent is not None:
        c.set_consent(consent)
    bound = Bound(c, subject)
    token = _current.set(bound)
    try:
        yield bound
    finally:
        _current.reset(token)


def from_context() -> Bound | None:
    """The `Bound` client of the enclosing `with_subject`, or None outside one."""
    return _current.get()
