"""Pacote da camada de Governed Access (GA) do Cockpit de Contexto.

Este pacote concentra a persistência e os modelos institucionais de
autenticação, autorização e auditoria de acesso MCP. É separado dos
serviços de domínio e dos repositórios de entidades de negócio.

A GA futura (D3+) utilizará este pacote como base de persistência, sem
acessar o SQLite diretamente.

A fábrica ``create_governed_access_layer`` é o único ponto de criação
institucional da GA, garantindo que o servidor MCP e outros adaptadores
não acessem SQLite diretamente nem importem módulos de serviço proibidos.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository
from cockpit.services.mission_envelope import MissionEnvelopeService

from .audit import AuditStore
from .credentials import CredentialStore
from .governed_access import GovernedAccessLayer


def create_governed_access_layer(
    db_path: str | Path,
    *,
    require_execution_bound: bool = False,
    external_pointer_resolver: Callable[..., Any] | None = None,
) -> GovernedAccessLayer:
    """Cria uma Governed Access Layer com todas as dependências institucionais
    devidamente conectadas.

    Esta é a única fábrica autorizada para construir a GA. Não acessa
    SQLite diretamente e não importa módulos de serviço fora da camada de
    acesso governado.

    Argumentos:
        db_path: Caminho do banco de dados SQLite.

    Retorna:
        Uma instância configurada de ``GovernedAccessLayer`` com
        ``CredentialStore``, ``AuditStore`` e ``MissionEnvelopeService``
        reais, nunca ``None``.
    """
    db = Database(db_path)
    repo = CockpitRepository(db)
    credential_store = CredentialStore(db)
    audit_store = AuditStore(db)
    envelope_service = MissionEnvelopeService(repo)

    return GovernedAccessLayer(
        repo=repo,
        db=db,
        credential_store=credential_store,
        audit_store=audit_store,
        envelope_service=envelope_service,
        require_execution_bound=require_execution_bound,
        external_pointer_resolver=external_pointer_resolver,
    )


__all__ = [
    "AuditStore",
    "CredentialStore",
    "GovernedAccessLayer",
    "create_governed_access_layer",
]
