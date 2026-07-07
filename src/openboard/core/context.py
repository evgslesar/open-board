from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RequestContext:
    user_id: int
    user_name: str
    user_email: str
    is_admin: bool
    avatar_color: str = "#F59E0B"
    locale: str = "en"
