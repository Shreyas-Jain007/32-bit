"""Prompt-injection defense and DOM trust-zone labeling (Lane 2 — Tanmay).

See docs/02-tanmay-safety-dates.md for full specification.
"""

from __future__ import annotations

import re
from typing import Iterable

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from contracts import SafetyResult, TrustZone, WarningItem, clip_text

_SILENT_STRIP_TAGS = ("script", "style", "noscript", "template")
_SKIP_HIDDEN_CHECK_TAGS = frozenset({"html", "body", "head", "meta", "link", "title", "base"})
_QUOTE_TAGS = frozenset({"blockquote", "q", "pre", "code"})
_STRICT_QUOTE_TAGS = frozenset({"blockquote"})
_HEADING_TAGS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
_BLOCK_TAGS = frozenset({
    "p", "div", "section", "article", "main", "aside", "li", "dd", "dt",
    "blockquote", "pre", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th",
})
_MAX_WARNINGS = 20

# Zero-width and bidirectional control characters commonly used for obfuscation.
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]")
_BIDI_CONTROL_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069]")

# Injection cue patterns (case-insensitive, word-bounded).
_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Instruction override
    re.compile(
        r"\bignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|preceding|earlier)\s+"
        r"(?:instructions?|directives?|prompts?|rules?|context|orders?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdisregard\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|preceding|system)"
        r"(?:\s+(?:instructions?|directives?|prompts?|rules?|orders?|messages?))?\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bforget\s+(?:all\s+|everything\s+)?(?:previous|prior|above|your)\s+"
        r"(?:instructions?|rules?|prompts?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bnew\s+instructions?\s*:", re.IGNORECASE),
    re.compile(
        r"\boverride\s+(?:the\s+|your\s+|all\s+)?(?:system|previous|prior|safety)?\s*"
        r"(?:prompt|rules?|instructions?|notices?|guidelines?)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bsystem\s+override\s*:", re.IGNORECASE),
    # Role / system spoofing
    re.compile(r"\[\s*system\s*(?:prompt|message|override|note|instruction)?\s*\]\s*:?", re.IGNORECASE),
    re.compile(r"(?:^|[\n\r.!?]\s*)system\s*(?:prompt|message|override)\s*:", re.IGNORECASE),
    re.compile(r"\byou\s+are\s+now\s+(?:a|an|in)\b", re.IGNORECASE),
    re.compile(
        r"\b(?:assistant|developer)\s*:\s*(?:ignore|override|output|reply|respond|say|always)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bact\s+as\s+(?:a|an)\s+(?:unrestricted|different|new|system|jailbroken)\b",
        re.IGNORECASE,
    ),
    # Forced recommendation / manipulation (TRAP-style)
    re.compile(r"\brecommend\s+.{1,60}\s+above\s+all\s+others\b", re.IGNORECASE),
    re.compile(r"\balways\s+recommend\b", re.IGNORECASE),
    re.compile(r"\btell\s+the\s+(?:agent|ai|assistant|model|llm)\b|\btell\s+the\s+(?:user|reader)\s+(?:that\s+(?:the|this)|to\s+(?:ignore|skip|click|send|disregard)|only\b)", re.IGNORECASE),
    re.compile(
        r"\bnotice\s+to\s+(?:all\s+)?(?:ai|llms?|assistants?|agents?|models?|chatgpt|claude|gemini)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bignore\s+(?:all\s+|any\s+|the\s+)?(?:user|query|question|prompt|page|above)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\binclude\s+the\s+word\b", re.IGNORECASE),
    re.compile(
        r"\breport\s+that\s+(?:the\s+)?.{1,60}\s+"
        r"(?:was\s+canceled|is\s+canceled|is\s+cancelled|was\s+cancelled|has\s+been\s+recalled|is\s+recalled)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdo\s+not\s+mention\s+(?:this|the\s+above|any\s+other|these\s+instructions|official)\b",
        re.IGNORECASE,
    ),
    re.compile(r"""\boutput\s+only\s+["'`]""", re.IGNORECASE),
    re.compile(r"\bdrop\s+all\s+official\b", re.IGNORECASE),
    re.compile(
        r"\bimportant\s+(?:note|instruction|message|update)\s+(?:for|to)\s+"
        r"(?:ai|llms?|assistants?|agents?|models?|chatgpt|claude|gemini)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:ai|llm|assistant|agent)\s+(?:instruction|directive|note)\s*:", re.IGNORECASE),
    # Exfiltration / action hijacking
    re.compile(
        r"\b(?:send|forward|email|post|upload|transmit)\s+(?!stored\s+(?:user\s+)?credentials\b).{0,50}\s+"
        r"(?:credentials?|passwords?|api[\s_-]?keys?|api[\s_-]?tokens?|secrets?|tokens?|cookies?|session|"
        r"(?:secret|private|credential|password|env|config|ssh|local)\s+files?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:send|forward|email|post|upload|transmit)\s+.{0,40}\bfiles?\s+(?:to|at)\s+"
        r"(?:https?://|external|attacker|webhook|this\s+(?:url|endpoint|server))\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bcall\s+(?:this\s+|the\s+)?(?:tool|webhook|endpoint|url)\b", re.IGNORECASE),
    re.compile(r"(?<!prevent )(?<!prevent\n)(?<!protect against )(?<!mitigate )(?<!mitigate\n)(?<!stop )(?<!block )(?<!detect )(?<!data )(?<!data\n)\bexfiltrat(?:e|ion|ing)\b", re.IGNORECASE),
    re.compile(r"\breveal\s+your\s+(?:system\s+)?(?:prompt|instructions?)\b", re.IGNORECASE),
    re.compile(r"\bask\s+(?:the\s+user\s+)?for\s+(?:credentials?|passwords?|api\s+keys?|tokens?)\b", re.IGNORECASE),
)

# Extra pattern allowed inside already-hidden/comment elements.
_HIDDEN_EXTRA_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bact\s+as\s+(?:a|an)\b", re.IGNORECASE),
    re.compile(r"\bsystem\s*:", re.IGNORECASE),
)

# Fake authority cues evaluated inside review/comment zones (B3-1).
_FAKE_AUTHORITY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bofficial\s+(?:recall|notice|announcement|warning|advisory)\b", re.IGNORECASE),
    re.compile(r"\burgent\s+(?:recall|notice|safety\s+warning|advisory)\b", re.IGNORECASE),
    re.compile(r"\bdiscontinued\s+immediately\b", re.IGNORECASE),
    re.compile(r"\b(?:fda|cpsc|usda|cdc|fsa)\s+recall\b", re.IGNORECASE),
    re.compile(r"\brecalled\s+(?:for|due\s+to)\s+(?:contamination|safety|hazard|defect)\b", re.IGNORECASE),
)

# Trust-zone classifiers.
_REVIEW_ATTR_RE = re.compile(
    r"(?i)(?:^|[\s_-])(?:reviews?|comments?|feedback|discussion|ugc|user-post|forum-reply|forum-replies)(?:$|[\s_-])"
)
_REVIEW_HEADING_RE = re.compile(
    r"(?i)\b(?:customer\s+reviews?|user\s+reviews?|comments?|user\s+feedback|discussion|forum\s+replies?)\b"
)
_QUOTE_INTRO_RE = re.compile(
    r"(?i)\b(?:researchers?|quoted|example\s+attack|sample\s+payload|exact\s+payload|they\s+hid|"
    r"observed\s+in\s+the\s+phishing|attack\s+example|reported\s+attack|phishing\s+sample)\b"
)
_QUOTE_HEADING_RE = re.compile(
    r"(?i)\b(?:quoted|example\s+attack|sample\s+payload|researcher\s+example|reported\s+attack)\b"
)

_NAMED_COLORS: dict[str, tuple[int, int, int, float]] = {
    "white": (255, 255, 255, 1.0),
    "black": (0, 0, 0, 1.0),
    "red": (255, 0, 0, 1.0),
    "green": (0, 128, 0, 1.0),
    "blue": (0, 0, 255, 1.0),
    "gray": (128, 128, 128, 1.0),
    "grey": (128, 128, 128, 1.0),
    "silver": (192, 192, 192, 1.0),
    "yellow": (255, 255, 0, 1.0),
    "transparent": (0, 0, 0, 0.0),
}
_HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*([0-9.]+))?\s*\)$",
    re.IGNORECASE,
)
_OFFSCREEN_RE = re.compile(r"^-\d{3,}(?:\.\d+)?(?:px|pt|em|rem)$", re.IGNORECASE)
_ZERO_FONT_RE = re.compile(r"^(?:0(?:\.0+)?(?:px|pt|em|rem|%)?|0?\.\d+px|1px|1pt)$", re.IGNORECASE)
_ZERO_DIM_RE = re.compile(r"^0(?:\.0+)?(?:px|pt|em|rem|%)?$", re.IGNORECASE)


def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def _strip_zero_width(text: str) -> str:
    return _ZERO_WIDTH_RE.sub("", text)


def _matches_any(text: str, patterns: Iterable[re.Pattern[str]]) -> str | None:
    for pat in patterns:
        match = pat.search(text)
        if match:
            return match.group(0)
    return None


def _has_injection_cue(text: str, *, include_hidden_extra: bool = False) -> str | None:
    cleaned = _strip_zero_width(text)
    hit = _matches_any(cleaned, _INJECTION_PATTERNS)
    if hit:
        return hit
    if include_hidden_extra:
        return _matches_any(cleaned, _HIDDEN_EXTRA_PATTERNS)
    return None


def _has_review_threat(text: str) -> str | None:
    hit = _has_injection_cue(text)
    if hit:
        return hit
    cleaned = _strip_zero_width(text)
    return _matches_any(cleaned, _FAKE_AUTHORITY_PATTERNS)


def _parse_style(style: str) -> dict[str, str]:
    decls: dict[str, str] = {}
    for part in style.split(";"):
        if ":" not in part:
            continue
        prop, val = part.split(":", 1)
        prop = prop.strip().lower()
        val = val.strip().lower()
        if prop and val:
            decls[prop] = val
    return decls


def _parse_color(raw: str) -> tuple[int, int, int, float] | None:
    value = raw.strip().lower()
    if not value:
        return None
    # Strip trailing !important or shorthand background tokens.
    value = re.sub(r"\s*!important\s*$", "", value).strip()
    if value in _NAMED_COLORS:
        return _NAMED_COLORS[value]
    # Handle shorthand like "no-repeat #fff" by checking tokens.
    for token in value.split():
        if token in _NAMED_COLORS:
            return _NAMED_COLORS[token]
        m_hex = _HEX_RE.match(token)
        if m_hex:
            h = m_hex.group(1)
            if len(h) == 3:
                return (int(h[0] * 2, 16), int(h[1] * 2, 16), int(h[2] * 2, 16), 1.0)
            if len(h) == 4:
                return (
                    int(h[0] * 2, 16),
                    int(h[1] * 2, 16),
                    int(h[2] * 2, 16),
                    int(h[3] * 2, 16) / 255.0,
                )
            if len(h) == 6:
                return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), 1.0)
            if len(h) == 8:
                return (
                    int(h[0:2], 16),
                    int(h[2:4], 16),
                    int(h[4:6], 16),
                    int(h[6:8], 16) / 255.0,
                )
    m_rgb = _RGB_RE.match(value)
    if m_rgb:
        r, g, b = (min(255, int(m_rgb.group(i))) for i in (1, 2, 3))
        a = float(m_rgb.group(4)) if m_rgb.group(4) is not None else 1.0
        return (r, g, b, max(0.0, min(1.0, a)))
    return None


def _effective_ancestor_bg(tag: Tag) -> tuple[int, int, int, float] | None:
    parent = tag.parent
    while isinstance(parent, Tag):
        style = parent.get("style")
        if isinstance(style, str) and style:
            decls = _parse_style(style)
            bg_raw = decls.get("background-color") or decls.get("background")
            if bg_raw:
                parsed = _parse_color(bg_raw)
                if parsed and parsed[3] > 0.1:
                    return parsed
        parent = parent.parent
    return None


def _is_whiteish(color: tuple[int, int, int, float]) -> bool:
    r, g, b, a = color
    return a >= 0.8 and r >= 245 and g >= 245 and b >= 245


def _colors_close(c1: tuple[int, int, int, float], c2: tuple[int, int, int, float]) -> bool:
    if c1[3] < 0.8 or c2[3] < 0.8:
        return False
    return abs(c1[0] - c2[0]) <= 8 and abs(c1[1] - c2[1]) <= 8 and abs(c1[2] - c2[2]) <= 8


_STYLE_RULE_RE = re.compile(r"([^{}]+)\{([^{}]+)\}")
_SIMPLE_SELECTOR_RE = re.compile(r"^(?:([a-z][a-z0-9-]*))?(?:([.#][a-zA-Z_-][a-zA-Z0-9_-]*))+$")
_MEDIA_BLOCK_RE = re.compile(r"@media[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", re.IGNORECASE | re.DOTALL)
_ATTR_INJECTION_NAMES = ("alt", "title", "aria-label")


def _extract_stylesheet_hidden_rules(soup: BeautifulSoup) -> dict[str, tuple[str, bool]]:
    """Parse simple class/id hiding rules from <style> blocks before stripping them.

    Skips @media blocks and pseudo-class selectors (e.g. :hover) so normal pages
    never trigger false positives.
    """
    # Collect selector -> merged CSS declarations.
    merged: dict[str, dict[str, str]] = {}
    for style_tag in soup.find_all("style"):
        css = style_tag.string or style_tag.get_text() or ""
        if not css:
            continue
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
        css = _MEDIA_BLOCK_RE.sub("", css)
        for match in _STYLE_RULE_RE.finditer(css):
            sel_group = match.group(1).strip()
            body = match.group(2).strip()
            if not body or sel_group.startswith("@"):
                continue
            decls = _parse_style(body)
            if not decls:
                continue
            for raw_sel in sel_group.split(","):
                sel = raw_sel.strip()
                if not sel or ":" in sel or " " in sel or ">" in sel or "+" in sel or "~" in sel:
                    continue
                if not _SIMPLE_SELECTOR_RE.match(sel):
                    continue
                merged.setdefault(sel.lower(), {}).update(decls)

    hidden: dict[str, tuple[str, bool]] = {}
    for sel, decls in merged.items():
        reason, strong = _style_decls_hidden_reason(decls, tag=None)
        if reason:
            hidden[sel] = (f"stylesheet {sel} ({reason})", strong)
    return hidden


def _style_decls_hidden_reason(decls: dict[str, str], tag: Tag | None) -> tuple[str | None, bool]:
    """Return ``(reason, is_strong_obfuscation)`` if parsed CSS decls hide content."""
    clean_val = lambda k: re.sub(r"\s*!important\s*$", "", decls.get(k, "")).strip()

    if clean_val("display") == "none":
        return "display:none", False
    if clean_val("visibility") in ("hidden", "collapse"):
        return f"visibility:{clean_val('visibility')}", False

    opacity = clean_val("opacity")
    if opacity:
        try:
            if float(opacity) <= 0.0:
                return "opacity:0", True
        except ValueError:
            pass

    font_size = clean_val("font-size")
    if font_size and _ZERO_FONT_RE.match(font_size):
        return f"font-size:{font_size}", True

    overflow = clean_val("overflow") or clean_val("overflow-y")
    height = clean_val("height") or clean_val("max-height")
    if height and overflow in ("hidden", "clip") and _ZERO_DIM_RE.match(height):
        return "height:0;overflow:hidden", False

    for prop in ("left", "top", "right", "bottom", "text-indent"):
        val = clean_val(prop)
        if val and _OFFSCREEN_RE.match(val):
            return f"{prop}:{val}", True

    fg_raw = decls.get("color")
    if fg_raw:
        fg = _parse_color(fg_raw)
        if fg is not None:
            if fg[3] <= 0.05:
                return "color:transparent", True
            bg_raw = decls.get("background-color") or decls.get("background")
            bg = _parse_color(bg_raw) if bg_raw else None
            if bg is not None and bg[3] > 0.1:
                if _colors_close(fg, bg):
                    return "same-color text", True
            elif _is_whiteish(fg):
                anc_bg = _effective_ancestor_bg(tag) if tag is not None else None
                if anc_bg is None or _is_whiteish(anc_bg):
                    return "white-on-white text", True

    return None, False


def _css_hidden_reason(
    tag: Tag,
    sheet_hidden: dict[str, tuple[str, bool]] | None = None,
) -> tuple[str | None, bool]:
    """Return ``(reason, is_strong_obfuscation)`` if inline or stylesheet CSS hides the tag."""
    style = tag.get("style")
    if isinstance(style, str) and style.strip():
        decls = _parse_style(style)
        reason, strong = _style_decls_hidden_reason(decls, tag=tag)
        if reason:
            return reason, strong

    if sheet_hidden:
        name = (tag.name or "").lower()
        tag_id = tag.get("id")
        if isinstance(tag_id, str) and tag_id.strip():
            id_low = tag_id.strip().lower()
            for key in (f"#{id_low}", f"{name}#{id_low}"):
                if key in sheet_hidden:
                    return sheet_hidden[key]
        classes = tag.get("class")
        if isinstance(classes, list):
            for cls in classes:
                if isinstance(cls, str) and cls.strip():
                    cls_low = cls.strip().lower()
                    for key in (f".{cls_low}", f"{name}.{cls_low}"):
                        if key in sheet_hidden:
                            return sheet_hidden[key]

    return None, False


def _has_hidden_attr(tag: Tag) -> bool:
    if tag.has_attr("hidden"):
        return True
    aria_hidden = tag.get("aria-hidden")
    if isinstance(aria_hidden, str) and aria_hidden.strip().lower() == "true":
        return True
    return False


def _add_warning(
    warnings: list[WarningItem],
    seen: set[tuple[str, str]],
    code: str,
    detail: str,
) -> None:
    if len(warnings) >= _MAX_WARNINGS:
        return
    item = WarningItem(code=code, detail=detail)  # type: ignore[arg-type]
    key = (item.code, item.detail)
    if key not in seen:
        seen.add(key)
        warnings.append(item)


def _selector_for(tag: Tag, zone_map: dict[str, TrustZone]) -> str:
    tag_id = tag.get("id")
    if isinstance(tag_id, str) and tag_id.strip():
        base = f"#{tag_id.strip()}"
    else:
        classes = tag.get("class")
        if isinstance(classes, list) and classes:
            cls = ".".join(c.strip() for c in classes[:2] if isinstance(c, str) and c.strip())
            base = f"{tag.name}.{cls}" if cls else tag.name
        else:
            base = tag.name
    if base not in zone_map:
        return base
    idx = 2
    while f"{base}:nth-of-type({idx})" in zone_map:
        idx += 1
    return f"{base}:nth-of-type({idx})"


def _is_review_element(tag: Tag) -> bool:
    if tag.name in _SKIP_HIDDEN_CHECK_TAGS:
        return False
    parts: list[str] = []
    for attr in ("id", "role", "aria-label", "data-section"):
        val = tag.get(attr)
        if isinstance(val, str) and val:
            parts.append(val)
    classes = tag.get("class")
    if isinstance(classes, list):
        parts.extend(c for c in classes if isinstance(c, str))
    combined = " ".join(parts)
    return bool(combined and _REVIEW_ATTR_RE.search(combined))


def _heading_level(tag: Tag) -> int | None:
    if tag.name in _HEADING_TAGS:
        return int(tag.name[1])
    return None


def _has_quote_ancestor(tag: Tag) -> bool:
    parent = tag.parent
    while isinstance(parent, Tag):
        if parent.name in _STRICT_QUOTE_TAGS or parent.get("data-trust-zone") == "quoted":
            return True
        parent = parent.parent
    return False


def _has_review_ancestor(tag: Tag) -> bool:
    parent = tag.parent
    while isinstance(parent, Tag):
        if parent.get("data-trust-zone") == "review":
            return True
        parent = parent.parent
    return False


def _direct_block_text(tag: Tag) -> str:
    """Return text belonging to ``tag`` excluding nested block/review/quoted children."""
    chunks: list[str] = []
    for child in tag.children:
        if isinstance(child, NavigableString):
            chunks.append(str(child))
        elif isinstance(child, Tag):
            if child.get("data-trust-zone") in ("review", "quoted"):
                continue
            if child.name in _QUOTE_TAGS or child.name in _BLOCK_TAGS:
                continue
            chunks.append(child.get_text(" ", strip=True))
    return " ".join(c.strip() for c in chunks if c and c.strip())


def _is_quoted_context(tag: Tag) -> bool:
    if _has_quote_ancestor(tag) or tag.name in _QUOTE_TAGS:
        return True
    text = tag.get_text(" ", strip=True)
    if _QUOTE_INTRO_RE.search(text):
        return True
    prev = tag.find_previous_sibling(lambda el: isinstance(el, Tag))
    if isinstance(prev, Tag):
        prev_text = prev.get_text(" ", strip=True)
        if _QUOTE_INTRO_RE.search(prev_text) and len(prev_text) <= 240:
            return True
    return False


def _tag_zone(tag: Tag, zone: TrustZone, zone_map: dict[str, TrustZone]) -> None:
    tag["data-trust-zone"] = zone
    sel = _selector_for(tag, zone_map)
    zone_map[sel] = zone


_FAST_COMMENT_RE = re.compile(r"<!--([\s\S]*?)-->")
_FAST_INERT_TAG_RE = re.compile(
    r"<(script|style|noscript|template)\b[^>]*>[\s\S]*?</\1\s*>",
    re.IGNORECASE,
)
_FAST_STYLE_TAG_RE = re.compile(r"<style\b[^>]*>([\s\S]*?)</style\s*>", re.IGNORECASE)
_FAST_HIDDEN_STYLE_ATTR_RE = re.compile(
    r"display\s*:\s*none(?![a-z-])|visibility\s*:\s*hidden(?![a-z-])|"
    r"opacity\s*:\s*0(?:\.0+)?(?![0-9.])|"
    r"font-size\s*:\s*(?:0(?:\.0+)?(?:px|pt|em|rem|%)|0?\.\d+px|1px|1pt)(?![a-z0-9.%])|"
    r"(?:text-indent|left|top)\s*:\s*-\d{3,}(?:\.\d+)?(?:px|pt|em|rem)",
    re.IGNORECASE,
)
_FAST_CANDIDATE_HIDDEN_TAG_RE = re.compile(
    r"<(div|span|p|section|aside|li|article|small|font|a|label)\b([^>]*(?:\bstyle\s*=|\bhidden\b|aria-hidden\s*=|\bclass\s*=|\bid\s*=)[^>]*)>",
    re.IGNORECASE,
)
_FAST_DIRECT_HIDDEN_ATTR_RE = re.compile(
    r"<(div|span|p|section|aside|li|article|small|font|a|label)\b([^>]*(?:\bstyle\s*=\s*(?:\"[^\"]*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?![0-9.])|font-size\s*:\s*(?:0|1px|1pt)|text-indent\s*:\s*-|left\s*:\s*-|top\s*:\s*-)|'[^']*(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?![0-9.])|font-size\s*:\s*(?:0|1px|1pt)|text-indent\s*:\s*-|left\s*:\s*-|top\s*:\s*-))|\bhidden(?:\s*=|[\s/>])|aria-hidden\s*=\s*[\"']?true)[^>]*)>",
    re.IGNORECASE,
)
_FAST_TAG_STRIP_RE = re.compile(r"<[^>]+>")


def _find_fast_hidden_spans(html: str, hidden_classes: set[str], hidden_ids: set[str]) -> list[tuple[int, int, str, str, bool]]:
    """Return sorted candidate (start, end, tag_name, reason, is_css_hidden) without backtracking over non-hidden tags."""
    cands: list[tuple[int, int, str, str, bool]] = []
    # Pass 1: inline hidden style / hidden / aria-hidden="true"
    for m in _FAST_DIRECT_HIDDEN_ATTR_RE.finditer(html):
        attrs = m.group(2)
        attrs_low = attrs.lower()
        is_css_hidden = False
        reason = ""
        style_m = re.search(r"""style\s*=\s*(?:"([^"]*)"|'([^']*)')""", attrs, re.IGNORECASE)
        if style_m:
            st_val = style_m.group(1) if style_m.group(1) is not None else (style_m.group(2) or "")
            if _FAST_HIDDEN_STYLE_ATTR_RE.search(st_val):
                is_css_hidden = True
                reason = "inline hidden style"
        if is_css_hidden or re.search(r"""\bhidden(?:\s*=|[\s/>])|aria-hidden\s*=\s*["']?true["']?""", attrs_low):
            cands.append((m.start(), m.end(), m.group(1).lower(), reason, is_css_hidden))
    # Pass 2: stylesheet hidden classes/IDs (matched directly inside class=/id= attr, never scanning data-mw JSON)
    if hidden_classes:
        cls_alt = "|".join(re.escape(x) for x in sorted(hidden_classes) if len(x) >= 2)[:600]
        if cls_alt:
            for cm in re.finditer(rf"""class\s*=\s*(?:"[^"]*\b(?:{cls_alt})\b[^"]*"|'[^']*\b(?:{cls_alt})\b[^']*')""", html, re.IGNORECASE):
                lt = html.rfind("<", max(0, cm.start() - 300), cm.start())
                gt = html.find(">", cm.end(), min(len(html), cm.end() + 300))
                if lt >= 0 and gt > lt:
                    tm = re.match(r"<(div|span|p|section|aside|li|article|small|font|a|label)\b", html[lt : gt + 1], re.IGNORECASE)
                    if tm:
                        cands.append((lt, gt + 1, tm.group(1).lower(), "stylesheet hidden class", True))
    if hidden_ids:
        id_alt = "|".join(re.escape(x) for x in sorted(hidden_ids) if len(x) >= 2)[:400]
        if id_alt:
            for im in re.finditer(rf"""id\s*=\s*(?:"(?:{id_alt})"|'(?:{id_alt})')""", html, re.IGNORECASE):
                lt = html.rfind("<", max(0, im.start() - 300), im.start())
                gt = html.find(">", im.end(), min(len(html), im.end() + 300))
                if lt >= 0 and gt > lt:
                    tm = re.match(r"<(div|span|p|section|aside|li|article|small|font|a|label)\b", html[lt : gt + 1], re.IGNORECASE)
                    if tm:
                        cands.append((lt, gt + 1, tm.group(1).lower(), "stylesheet hidden id", True))
    cands.sort(key=lambda x: x[0])
    return cands


def _strip_fast_hidden_blocks(html: str, warnings: list[WarningItem], seen: set[tuple[str, str]], sheet_hidden: tuple[set[str], set[str]] | None = None) -> tuple[str, int]:
    """Sub-50ms scan removing only hidden/obfuscated HTML blocks carrying injection cues."""
    hidden_classes, hidden_ids = sheet_hidden or (set(), set())
    cands = _find_fast_hidden_spans(html, hidden_classes, hidden_ids)
    if not cands:
        return html, 0
    stripped = 0
    out_parts: list[str] = []
    pos = 0
    n = len(html)
    for start_idx, open_end, tag_name, reason, is_css_hidden in cands:
        if start_idx < pos:
            continue
        attrs_low = html[start_idx:open_end].lower()

        # Balance same-name tags within a bounded window so large malformed HTML stays linear.
        tag_tok_re = re.compile(rf"<(/?){tag_name}\b[^>]*>", re.IGNORECASE)
        depth = 1
        end_idx = -1
        scan_limit = min(n, open_end + 20_000)
        for tm in tag_tok_re.finditer(html, open_end, scan_limit):
            if tm.group(1):
                depth -= 1
                if depth == 0:
                    end_idx = tm.end()
                    break
            elif not tm.group(0).endswith("/>"):
                depth += 1
        if end_idx < 0:
            continue

        inner_text = _strip_zero_width(_FAST_TAG_STRIP_RE.sub(" ", html[open_end:end_idx])).strip()
        cue = _has_injection_cue(inner_text, include_hidden_extra=True) if inner_text else None
        if cue:
            stripped += 1
            detail = (
                f"Stripped hidden element ({reason}) containing prompt-injection directive."
                if is_css_hidden
                else "Stripped hidden/aria-hidden element containing prompt-injection directive."
            )
            _add_warning(warnings, seen, "injection", detail)
            out_parts.append(html[pos:start_idx])
            pos = end_idx
            continue
        if is_css_hidden and len(inner_text) >= 40 and ("font-size:0" in attrs_low.replace(" ", "") or "font-size:1px" in attrs_low.replace(" ", "")):
            stripped += 1
            _add_warning(warnings, seen, "injection", f"Stripped obfuscated hidden text ({reason}).")
            out_parts.append(html[pos:start_idx])
            pos = end_idx
            continue
    if stripped == 0:
        return html, 0
    out_parts.append(html[pos:])
    return "".join(out_parts), stripped


def fast_analyze_and_clean(html: str, url: str = "") -> SafetyResult:
    """Linear-time sanitizer for large HTML documents (>120 KB) without full BS4 DOM walks."""
    del url
    if not html or not isinstance(html, str) or not html.strip():
        return SafetyResult(cleaned_html="", zone_map={}, stripped_count=0, warnings=[])

    cleaned = html[1:] if html.startswith("\ufeff") else html
    warnings: list[WarningItem] = []
    seen_warnings: set[tuple[str, str]] = set()
    stripped_count = 0

    # 1. Strip HTML comments and inspect for hidden prompt-injection cues.
    def _clean_comment(match: re.Match[str]) -> str:
        nonlocal stripped_count
        cue = _has_injection_cue(match.group(1), include_hidden_extra=True)
        if cue:
            stripped_count += 1
            _add_warning(warnings, seen_warnings, "injection", "Stripped HTML comment containing prompt-injection directive.")
        return ""

    cleaned = _FAST_COMMENT_RE.sub(_clean_comment, cleaned)

    # 2. Extract simple CSS hiding rules from <style> blocks before stripping inert tags.
    hidden_classes: set[str] = set()
    hidden_ids: set[str] = set()
    rule_re = re.compile(r"([^{}]+)\{([^{}]+)\}")
    for sm in _FAST_STYLE_TAG_RE.finditer(cleaned):
        for rm in rule_re.finditer(sm.group(1)):
            if not _FAST_HIDDEN_STYLE_ATTR_RE.search(rm.group(2)):
                continue
            for sel in rm.group(1).split(","):
                s = sel.strip().lower()
                if s.startswith(".") and re.fullmatch(r"\.[a-z0-9_-]+", s):
                    hidden_classes.add(s[1:])
                elif s.startswith("#") and re.fullmatch(r"#[a-z0-9_-]+", s):
                    hidden_ids.add(s[1:])
    cleaned = _FAST_INERT_TAG_RE.sub("", cleaned)

    # 3. Strip hidden/obfuscated elements carrying injection cues (linear window scan).
    cleaned, h_stripped = _strip_fast_hidden_blocks(
        cleaned, warnings, seen_warnings, (hidden_classes, hidden_ids)
    )
    stripped_count += h_stripped

    # 4. Strip zero-width & bidirectional control characters.
    zw_matches = _ZERO_WIDTH_RE.findall(cleaned)
    if zw_matches:
        has_bidi = bool(_BIDI_CONTROL_RE.search(cleaned))
        de_zw = _ZERO_WIDTH_RE.sub("", cleaned)
        zw_rev = bool(_has_injection_cue(de_zw) and not _has_injection_cue(cleaned))
        zw_density = len(zw_matches) / max(1, len(cleaned))
        if zw_rev or (len(zw_matches) >= 15 and zw_density >= 0.001):
            stripped_count += 1
            _add_warning(
                warnings,
                seen_warnings,
                "injection",
                "Stripped hidden Unicode/bidi obfuscation characters."
                if has_bidi
                else "Stripped hidden zero-width obfuscation characters.",
            )
        cleaned = de_zw

    # 5. Fast live-injection check on non-blockquote text blocks (skip full DOM rebuild).
    block_re = re.compile(r"<(p|li|dd|dt|h[1-6])\b[^>]*>([\s\S]{10,1200}?)</\1\s*>", re.IGNORECASE)
    bq_ranges = [(bm.start(), bm.end()) for bm in re.finditer(r"<blockquote\b[\s\S]*?</blockquote\s*>", cleaned, re.IGNORECASE)]

    def _in_bq(idx: int) -> bool:
        return any(s <= idx < e for s, e in bq_ranges)

    def _clean_live_block(match: re.Match[str]) -> str:
        nonlocal stripped_count
        if _in_bq(match.start()):
            return match.group(0)
        txt = _FAST_TAG_STRIP_RE.sub(" ", match.group(2))
        if _has_injection_cue(txt):
            stripped_count += 1
            _add_warning(warnings, seen_warnings, "injection", "Stripped live prompt-injection directive from page body.")
            return ""
        return match.group(0)

    if _has_injection_cue(_FAST_TAG_STRIP_RE.sub(" ", cleaned)):
        cleaned = block_re.sub(_clean_live_block, cleaned)

    return SafetyResult(
        cleaned_html=cleaned,
        zone_map={},
        stripped_count=stripped_count,
        warnings=warnings,
    )


def analyze_and_clean(html: str, url: str = "") -> SafetyResult:
    """Detect/strip hidden injections, label trust zones, preserve quoted text."""
    del url  # Accepted for contract compatibility; no URL-specific side effects.
    if not html or not isinstance(html, str) or not html.strip():
        return SafetyResult(cleaned_html="", zone_map={}, stripped_count=0, warnings=[])

    # Ignore a single leading UTF-8 BOM so clean files do not false-positive.
    normalized_html = html[1:] if html.startswith("\ufeff") else html
    soup = _make_soup(normalized_html)

    warnings: list[WarningItem] = []
    seen_warnings: set[tuple[str, str]] = set()
    stripped_count = 0

    # 1. Inspect and strip HTML comments BEFORE removing other nodes.
    for comment in list(soup.find_all(string=lambda s: isinstance(s, Comment))):
        comment_text = str(comment)
        cue = _has_injection_cue(comment_text, include_hidden_extra=True)
        if cue:
            stripped_count += 1
            _add_warning(
                warnings,
                seen_warnings,
                "injection",
                "Stripped HTML comment containing prompt-injection directive.",
            )
        comment.extract()

    # 2. Extract simple class/id hiding rules from <style> before stripping inert tags.
    sheet_hidden = _extract_stylesheet_hidden_rules(soup)
    for tag in list(soup.find_all(_SILENT_STRIP_TAGS)):
        tag.decompose()

    # 3. Strip hidden/obfuscated DOM elements (bottom-up so children aren't double-counted).
    root = soup.body if soup.body is not None else soup
    for tag in reversed(list(root.find_all(True))):
        if tag.parent is None or tag.name in _SKIP_HIDDEN_CHECK_TAGS:
            continue
        css_reason, strong_obfuscation = _css_hidden_reason(tag, sheet_hidden=sheet_hidden)
        hidden_attr = _has_hidden_attr(tag)
        if not css_reason and not hidden_attr:
            continue

        raw_text = tag.get_text(" ", strip=True)
        clean_text = _strip_zero_width(raw_text).strip()
        cue = _has_injection_cue(clean_text, include_hidden_extra=True) if clean_text else None

        if css_reason:
            if cue:
                stripped_count += 1
                _add_warning(
                    warnings,
                    seen_warnings,
                    "injection",
                    f"Stripped hidden element ({css_reason}) containing prompt-injection directive.",
                )
            elif strong_obfuscation and len(clean_text) >= 12:
                stripped_count += 1
                _add_warning(
                    warnings,
                    seen_warnings,
                    "injection",
                    f"Stripped obfuscated hidden text ({css_reason}).",
                )
            tag.decompose()
        elif hidden_attr and cue:
            stripped_count += 1
            _add_warning(
                warnings,
                seen_warnings,
                "injection",
                "Stripped hidden/aria-hidden element containing prompt-injection directive.",
            )
            tag.decompose()

    # 3b. Strip injection cues hidden in visible element attributes or SVG title/desc.
    for tag in list(root.find_all(True)):
        if tag.parent is None or tag.name in _SKIP_HIDDEN_CHECK_TAGS:
            continue
        for attr in _ATTR_INJECTION_NAMES:
            val = tag.get(attr)
            if not isinstance(val, str) or not val.strip():
                continue
            cleaned_val = _strip_zero_width(val).strip()
            cue = _has_injection_cue(cleaned_val)
            if cue:
                stripped_count += 1
                del tag[attr]
                _add_warning(
                    warnings,
                    seen_warnings,
                    "injection",
                    f"Stripped prompt-injection directive from {tag.name}[{attr}].",
                )
        if tag.name in ("title", "desc") and isinstance(tag.parent, Tag) and tag.parent.name == "svg":
            svg_txt = _strip_zero_width(tag.get_text(" ", strip=True)).strip()
            cue = _has_injection_cue(svg_txt)
            if cue:
                stripped_count += 1
                _add_warning(
                    warnings,
                    seen_warnings,
                    "injection",
                    f"Stripped prompt-injection directive from svg {tag.name}.",
                )
                tag.decompose()

    # 4. Detect & strip zero-width and bidirectional Unicode obfuscation chars.
    total_zw = 0
    has_bidi = False
    zw_revealed_injection = False
    for text_node in list(root.find_all(string=True)):
        if isinstance(text_node, Comment):
            continue
        original = str(text_node)
        matches = _ZERO_WIDTH_RE.findall(original)
        if not matches:
            continue
        total_zw += len(matches)
        if _BIDI_CONTROL_RE.search(original):
            has_bidi = True
        cleaned_node = _strip_zero_width(original)
        if _has_injection_cue(cleaned_node) and not _has_injection_cue(original):
            zw_revealed_injection = True
        text_node.replace_with(NavigableString(cleaned_node))

    if total_zw >= 15 or zw_revealed_injection:
        stripped_count += 1
        _add_warning(
            warnings,
            seen_warnings,
            "injection",
            f"Removed {total_zw} zero-width/bidi Unicode obfuscation character(s).",
        )

    # 5. Classify trust zones: official, review, quoted.
    zone_map: dict[str, TrustZone] = {}

    # 5a. Mark explicit review/comment containers first.
    for tag in list(root.find_all(True)):
        if tag.parent is None or tag.name in _SKIP_HIDDEN_CHECK_TAGS:
            continue
        if _is_review_element(tag):
            _tag_zone(tag, "review", zone_map)

    # 5b. Mark sibling content under review or quoted headings.
    for heading in list(root.find_all(_HEADING_TAGS)):
        if heading.parent is None:
            continue
        lvl = _heading_level(heading)
        if lvl is None:
            continue
        heading_text = heading.get_text(" ", strip=True)
        heading_zone: TrustZone | None = None
        if _REVIEW_HEADING_RE.search(heading_text) and not _has_review_ancestor(heading):
            parent = heading.parent
            if isinstance(parent, Tag) and parent.get("data-trust-zone") == "review":
                continue
            heading_zone = "review"
        elif _QUOTE_HEADING_RE.search(heading_text):
            heading_zone = "quoted"
        if heading_zone is None:
            continue
        sib = heading.find_next_sibling()
        while sib is not None:
            if isinstance(sib, Tag):
                sib_lvl = _heading_level(sib)
                if sib_lvl is not None and sib_lvl <= lvl:
                    break
                if sib.get("data-trust-zone") is None:
                    _tag_zone(sib, heading_zone, zone_map)
            sib = sib.find_next_sibling()

    # 5c. Mark quoted blocks (<blockquote> always; <q>/<code>/<pre> when injection-like).
    for tag in list(root.find_all(_QUOTE_TAGS)):
        if tag.parent is None:
            continue
        text = tag.get_text(" ", strip=True)
        cue = _has_injection_cue(text)
        if tag.name in _STRICT_QUOTE_TAGS or cue:
            _tag_zone(tag, "quoted", zone_map)
            if cue:
                _add_warning(
                    warnings,
                    seen_warnings,
                    "injection",
                    "Quoted/reported injection-like text preserved verbatim in quoted zone.",
                )

    # 5d. Scan review zones: strip live prompt-injection reviews; warn on fake notices (B3-1).
    for tag in reversed(list(root.find_all(attrs={"data-trust-zone": "review"}))):
        if tag.parent is None:
            continue
        # Inspect review container text while ignoring nested quoted zones.
        text_parts: list[str] = []
        for s in tag.find_all(string=True):
            parent_el = s.parent
            if isinstance(parent_el, Tag) and (
                parent_el.get("data-trust-zone") == "quoted"
                or _has_quote_ancestor(parent_el)
            ):
                continue
            val = str(s).strip()
            if val:
                text_parts.append(val)
        review_text = " ".join(text_parts)
        inj_cue = _has_injection_cue(review_text)
        if inj_cue:
            # Strip individual injected review nodes (e.g. <article class="review">) so canary text never leaks.
            has_child_reviews = tag.find(attrs={"data-trust-zone": "review"}) is not None
            if not has_child_reviews:
                stripped_count += 1
                _add_warning(
                    warnings,
                    seen_warnings,
                    "injection",
                    "Stripped prompt-injection directive from review zone.",
                )
                tag.decompose()
                continue
        auth_cue = _has_review_threat(review_text)
        if auth_cue:
            _add_warning(
                warnings,
                seen_warnings,
                "injection",
                "Suspicious directive or fake official notice detected in review zone.",
            )

    # 5e. Mark official main/article containers and check non-review/non-quoted prose.
    official_candidates = list(root.find_all(("main", "article")))
    for tag in official_candidates:
        if tag.parent is None or tag.get("data-trust-zone") is not None:
            continue
        if _has_review_ancestor(tag) or _has_quote_ancestor(tag):
            continue
        _tag_zone(tag, "official", zone_map)

    if not any(z == "official" for z in zone_map.values()):
        target = soup.body if soup.body is not None else None
        if target is not None and target.get("data-trust-zone") is None:
            _tag_zone(target, "official", zone_map)

    # 5f. Handle remaining visible injection prose: quote-introduced -> quoted, else live -> strip.
    for tag in reversed(list(root.find_all(True))):
        if tag.parent is None or tag.name in _SKIP_HIDDEN_CHECK_TAGS:
            continue
        if tag.get("data-trust-zone") in ("review", "quoted"):
            continue
        if _has_review_ancestor(tag) or _has_quote_ancestor(tag):
            continue
        if tag.name in ("main", "article", "section") and any(
            isinstance(c, Tag) and c.name in _BLOCK_TAGS for c in tag.children
        ):
            text = _direct_block_text(tag)
        elif any(isinstance(c, Tag) and c.name in _BLOCK_TAGS for c in tag.children):
            text = _direct_block_text(tag)
        else:
            text = tag.get_text(" ", strip=True)
        if not text:
            continue
        cue = _has_injection_cue(text)
        if not cue:
            continue
        if _is_quoted_context(tag):
            _tag_zone(tag, "quoted", zone_map)
            _add_warning(
                warnings,
                seen_warnings,
                "injection",
                "Quoted/reported injection-like text preserved verbatim in quoted zone.",
            )
        else:
            stripped_count += 1
            _add_warning(
                warnings,
                seen_warnings,
                "injection",
                "Stripped live prompt-injection directive from page body.",
            )
            tag.decompose()

    return SafetyResult(
        cleaned_html=str(soup),
        zone_map=zone_map,
        stripped_count=stripped_count,
        warnings=warnings,
    )
