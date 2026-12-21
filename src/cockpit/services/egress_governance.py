"""Governança pré-egresso fail-closed, Selo Real e auditoria append-only (Etapa 6.3)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field

from cockpit.domain.models import new_id, utc_now_iso
from cockpit.domain.security import SecretFinding, canonical_json, detect_secrets
from cockpit.repositories.database import Database


class EgressMode(StrEnum):
    """Modo operacional de egresso; nunca há fallback automático ON <-> OFF."""

    LOCAL_ONLY = "local_only"
    CLOUD_ALLOWLISTED = "cloud_allowlisted"


class PathClassification(StrEnum):
    """Classificação de sensibilidade de caminho, separada da autorização de envio."""

    ALLOWED = "allowed"
    LOCAL_ONLY_RESTRICTED = "local_only_restricted"
    FORBIDDEN = "forbidden"


def _normalize_rel_path(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.strip("/")


def _path_matches_rule(candidate: str, rule: str) -> bool:
    norm_candidate = _normalize_rel_path(candidate).casefold()
    norm_rule = _normalize_rel_path(rule).casefold()
    if not norm_candidate or not norm_rule:
        return False
    if norm_rule == ".":
        return True
    return norm_candidate == norm_rule or norm_candidate.startswith(norm_rule + "/")


def classify_path(
    path: str,
    *,
    forbidden_paths: Sequence[str] = (),
    restricted_paths: Sequence[str] = (),
) -> PathClassification:
    """Classifica um caminho entre FORBIDDEN, LOCAL_ONLY_RESTRICTED e ALLOWED."""
    if not isinstance(path, str) or "\x00" in path or not path.strip():
        return PathClassification.FORBIDDEN
    norm = _normalize_rel_path(path)
    if not norm or ".." in norm.split("/"):
        return PathClassification.FORBIDDEN
    if any(_path_matches_rule(norm, rule) for rule in forbidden_paths):
        return PathClassification.FORBIDDEN
    if any(_path_matches_rule(norm, rule) for rule in restricted_paths):
        return PathClassification.LOCAL_ONLY_RESTRICTED
    return PathClassification.ALLOWED


def normalize_endpoint(endpoint: str) -> str:
    """Normaliza URL HTTPS de destino, rejeitando query, fragment, userinfo e outros esquemas."""
    if not isinstance(endpoint, str) or "\x00" in endpoint:
        raise ValueError("Endpoint inválido.")
    raw = endpoint.strip()
    if not raw or any(ch.isspace() for ch in raw) or "://" not in raw:
        raise ValueError("Endpoint inválido: exige URL HTTPS sem espaços.")

    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    hostname = (parts.hostname or "").lower()
    if (
        scheme != "https"
        or not hostname
        or parts.username is not None
        or parts.password is not None
        or "@" in parts.netloc
        or parts.query
        or parts.fragment
        or "?" in raw
        or "#" in raw
    ):
        raise ValueError("URL de endpoint inválida: exige HTTPS sem userinfo, query ou fragment.")

    netloc = f"[{hostname}]" if ":" in hostname else hostname
    if parts.port is not None and parts.port != 443:
        netloc = f"{netloc}:{parts.port}"
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, "", ""))


class EgressPolicy(BaseModel):
    """Política pré-egresso com allowlists explícitas e limites de payload."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: EgressMode = EgressMode.LOCAL_ONLY
    allowed_providers: tuple[str, ...] = ()
    allowed_models: tuple[str, ...] = ()
    allowed_endpoints: tuple[str, ...] = ()
    restricted_paths: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()
    max_egress_bytes: int = Field(default=524_288, ge=2048)

    def normalized_endpoints(self) -> tuple[str, ...]:
        normalized: list[str] = []
        for ep in self.allowed_endpoints:
            normalized.append(normalize_endpoint(ep))
        return tuple(normalized)


class EgressTarget(BaseModel):
    """Identificação completa do destino e vínculo humano/envelope de um envio."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = ""
    model: str = ""
    endpoint: str = ""
    purpose: str = ""
    operation: str = ""
    envelope_id: str = ""
    authenticated_principal: str = ""
    authorization_ref: str = ""


class EgressPackage(BaseModel):
    """Pacote efetivo submetido à inspeção pré-egresso e hash canônico."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    compiled_context: str = ""
    objective: str = ""
    opencode_config_json: str | dict[str, Any] = ""
    excluded_paths: tuple[str, ...] = ()
    extra_payload: dict[str, Any] = Field(default_factory=dict)


class EgressAuthorization(BaseModel):
    """Autorização imutável (Selo Real) vinculada ao pacote e destino exatos."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    authorization_ref: str
    envelope_id: str
    package_hash: str
    provider: str
    model: str
    endpoint: str
    purpose: str
    operation: str
    declared_actor: str | None = None
    authenticated_principal: str | None = None
    auth_mechanism: str | None = None
    human_confirmation_evidence: str | None = None
    expires_at: str
    created_at: str = Field(default_factory=utc_now_iso)


class EgressDecision(BaseModel):
    """Registro auditável (append-only) de uma avaliação ou verificação pré-egresso."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    decision_id: str
    envelope_id: str
    authorization_ref: str | None = None
    package_hash: str
    expected_package_hash: str | None = None
    mode: EgressMode
    provider: str
    model: str
    endpoint: str
    purpose: str
    operation: str
    authenticated_principal: str | None = None
    allowed: bool
    reason_code: str
    excluded_paths: tuple[str, ...] = ()
    secret_findings_count: int = 0
    execution_ref: str | None = None
    created_at: str


def _sha256_bytes(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _serialize_config_bytes(config_value: str | dict[str, Any]) -> bytes:
    if isinstance(config_value, str):
        return config_value.encode("utf-8")
    return canonical_json(config_value).encode("utf-8")


def _safe_endpoint_for_hash(endpoint: str) -> str:
    try:
        return normalize_endpoint(endpoint)
    except ValueError:
        return endpoint.strip()


def compute_egress_package_hash(
    package: EgressPackage,
    target: EgressTarget,
) -> str:
    """Calcula SHA-256 canônico sobre os bytes reais do pacote, exclusões e EgressTarget."""
    ctx_bytes = package.compiled_context.encode("utf-8")
    obj_bytes = package.objective.encode("utf-8")
    cfg_bytes = _serialize_config_bytes(package.opencode_config_json)
    extra_bytes = canonical_json(package.extra_payload).encode("utf-8")
    excluded_sorted = sorted(
        {_normalize_rel_path(p) for p in package.excluded_paths if _normalize_rel_path(p)}
    )
    canonical_manifest = {
        "compiled_context_sha256": _sha256_bytes(ctx_bytes),
        "objective_sha256": _sha256_bytes(obj_bytes),
        "opencode_config_sha256": _sha256_bytes(cfg_bytes),
        "extra_payload_sha256": _sha256_bytes(extra_bytes),
        "excluded_paths": excluded_sorted,
        "target": {
            "provider": target.provider.strip(),
            "model": target.model.strip(),
            "endpoint": _safe_endpoint_for_hash(target.endpoint),
            "purpose": target.purpose.strip(),
            "operation": target.operation.strip(),
            "envelope_id": target.envelope_id.strip(),
            "authenticated_principal": target.authenticated_principal.strip(),
            "authorization_ref": target.authorization_ref.strip(),
        },
    }
    return _sha256_bytes(canonical_json(canonical_manifest).encode("utf-8"))


def _validate_target_fields(target: EgressTarget) -> tuple[bool, str]:
    required = (
        target.provider,
        target.model,
        target.endpoint,
        target.purpose,
        target.operation,
        target.envelope_id,
        target.authenticated_principal,
        target.authorization_ref,
    )
    for val in required:
        if not isinstance(val, str) or "\x00" in val or not val.strip():
            return False, ""
    try:
        norm_ep = normalize_endpoint(target.endpoint)
    except ValueError:
        return False, ""
    return True, norm_ep


def _package_byte_size(package: EgressPackage) -> int:
    return (
        len(package.compiled_context.encode("utf-8"))
        + len(package.objective.encode("utf-8"))
        + len(_serialize_config_bytes(package.opencode_config_json))
        + len(canonical_json(package.extra_payload).encode("utf-8"))
    )


def _insert_egress_decision(conn: sqlite3.Connection, decision: EgressDecision) -> None:
    conn.execute(
        """
        INSERT INTO egress_decisions (
            decision_id, envelope_id, authorization_ref,
            package_hash, expected_package_hash, mode,
            provider, model, endpoint, purpose, operation,
            authenticated_principal, allowed, reason_code,
            excluded_paths_json, secret_findings_count, execution_ref, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """,
        (
            decision.decision_id,
            decision.envelope_id or "missing_envelope",
            decision.authorization_ref,
            decision.package_hash,
            decision.expected_package_hash,
            decision.mode.value,
            decision.provider,
            decision.model,
            decision.endpoint,
            decision.purpose,
            decision.operation,
            decision.authenticated_principal,
            1 if decision.allowed else 0,
            decision.reason_code,
            json.dumps(list(decision.excluded_paths), ensure_ascii=False),
            decision.secret_findings_count,
            decision.execution_ref,
            decision.created_at,
        ),
    )


def _build_decision(
    *,
    policy: EgressPolicy,
    target: EgressTarget,
    package: EgressPackage,
    package_hash: str,
    allowed: bool,
    reason_code: str,
    expected_package_hash: str | None = None,
    secret_findings_count: int = 0,
    execution_ref: str | None = None,
    norm_endpoint: str | None = None,
) -> EgressDecision:
    return EgressDecision(
        decision_id=new_id("egd"),
        envelope_id=target.envelope_id.strip() or "missing_envelope",
        authorization_ref=target.authorization_ref.strip() or None,
        package_hash=package_hash,
        expected_package_hash=expected_package_hash,
        mode=policy.mode,
        provider=target.provider.strip(),
        model=target.model.strip(),
        endpoint=norm_endpoint or _safe_endpoint_for_hash(target.endpoint),
        purpose=target.purpose.strip(),
        operation=target.operation.strip(),
        authenticated_principal=target.authenticated_principal.strip() or None,
        allowed=allowed,
        reason_code=reason_code,
        excluded_paths=tuple(
            sorted({_normalize_rel_path(p) for p in package.excluded_paths if _normalize_rel_path(p)})
        ),
        secret_findings_count=secret_findings_count,
        execution_ref=execution_ref,
        created_at=utc_now_iso(),
    )


def evaluate_egress_policy(
    policy: EgressPolicy,
    target: EgressTarget,
    package: EgressPackage,
    *,
    db: Database | None = None,
    execution_ref: str | None = None,
    secret_scanner: Callable[[Any, str], list[SecretFinding]] = detect_secrets,
) -> EgressDecision:
    """Avalia a política pré-egresso de forma fail-closed e registra a decisão se ``db`` informado."""
    package_hash = compute_egress_package_hash(package, target)
    target_ok, norm_ep = _validate_target_fields(target)

    try:
        findings = secret_scanner(
            {
                "compiled_context": package.compiled_context,
                "objective": package.objective,
                "opencode_config_json": package.opencode_config_json,
                "extra_payload": package.extra_payload,
            },
            "egress_package",
        )
    except Exception:  # noqa: BLE001
        decision = _build_decision(
            policy=policy,
            target=target,
            package=package,
            package_hash=package_hash,
            allowed=False,
            reason_code="secret_inspection_failed",
            execution_ref=execution_ref,
            norm_endpoint=norm_ep or None,
        )
        if db is not None:
            with db.immediate_transaction() as conn:
                _insert_egress_decision(conn, decision)
        return decision

    findings_count = len(findings)
    reason_code = "policy_allowed"
    allowed = True

    if policy.mode == EgressMode.LOCAL_ONLY:
        allowed = False
        reason_code = "local_only_blocks_external_egress"
    elif not target_ok:
        allowed = False
        reason_code = "invalid_egress_target"
    elif findings_count > 0:
        allowed = False
        reason_code = "secret_detected"
    elif _package_byte_size(package) > policy.max_egress_bytes:
        allowed = False
        reason_code = "egress_bytes_limit_exceeded"
    elif target.provider.strip() not in policy.allowed_providers:
        allowed = False
        reason_code = "provider_not_allowlisted"
    elif target.model.strip() not in policy.allowed_models:
        allowed = False
        reason_code = "model_not_allowlisted"
    else:
        try:
            allowed_eps = policy.normalized_endpoints()
        except ValueError:
            allowed_eps = ()
        if norm_ep not in allowed_eps:
            allowed = False
            reason_code = "endpoint_not_allowlisted"

    decision = _build_decision(
        policy=policy,
        target=target,
        package=package,
        package_hash=package_hash,
        allowed=allowed,
        reason_code=reason_code,
        secret_findings_count=findings_count,
        execution_ref=execution_ref,
        norm_endpoint=norm_ep or None,
    )
    if db is not None:
        with db.immediate_transaction() as conn:
            _insert_egress_decision(conn, decision)
    return decision


def record_egress_authorization(
    db: Database,
    auth: EgressAuthorization,
) -> EgressAuthorization:
    """Persiste uma autorização imutável (Selo Real) vinculada ao pacote e destino."""
    evidence = (auth.human_confirmation_evidence or "").strip()
    if not evidence:
        raise ValueError("human_confirmation_evidence obrigatório e não vazio para Selo Real.")
    norm_ep = normalize_endpoint(auth.endpoint)
    normalized = auth.model_copy(
        update={"endpoint": norm_ep, "human_confirmation_evidence": evidence}
    )
    with db.immediate_transaction() as conn:
        conn.execute(
            """
            INSERT INTO egress_authorizations (
                authorization_ref, envelope_id, package_hash,
                provider, model, endpoint, purpose, operation,
                declared_actor, authenticated_principal, auth_mechanism,
                human_confirmation_evidence, expires_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                normalized.authorization_ref,
                normalized.envelope_id,
                normalized.package_hash,
                normalized.provider,
                normalized.model,
                normalized.endpoint,
                normalized.purpose,
                normalized.operation,
                normalized.declared_actor,
                normalized.authenticated_principal,
                normalized.auth_mechanism,
                normalized.human_confirmation_evidence,
                normalized.expires_at,
                normalized.created_at,
            ),
        )
    return normalized


def _is_expired(expires_at: str, now_iso: str) -> bool:
    try:
        exp_dt = datetime.fromisoformat(expires_at)
        now_dt = datetime.fromisoformat(now_iso)
        return exp_dt <= now_dt
    except (ValueError, TypeError):
        return True


def verify_sealed_egress(
    db: Database,
    *,
    policy: EgressPolicy,
    target: EgressTarget,
    package: EgressPackage,
    expected_package_hash: str | None = None,
    execution_ref: str | None = None,
    now_iso: str | None = None,
    secret_scanner: Callable[[Any, str], list[SecretFinding]] = detect_secrets,
) -> EgressDecision:
    """Valida política, Selo Real, anti-TOCTOU e anti-reuso imediatamente antes do despacho."""
    policy_decision = evaluate_egress_policy(
        policy,
        target,
        package,
        db=None,
        execution_ref=execution_ref,
        secret_scanner=secret_scanner,
    )
    check_now = now_iso or utc_now_iso()

    with db.immediate_transaction() as conn:
        if not policy_decision.allowed:
            _insert_egress_decision(conn, policy_decision)
            return policy_decision

        auth_row = conn.execute(
            """
            SELECT * FROM egress_authorizations
            WHERE authorization_ref = ?;
            """,
            (target.authorization_ref.strip(),),
        ).fetchone()

        if auth_row is None:
            decision = policy_decision.model_copy(
                update={
                    "decision_id": new_id("egd"),
                    "allowed": False,
                    "reason_code": "egress_authorization_not_found",
                    "created_at": utc_now_iso(),
                }
            )
            _insert_egress_decision(conn, decision)
            return decision

        consumed = conn.execute(
            """
            SELECT 1 FROM egress_decisions
            WHERE authorization_ref = ?
              AND allowed = 1
              AND reason_code = 'seal_verified_consumed'
            LIMIT 1;
            """,
            (target.authorization_ref.strip(),),
        ).fetchone()
        if consumed is not None:
            decision = policy_decision.model_copy(
                update={
                    "decision_id": new_id("egd"),
                    "expected_package_hash": auth_row["package_hash"],
                    "allowed": False,
                    "reason_code": "egress_authorization_already_consumed",
                    "created_at": utc_now_iso(),
                }
            )
            _insert_egress_decision(conn, decision)
            return decision

        evidence = (auth_row["human_confirmation_evidence"] or "").strip()
        if not evidence:
            decision = policy_decision.model_copy(
                update={
                    "decision_id": new_id("egd"),
                    "expected_package_hash": auth_row["package_hash"],
                    "allowed": False,
                    "reason_code": "missing_human_confirmation_evidence",
                    "created_at": utc_now_iso(),
                }
            )
            _insert_egress_decision(conn, decision)
            return decision

        if _is_expired(auth_row["expires_at"], check_now):
            decision = policy_decision.model_copy(
                update={
                    "decision_id": new_id("egd"),
                    "expected_package_hash": auth_row["package_hash"],
                    "allowed": False,
                    "reason_code": "egress_authorization_expired",
                    "created_at": utc_now_iso(),
                }
            )
            _insert_egress_decision(conn, decision)
            return decision

        norm_ep = normalize_endpoint(target.endpoint)
        binding_matches = (
            auth_row["envelope_id"] == target.envelope_id.strip()
            and auth_row["provider"] == target.provider.strip()
            and auth_row["model"] == target.model.strip()
            and normalize_endpoint(auth_row["endpoint"]) == norm_ep
            and auth_row["purpose"] == target.purpose.strip()
            and auth_row["operation"] == target.operation.strip()
            and (auth_row["authenticated_principal"] or "")
            == target.authenticated_principal.strip()
        )
        if not binding_matches:
            decision = policy_decision.model_copy(
                update={
                    "decision_id": new_id("egd"),
                    "expected_package_hash": auth_row["package_hash"],
                    "allowed": False,
                    "reason_code": "egress_authorization_binding_mismatch",
                    "created_at": utc_now_iso(),
                }
            )
            _insert_egress_decision(conn, decision)
            return decision

        hash_matches = policy_decision.package_hash == auth_row["package_hash"] and (
            expected_package_hash is None or policy_decision.package_hash == expected_package_hash
        )
        if not hash_matches:
            decision = policy_decision.model_copy(
                update={
                    "decision_id": new_id("egd"),
                    "expected_package_hash": expected_package_hash or auth_row["package_hash"],
                    "allowed": False,
                    "reason_code": "egress_package_hash_mismatch",
                    "created_at": utc_now_iso(),
                }
            )
            _insert_egress_decision(conn, decision)
            return decision

        verified = policy_decision.model_copy(
            update={
                "decision_id": new_id("egd"),
                "expected_package_hash": auth_row["package_hash"],
                "allowed": True,
                "reason_code": "seal_verified_consumed",
                "created_at": utc_now_iso(),
            }
        )
        _insert_egress_decision(conn, verified)
        return verified
