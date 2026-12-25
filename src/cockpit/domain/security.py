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


_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_api_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("groq_api_key", re.compile(r"\bgsk_[A-Za-z0-9_-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
    (
        "private_key_block",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    ),
    (
        "generic_secret_assignment",
        re.compile(
            r"(?i)\b(?:api_key|secret_key|access_token|auth_token|password|passwd)\b\s*[:=]\s*['\"]?[A-Za-z0-9_\-/.+=]{12,}['\"]?"
        ),
    ),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9_\-.=]{20,}\b")),
    (
        "url_credentials",
        re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:@/]+:[^\s@/]+@[^\s/]+"),
    ),
)


def detect_secrets(value: Any, field_path: str = "root") -> list[SecretFinding]:
    """Varre strings, dicts e listas em busca de padrões comuns de credenciais.

    Nunca retorna o conteúdo secreto, apenas o nome da regra e o caminho do campo.
    """
    findings: list[SecretFinding] = []
    if isinstance(value, str):
        for rule_name, pattern in _SECRET_PATTERNS:
            if pattern.search(value):
                findings.append(SecretFinding(rule_name=rule_name, field_path=field_path))
    elif isinstance(value, dict):
        for key, subval in value.items():
            findings.extend(detect_secrets(subval, f"{field_path}.{key}"))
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


def redact_secrets(text: str, *, extra_secrets: Iterable[str] = ()) -> str:
    """Substitui segredos contextuais exatos e padrões comuns em texto livre."""
    if not text:
        return text
    redacted = text
    for variant in _expand_contextual_variants(extra_secrets):
        if variant in redacted:
            redacted = redacted.replace(variant, "[REDACTED:contextual_secret]")
    for rule_name, pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(f"[REDACTED:{rule_name}]", redacted)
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
