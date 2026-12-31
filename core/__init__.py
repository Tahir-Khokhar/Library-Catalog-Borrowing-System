"""Cross-cutting, non-Django utilities shared by the domain apps.

This package is intentionally *not* a Django app: it holds framework-neutral
domain exceptions and small helpers used by multiple apps.
"""

__all__ = ["exceptions", "utils"]
