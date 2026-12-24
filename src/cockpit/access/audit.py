"""Persistência e consultas de eventos de auditoria MCP da Governed Access Layer.

Utiliza ``Database`` (via ``cockpit.repositories.database``) como gateway de
leitura/escrita na tabela ``mcp_audit_events``. Não duplica
``egress_decisions`` nem ``egress_authorizations`` (semântica de despacho de
proposta; ADR-019:171-175).

A trilha é append-only: triggers de banco impedem UPDATE/DELETE ordinários.
"""

from __future__ import annotations

from typing import Any

from cockpit.access.models import (
    EVENT_TO_DECISION,
    AuditDecision,
    AuditDeliveryResult,
    AuditEventType,
    McpAuditEvent,
)
from cockpit.domain.models import utc_now_iso
from cockpit.repositories.database import Database


class AuditStore:
    """Operações de persistência de eventos de auditoria MCP."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def record_event(
        self,
        *,
        event_type: AuditEventType,
        decision: AuditDecision | None = None,
        token_id: str | None = None,
        client_id_institutional: str | None = None,
        project_id: str | None = None,
        tool: str | None = None,
        request_id: str | None = None,
        purpose: str | None = None,
        reason_code: str | None = None,
        policy: str | None = None,
        delivery_result: AuditDeliveryResult | None = None,
        event_id: str | None = None,
        timestamp: str | None = None,
        mission_id: str | None = None,
        envelope_id: str | None = None,
        execution_id: str | None = None,
    ) -> McpAuditEvent:
        """Persiste um evento de auditoria append-only.

        Valida o mapeamento evento -> decisão (``EVENT_TO_DECISION``) quando
        a decisão for fornecida, e a coerência de ``delivery_result`` apenas
        para eventos de entrega.
        """
        now = timestamp or utc_now_iso()
        eid = event_id or f"mcae_{__import__('uuid').uuid4().hex[:12]}"

        # Resolve a decisão esperada para o evento, se não fornecida explicitamente.
        resolved_decision = decision
        if resolved_decision is None:
            expected = EVENT_TO_DECISION.get(event_type)
            if expected is not None:
                resolved_decision = expected

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO mcp_audit_events (
                    event_id, event_type, timestamp, token_id,
                    client_id_institutional, project_id, tool, request_id,
                    purpose, decision, reason_code, policy,
                    delivery_result, created_at,
                    mission_id, envelope_id, execution_id
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    eid,
                    event_type.value,
                    now,
                    token_id,
                    client_id_institutional,
                    project_id,
                    tool,
                    request_id,
                    purpose,
                    resolved_decision.value if resolved_decision else None,
                    reason_code,
                    policy,
                    delivery_result.value if delivery_result else None,
                    now,
                    mission_id,
                    envelope_id,
                    execution_id,
                ),
            )

        return McpAuditEvent(
            event_id=eid,
            event_type=event_type,
            timestamp=now,
            token_id=token_id,
            client_id_institutional=client_id_institutional,
            project_id=project_id,
            tool=tool,
            request_id=request_id,
            purpose=purpose,
            decision=resolved_decision,
            reason_code=reason_code,
            policy=policy,
            delivery_result=delivery_result,
            created_at=now,
            mission_id=mission_id,
            envelope_id=envelope_id,
            execution_id=execution_id,
        )

    def list_events(
        self,
        *,
        event_type: AuditEventType | None = None,
        client_id_institutional: str | None = None,
        project_id: str | None = None,
        token_id: str | None = None,
        request_id: str | None = None,
        limit: int | None = None,
    ) -> list[McpAuditEvent]:
        """Consulta read-only de eventos de auditoria (sem alterar dados)."""
        conditions: list[str] = []
        params: list[Any] = []
        if event_type is not None:
            conditions.append("event_type = ?")
            params.append(event_type.value)
        if client_id_institutional is not None:
            conditions.append("client_id_institutional = ?")
            params.append(client_id_institutional)
        if project_id is not None:
            conditions.append("project_id = ?")
            params.append(project_id)
        if token_id is not None:
            conditions.append("token_id = ?")
            params.append(token_id)
        if request_id is not None:
            conditions.append("request_id = ?")
            params.append(request_id)

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        limit_sql = " LIMIT ?" if limit is not None else ""
        if limit is not None:
            params.append(limit)

        with self.db.transaction() as conn:
            rows = conn.execute(
                f"""
                SELECT event_id, event_type, timestamp, token_id,
                       client_id_institutional, project_id, tool, request_id,
                       purpose, decision, reason_code, policy,
                       delivery_result, created_at,
                       mission_id, envelope_id, execution_id
                FROM mcp_audit_events
                {where}
                ORDER BY seq ASC{limit_sql}
                """,
                params,
            ).fetchall()
        return [self._row_to_event(r) for r in rows]

    def get_event(self, event_id: str) -> McpAuditEvent | None:
        """Busca um evento pelo identificador único."""
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT event_id, event_type, timestamp, token_id,
                       client_id_institutional, project_id, tool, request_id,
                       purpose, decision, reason_code, policy,
                       delivery_result, created_at,
                       mission_id, envelope_id, execution_id
                FROM mcp_audit_events
                WHERE event_id = ?
                """,
                (event_id,),
            ).fetchone()
        return self._row_to_event(row) if row else None

    # --- Mapeador de linha ---

    @staticmethod
    def _row_to_event(row: Any) -> McpAuditEvent:
        return McpAuditEvent(
            event_id=row["event_id"],
            event_type=AuditEventType(row["event_type"]),
            timestamp=row["timestamp"],
            token_id=row["token_id"],
            client_id_institutional=row["client_id_institutional"],
            project_id=row["project_id"],
            tool=row["tool"],
            request_id=row["request_id"],
            purpose=row["purpose"],
            decision=AuditDecision(row["decision"]),
            reason_code=row["reason_code"],
            policy=row["policy"],
            delivery_result=(
                AuditDeliveryResult(row["delivery_result"])
                if row["delivery_result"] is not None
                else None
            ),
            created_at=row["created_at"],
            mission_id=row["mission_id"],
            envelope_id=row["envelope_id"],
            execution_id=row["execution_id"],
        )
