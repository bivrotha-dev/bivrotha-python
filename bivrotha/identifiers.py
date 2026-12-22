"""Identifier helpers (shared vectors: sdk/conformance.d/dx-sdk-helpers.json, run by every SDK)."""
from __future__ import annotations

import hashlib
import re
from typing import Any, Iterable

_EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# A key is secret by its whole segments (camelCase, `_`, `-`, `.`), never by a substring: `max_tokens`, `token_count`,
# `tokenizer` and `passwordless_enabled` are not.
_WORDS = frozenset(("password", "passwd", "pwd", "passphrase", "secret", "ssn", "cvv", "cvc", "authorization"))
_JOINED = frozenset(("apikey", "accesskey", "privatekey", "secretkey", "cardnumber", "cardnum", "accesstoken",
                     "refreshtoken", "idtoken", "authtoken", "apitoken", "bearertoken", "sessiontoken", "csrftoken"))


def _secret_key(key: str) -> bool:
    seg = [x.lower() for x in re.split(r"[^A-Za-z0-9]+", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key)) if x]
    return seg == ["token"] or any(
        w in _WORDS or w in _JOINED or (i > 0 and seg[i - 1] + w in _JOINED) for i, w in enumerate(seg))


def normalize_email(raw: str) -> str | None:
    """Trimmed, lower-cased address; for gmail.com and googlemail.com also without dots and `+tag`. None when it is not an address."""
    s = str(raw).strip().lower()
    at = s.find("@")
    if at < 1 or at != s.rfind("@") or re.search(r"\s", s):
        return None
    local, domain = s[:at], s[at + 1:]
    if "." not in domain or domain.startswith(".") or domain.endswith("."):
        return None
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+")[0].replace(".", "")
        domain = "gmail.com"
        if not local:
            return None
    return f"{local}@{domain}"


def normalize_phone(raw: str, default_calling_code: str | None = None) -> str | None:
    """E.164 (`+14155552671`) or None. A number without `+` or `00` needs `default_calling_code` (digits, e.g. "44"); its one leading 0 is dropped, except for code 1."""
    s = str(raw).strip()
    if not re.fullmatch(r"\+?[\d\s().-]*", s):
        return None
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        pass
    elif digits.startswith("00"):
        digits = digits[2:]
    elif default_calling_code and re.fullmatch(r"\d{1,3}", default_calling_code):
        digits = default_calling_code + (digits if default_calling_code == "1" else re.sub(r"^0", "", digits))
    else:
        return None
    return f"+{digits}" if re.fullmatch(r"[1-9]\d{7,14}", digits) else None


def hash_identifier(kind: str, raw: str, default_calling_code: str | None = None) -> str | None:
    """SHA-256 (lower-case hex) of the normalized email or phone, the form ad platforms match on; None when it does not normalize."""
    if kind not in ("email", "phone"):
        raise ValueError("kind is email or phone")
    v = normalize_email(raw) if kind == "email" else normalize_phone(raw, default_calling_code)
    return None if v is None else hashlib.sha256(v.encode()).hexdigest()


def scrub_pii(value: Any, allow: Iterable[str] = (), deny: Iterable[str] = ()) -> Any:
    """A copy with secret keys set to "[redacted]" and email addresses in text to "[email]". `allow` and `deny`
    are key names (any case, exact) that are never or always redacted; deny wins."""
    a, d = {k.lower() for k in allow}, {k.lower() for k in deny}

    def walk(v: Any) -> Any:
        if isinstance(v, str):
            return _EMAIL_IN_TEXT.sub("[email]", v)
        if isinstance(v, (list, tuple)):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: "[redacted]" if str(k).lower() in d or (str(k).lower() not in a and _secret_key(str(k))) else walk(x)
                    for k, x in v.items()}
        return v

    return walk(value)
