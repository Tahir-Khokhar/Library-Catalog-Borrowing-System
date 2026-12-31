"""Small hygiene helpers shared across apps."""

from __future__ import annotations


def mask_email(address: str | None) -> str:
    """Return a log-safe version of an email address.

    ``reader@example.org`` -> ``r*****@example.org``. Local part is truncated
    so logs never carry full personal identifiers. Returns ``"<no-email>"``
    for missing/invalid input rather than raising.
    """
    if not address or "@" not in address:
        return "<no-email>"
    local, _, domain = address.partition("@")
    if not local:
        return f"*****@{domain}"
    return f"{local[0]}*****@{domain}"
