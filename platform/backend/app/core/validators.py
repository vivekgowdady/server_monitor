"""Shared field types.

Email is checked for shape only: strict validators (email-validator) reject
special-use domains such as the seeded admin's admin@infrapulse.local.
"""
import re
from typing import Annotated

from pydantic import AfterValidator

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")


def _email(v: str) -> str:
    v = (v or "").strip()
    if len(v) > 254 or not _EMAIL_RE.match(v):
        raise ValueError("Enter a valid email address")
    return v


Email = Annotated[str, AfterValidator(_email)]
