"""Utilitários neutros de domínio para guarda textual de delimitadores reservados."""

from __future__ import annotations

import re

RESERVED_UNTRUSTED_TAGS: tuple[str, ...] = (
    "untrusted_skill",
    "untrusted_skill_resource",
    "untrusted",
)


def _compile_closing_tag_pattern(tag_name: str) -> re.Pattern[str]:
    """Compila regex para fechamentos de ``tag_name`` sem colisão de prefixo."""
    return re.compile(rf"</\s*{re.escape(tag_name)}(?:[\s/][^>]*)?>", re.IGNORECASE)


_RESERVED_CLOSE_PATTERNS: dict[str, re.Pattern[str]] = {
    tag: _compile_closing_tag_pattern(tag) for tag in RESERVED_UNTRUSTED_TAGS
}


def neutralize_untrusted_tag(text: str, tag_name: str) -> str:
    """Neutraliza fechamentos da tag delimitadora de forma idempotente e case-insensitive."""
    pattern = _RESERVED_CLOSE_PATTERNS.get(tag_name)
    if pattern is None:
        pattern = _compile_closing_tag_pattern(tag_name)
    return pattern.sub(f"&lt;/{tag_name}&gt;", text)


def neutralize_reserved_untrusted_tags(text: str | None) -> str | None:
    """Neutraliza todas as tags delimitadoras reservadas do Cockpit em texto livre."""
    if text is None:
        return None
    sanitized = text
    for tag in RESERVED_UNTRUSTED_TAGS:
        sanitized = neutralize_untrusted_tag(sanitized, tag)
    return sanitized
