"""Shared dataclass and function contract for 32-bit (agent-search/1).

Named ``contracts.py`` (instead of ``types.py``) so it never shadows
Python's standard-library ``types`` module when run from the repo root.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

WarningCode = Literal[
    "login_required",
    "not_found",
    "outdated",
    "injection",
    "partial",
    "other",
]
SliceKind = Literal["section", "table", "chart"]
TrustZone = Literal["official", "review", "quoted"]
DateEventKind = Literal[
    "published",
    "updated",
    "effective",
    "amended",
    "suspended",
    "repealed",
    "future",
]

MAX_WARNING_DETAIL_CHARS = 300
MAX_WHY_CHARS = 300
MAX_SNIPPET_CHARS = 200
MAX_SLICE_ID_CHARS = 200


def clip_text(text: str, limit: int) -> str:
    """Trim whitespace and enforce a hard character cap."""
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


@dataclass(frozen=True)
class WarningItem:
    code: WarningCode
    detail: str  # MUST be <= 300 chars

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", clip_text(self.detail, MAX_WARNING_DETAIL_CHARS))

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "detail": self.detail}


@dataclass(frozen=True)
class AccountCreds:
    username: str = ""
    password: str = ""
    login_url: str = ""
    cookie: str = ""

    def has_credentials(self) -> bool:
        return bool(self.cookie or (self.username and self.password))

    def scrub_secrets(self, text: str) -> str:
        """Remove any sensitive account values from a string before logging/returning."""
        result = text
        for secret in (self.password, self.cookie):
            if secret and len(secret) >= 3:
                result = result.replace(secret, "[REDACTED]")
        return result


@dataclass
class FetchedDoc:
    url: str
    status: int  # HTTP status (0 on network/timeout error)
    content_type: str  # lowercased MIME type without charset params
    body_bytes: bytes  # raw bytes (PDF, HTML, JSON, etc.)
    html: str  # decoded text/HTML (empty for binary PDFs)
    xhr_json: list[dict[str, Any]] = field(default_factory=list)
    used_browser: bool = False
    is_login_wall: bool = False
    warnings: list[WarningItem] = field(default_factory=list)


@dataclass
class SafetyResult:
    cleaned_html: str
    zone_map: dict[str, TrustZone] = field(default_factory=dict)
    stripped_count: int = 0
    warnings: list[WarningItem] = field(default_factory=list)


@dataclass
class DateEvent:
    date: str  # YYYY-MM-DD
    kind: DateEventKind
    snippet: str = ""  # <= 200 chars of context around the date

    def __post_init__(self) -> None:
        if self.snippet:
            self.snippet = clip_text(self.snippet, MAX_SNIPPET_CHARS)


@dataclass
class DateInfo:
    published: str | None = None  # YYYY-MM-DD
    updated: str | None = None  # YYYY-MM-DD
    effective_dates: list[str] = field(default_factory=list)  # sorted YYYY-MM-DD
    events: list[DateEvent] = field(default_factory=list)
    is_outdated: bool = False
    warnings: list[WarningItem] = field(default_factory=list)


@dataclass
class SliceItem:
    slice_id: str  # 1..200 chars, deterministic
    kind: SliceKind  # "section" | "table" | "chart"
    title: str
    content: str
    tokens: int  # int >= 0
    date: str | None = None  # YYYY-MM-DD or None
    trust_zone: TrustZone = "official"
    warnings: list[WarningItem] = field(default_factory=list)


@dataclass(frozen=True)
class SearchCandidate:
    url: str
    title: str
    date: str | None  # YYYY-MM-DD or None
    trust: float  # 0.0..1.0
    why: str  # <= 300 chars

    def __post_init__(self) -> None:
        clamped = max(0.0, min(1.0, float(self.trust)))
        object.__setattr__(self, "trust", clamped)
        object.__setattr__(self, "why", clip_text(self.why, MAX_WHY_CHARS))

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "title": self.title,
            "date": self.date,
            "trust": round(self.trust, 4),
            "why": self.why,
        }
