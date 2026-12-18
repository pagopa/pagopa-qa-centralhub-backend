"""Masking of IP addresses and GUIDs before anything is stored (docs/ea-map/DESIGN-apim.md §9).

An IPv4 address becomes ``ip-<8 hex>``: a keyed hash (HMAC with the application's encryption
key), so APIs pointing at the same address stay grouped while the address itself, which a plain
hash of the 10.x space would reveal by brute force, is not recoverable from the data.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from app.config import settings

GUID_MASK = "•••"
_GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_IP = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?:/\d{1,2})?(?![\w.])")


def ip_token(ip: str) -> str:
    digest = hmac.new(settings.encryption_key.encode(), ip.encode(), hashlib.sha256).hexdigest()
    return f"ip-{digest[:8]}"


def mask_text(value: str) -> str:
    return _IP.sub(lambda m: ip_token(m.group(1)), _GUID.sub(GUID_MASK, value))


def mask_data(value: Any) -> Any:
    """Mask every string inside a JSON-like structure (keys included)."""
    if isinstance(value, str):
        return mask_text(value)
    if isinstance(value, list):
        return [mask_data(v) for v in value]
    if isinstance(value, dict):
        return {mask_text(k) if isinstance(k, str) else k: mask_data(v) for k, v in value.items()}
    return value
