"""Guardrails de segurança (detecção de segredos) e canonicalização SHA-256."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote


@dataclass(frozen=True)
class SecretFinding:
    """Representa um possível segredo detectado sem jamais expor o valor real."""

    rule_name: str
    field_path: str


_ANSI_CSI_RE = re.compile(r"(?:\x1b|\\u001[bB]|\\x1[bB])\[[0-9;?]*[A-Za-z]")
_TOKEN_BOUNDARY = (
    r"(?:(?:\x1b|\\u001[bB]|\\x1[bB])\[[0-9;?]*[A-Za-z]|\\[nrt]|(?<=[^A-Za-z0-9])|^)"
)
_TOKEN_PREFIX = rf"(?P<prefix>{_TOKEN_BOUNDARY})"
_SENSITIVE_KEY_PATTERN = (
    r"(?:api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|"
    r"refresh[_-]?token|client[_-]?secret|password|passwd)"
)
_SENSITIVE_KEY_RE = re.compile(_SENSITIVE_KEY_PATTERN, re.IGNORECASE)
_TEMPLATE_PLACEHOLDER_RE = re.compile(
    r"^(?:<[A-Za-z_][A-Za-z0-9_.-]*>|\$\{[A-Za-z_][A-Za-z0-9_.-]*\}|\{\{[A-Za-z_][A-Za-z0-9_.-]*\}\})$"
)
_KNOWN_SAFE_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "default_passwd",
        "default_password",
        "placeholder_token",
        "your_api_key_here",
        "your_secret_here",
        "changeme_please",
    }
)


def _strip_wrapping_quotes(raw: str) -> str:
    """Remove aspas externas simples, duplas ou escapadas de um valor capturado."""
    for delim in ('\\"', "\\'", '"', "'"):
        if raw.startswith(delim) and raw.endswith(delim) and len(raw) >= 2 * len(delim):
            return raw[len(delim) : -len(delim)]
    return raw


def _is_known_placeholder(value: str) -> bool:
    """Política conservadora restrita a templates simbólicos e placeholders explícitos."""
    cleaned = _strip_wrapping_quotes(value.strip())
    if not cleaned:
        return True
    if cleaned.lower() in _KNOWN_SAFE_PLACEHOLDERS:
        return True
    return bool(_TEMPLATE_PLACEHOLDER_RE.fullmatch(cleaned))

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_api_key", re.compile(rf"{_TOKEN_PREFIX}sk-[A-Za-z0-9_-]{{20,}}(?![A-Za-z0-9_-])")),
    ("groq_api_key", re.compile(rf"{_TOKEN_PREFIX}gsk_[A-Za-z0-9_-]{{20,}}(?![A-Za-z0-9_-])")),
    ("google_api_key", re.compile(rf"{_TOKEN_PREFIX}AIza[0-9A-Za-z_-]{{35}}(?![A-Za-z0-9_-])")),
    (
        "github_pat",
        re.compile(rf"{_TOKEN_PREFIX}(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{{30,}}(?![A-Za-z0-9])"),
    ),
    ("aws_access_key", re.compile(rf"{_TOKEN_PREFIX}AKIA[0-9A-Z]{{16}}(?![A-Za-z0-9])")),
    (
        "slack_token",
        re.compile(rf"{_TOKEN_PREFIX}xox[baprs]-[0-9A-Za-z-]{{10,}}(?![A-Za-z0-9_-])"),
    ),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    ),
    (
        "generic_secret_assignment",
        re.compile(
            rf"(?i)(?P<prefix>{_TOKEN_BOUNDARY}(?:\\?['\"])?{_SENSITIVE_KEY_PATTERN}(?:\\?['\"])?\s*[:=]\s*)"
            rf"(?P<value>"
            rf"\"(?!\[REDACTED:)[^\"\s\\]{{12,}}\""
            rf"|'(?!\[REDACTED:)[^'\s\\]{{12,}}'"
            rf"|\\\"(?!\[REDACTED:)[^\"\s\\]{{12,}}\\\""
            rf"|\\'(?!\[REDACTED:)[^'\s\\]{{12,}}\\'"
            rf"|(?!\[REDACTED:)[A-Za-z0-9_\-/.+=]{{12,}}"
            rf")"
        ),
    ),
    ("bearer_token", re.compile(rf"(?i){_TOKEN_PREFIX}Bearer\s+[A-Za-z0-9_\-.=]{{20,}}\b")),
    (
        "url_credentials",
        re.compile(rf"{_TOKEN_PREFIX}[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:@/]+:[^\s@/]+@[^\s/]+"),
    ),
)


def _scan_text(text: str, field_path: str) -> list[SecretFinding]:
    """Varre uma string contra os padrões estáticos de segredos."""
    findings: list[SecretFinding] = []
    for rule_name, pattern in _SECRET_PATTERNS:
        if rule_name == "generic_secret_assignment":
            if any(
                not _is_known_placeholder(m.group("value"))
                for m in pattern.finditer(text)
            ):
                findings.append(SecretFinding(rule_name=rule_name, field_path=field_path))
        elif pattern.search(text):
            findings.append(SecretFinding(rule_name=rule_name, field_path=field_path))
    return findings


def detect_secrets(value: Any, field_path: str = "root") -> list[SecretFinding]:
    """Varre strings, dicts e listas em busca de padrões comuns de credenciais.

    Nunca retorna o conteúdo secreto, apenas o nome da regra e o caminho do campo.
    Tokens divididos por sequências ANSI CSI intermediárias (ANSI split) são
    detectados aqui e redigidos em ``redact_secrets()`` preservando contexto operacional.
    """
    findings: list[SecretFinding] = []
    if isinstance(value, str):
        seen: set[tuple[str, str]] = set()
        candidates = [value]
        if _ANSI_CSI_RE.search(value):
            candidates.append(_ANSI_CSI_RE.sub("", value))
        for text in candidates:
            for finding in _scan_text(text, field_path):
                key = (finding.rule_name, finding.field_path)
                if key not in seen:
                    seen.add(key)
                    findings.append(finding)
    elif isinstance(value, dict):
        for key, subval in value.items():
            sub_path = f"{field_path}.{key}"
            sub_findings = detect_secrets(subval, sub_path)
            findings.extend(sub_findings)
            if (
                not sub_findings
                and isinstance(key, str)
                and _SENSITIVE_KEY_RE.fullmatch(key.strip())
                and isinstance(subval, str)
            ):
                cleaned = subval.strip()
                if (
                    len(cleaned) >= 12
                    and not any(ch.isspace() for ch in cleaned)
                    and not cleaned.startswith("[REDACTED:")
                    and not _is_known_placeholder(cleaned)
                ):
                    findings.append(
                        SecretFinding(rule_name="generic_secret_assignment", field_path=sub_path)
                    )
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            findings.extend(detect_secrets(item, f"{field_path}[{idx}]"))
    return findings


def build_contextual_secrets(*secrets: str | None) -> tuple[str, ...]:
    """Normaliza e deduplica segredos ativos da execução para redação contextual."""
    seen: set[str] = set()
    ordered: list[str] = []
    for raw in secrets:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if len(cleaned) < 8 or cleaned in seen:
            continue
        seen.add(cleaned)
        ordered.append(cleaned)
    return tuple(ordered)


def _expand_contextual_variants(extra_secrets: Iterable[str]) -> list[str]:
    """Gera variantes exatas e codificadas (URL-encoded, Base64) dos segredos ativos."""
    variants: set[str] = set()
    for raw in extra_secrets:
        if not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if len(cleaned) < 8:
            continue
        variants.add(cleaned)
        url_enc = quote(cleaned, safe="")
        if len(url_enc) >= 8 and url_enc != cleaned:
            variants.add(url_enc)
        b64_enc = base64.b64encode(cleaned.encode("utf-8")).decode("ascii")
        if len(b64_enc) >= 8 and b64_enc != cleaned:
            variants.add(b64_enc)
    return sorted(variants, key=len, reverse=True)


def _redact_match(match: re.Match[str], rule_name: str, has_prefix: bool, has_value: bool) -> str:
    """Substitui o segredo capturado preservando prefixo estrutural e delimitadores."""
    prefix = match.group("prefix") or "" if has_prefix else ""
    token = f"[REDACTED:{rule_name}]"
    if has_value:
        val = match.group("value")
        if rule_name == "generic_secret_assignment" and _is_known_placeholder(val):
            return match.group(0)
        for delim in ('\\"', "\\'", '"', "'"):
            if val.startswith(delim) and val.endswith(delim) and len(val) >= 2 * len(delim):
                return f"{prefix}{delim}{token}{delim}"
    return f"{prefix}{token}"


def _build_ansi_stripped_map(text: str) -> tuple[str, list[int]]:
    """Remove sequências ANSI CSI em O(n) e mapeia cada índice restante ao texto original."""
    stripped_chars: list[str] = []
    index_map: list[int] = []
    cursor = 0
    for match in _ANSI_CSI_RE.finditer(text):
        start, end = match.span()
        if start > cursor:
            stripped_chars.append(text[cursor:start])
            index_map.extend(range(cursor, start))
        cursor = end
    if cursor < len(text):
        stripped_chars.append(text[cursor:])
        index_map.extend(range(cursor, len(text)))
    return "".join(stripped_chars), index_map


def _apply_span_replacements(text: str, spans: list[tuple[int, int, str]]) -> str:
    """Aplica substituições não sobrepostas do fim para o início."""
    if not spans:
        return text
    ordered = sorted(spans, key=lambda item: (item[0], -(item[1] - item[0])))
    accepted: list[tuple[int, int, str]] = []
    last_end = -1
    for start, end, repl in ordered:
        if start < last_end or start >= end:
            continue
        accepted.append((start, end, repl))
        last_end = end
    out = text
    for start, end, repl in reversed(accepted):
        out = out[:start] + repl + out[end:]
    return out


def _redact_ansi_split(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Redige segredos divididos por sequências ANSI CSI preservando contexto operacional."""
    redacted = text
    variants = _expand_contextual_variants(extra_secrets)
    if variants and _ANSI_CSI_RE.search(redacted):
        stripped, index_map = _build_ansi_stripped_map(redacted)
        ctx_spans: list[tuple[int, int, str]] = []
        for variant in variants:
            pos = 0
            vlen = len(variant)
            while True:
                idx = stripped.find(variant, pos)
                if idx < 0:
                    break
                orig_start = index_map[idx]
                orig_end = index_map[idx + vlen - 1] + 1
                ctx_spans.append((orig_start, orig_end, "[REDACTED:contextual_secret]"))
                pos = idx + vlen
        redacted = _apply_span_replacements(redacted, ctx_spans)

    for rule_name, pattern in _SECRET_PATTERNS:
        if not _ANSI_CSI_RE.search(redacted):
            break
        stripped, index_map = _build_ansi_stripped_map(redacted)
        has_prefix = "prefix" in pattern.groupindex
        has_value = "value" in pattern.groupindex
        rule_spans: list[tuple[int, int, str]] = []
        for match in pattern.finditer(stripped):
            if has_value:
                val = match.group("value")
                if rule_name == "generic_secret_assignment" and _is_known_placeholder(val):
                    continue
                s_start, s_end = match.start("value"), match.end("value")
                for delim in ('\\"', "\\'", '"', "'"):
                    if val.startswith(delim) and val.endswith(delim) and len(val) >= 2 * len(delim):
                        s_start += len(delim)
                        s_end -= len(delim)
                        break
            else:
                s_start = match.end("prefix") if has_prefix else match.start()
                s_end = match.end()
            if s_end > s_start:
                orig_start = index_map[s_start]
                orig_end = index_map[s_end - 1] + 1
                rule_spans.append((orig_start, orig_end, f"[REDACTED:{rule_name}]"))
        redacted = _apply_span_replacements(redacted, rule_spans)
    return redacted


def redact_secrets(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Substitui segredos contextuais, padrões comuns e tokens com ANSI split em texto livre."""
    if not text:
        return text
    redacted = text
    for variant in _expand_contextual_variants(extra_secrets):
        if variant in redacted:
            redacted = redacted.replace(variant, "[REDACTED:contextual_secret]")
    for rule_name, pattern in _SECRET_PATTERNS:
        has_prefix = "prefix" in pattern.groupindex
        has_value = "value" in pattern.groupindex
        redacted = pattern.sub(
            lambda m, _r=rule_name, _hp=has_prefix, _hv=has_value: _redact_match(m, _r, _hp, _hv),
            redacted,
        )
    if _ANSI_CSI_RE.search(redacted):
        redacted = _redact_ansi_split(redacted, extra_secrets=extra_secrets)
    return redacted


def canonical_json(data: Any) -> str:
    """Serializa qualquer estrutura JSON de forma determinística (chaves ordenadas, UTF-8)."""
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def compute_content_hash(data: Any) -> str:
    """Retorna hash SHA-256 prefixado sobre a representação canônica."""
    serialized = data if isinstance(data, str) else canonical_json(data)
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def compute_file_sha256(file_path: str) -> str:
    """Calcula SHA-256 de um arquivo local em blocos."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return f"sha256:{hasher.hexdigest()}"
