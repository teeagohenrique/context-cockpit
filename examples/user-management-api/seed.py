"""Seed demonstrável do cenário 'User Management API' (Seção 19 de docs/PRODUCT_SPEC.md)."""

from __future__ import annotations

from pathlib import Path

from cockpit.domain.enums import (
    ContextItemType,
    ContextRelationType,
    EvidenceRelationType,
    EvidenceSourceType,
    LifecycleState,
    VerificationState,
)
from cockpit.domain.models import (
    ContextItem,
    ContextItemEvidence,
    ContextRelation,
    Decision,
    Evidence,
    Project,
    ProjectSkill,
    Skill,
    Stage,
)
from cockpit.repositories.database import Database
from cockpit.repositories.store import CockpitRepository

DEFAULT_DB_PATH = Path(__file__).resolve().parents[2] / "data" / "cockpit.db"


def seed_user_management_api(db_path: Path = DEFAULT_DB_PATH) -> tuple[str, str]:
    db = Database(db_path)
    repo = CockpitRepository(db)

    existing = repo.list_projects()
    for p in existing:
        if p.name == "User Management API":
            stages = repo.list_stages(p.id)
            return p.id, stages[0].id

    project = repo.create_project(
        Project(
            name="User Management API",
            north_star="Construir uma API de gerenciamento de usuários estável, segura e sustentável.",
            description="Cenário demonstrável da Seção 19 da Documentação Mestre v1.1.",
        )
    )

    stage = repo.create_stage(
        Stage(
            project_id=project.id,
            title="Corrigir validação de recuperação de senha",
            objective="Corrigir a validação de recuperação de senha sem modificar o contrato público da API.",
            scope=["auth", "password-recovery"],
            done_criteria=[
                "Testes unitários e de integração de recuperação de senha passam.",
                "Contrato público POST /v1/auth/password-reset permanece idêntico.",
                "Tokens expirados retornam 400 sem vazar existência do usuário.",
            ],
        )
    )

    # 5 Fatos Rígidos
    f1 = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Contrato POST /v1/auth/password-reset",
            payload={
                "method": "POST",
                "path": "/v1/auth/password-reset",
                "request": {"token": "string (uuid4)", "new_password": "string (min 12 chars)"},
                "responses": {"200": {"status": "ok"}, "400": {"error": "invalid_or_expired_token"}},
            },
            scope=["auth", "password-recovery"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=True,
        )
    )
    f2 = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Regra de expiração do token de reset",
            payload={"token_ttl_minutes": 15, "single_use": True, "hash_algorithm": "sha256"},
            scope=["auth", "password-recovery"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=True,
        )
    )
    f3 = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Política de força de senha",
            payload={"min_length": 12, "require_mixed_case": True, "require_digit": True, "deny_common_list": True},
            scope=["auth", "password-recovery"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.SUPPORTED,
            mandatory=False,
        )
    )
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.HARD_FACT,
            title="Rate limiting global de autenticação",
            payload={"window_seconds": 300, "max_requests_per_ip": 10, "header": "Retry-After"},
            scope=["security", "rate-limit"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=False,
        )
    )
    f5 = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.HARD_FACT,
            title="Mapeamento de erros legado (fonte alterada)",
            payload={"legacy_code": "ERR_PWD_01", "http_status": 400},
            scope=["auth"],
            lifecycle_state=LifecycleState.REVIEW_REQUIRED,
            verification_state=VerificationState.UNVERIFIED,
            mandatory=False,
        )
    )

    # 2 Restrições (Contexto Negativo)
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Não modificar o contrato público da API",
            payload={"text": "Não alterar nomes de campos, status HTTP nem payloads de resposta da rota v1."},
            scope=["auth", "password-recovery"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.NOT_APPLICABLE,
            mandatory=True,
        )
    )
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.CONSTRAINT,
            title="Não vazar existência de e-mail",
            payload={"text": "Mensagens de erro nunca devem revelar se o e-mail existe na base."},
            scope=["auth", "security"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.VERIFIED,
            mandatory=True,
        )
    )

    # 2 Resumos Narrativos
    r1 = repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=stage.id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Histórico do bug de expiração",
            payload={
                "text": "Na sprint 14, a comparação de timestamps misturou UTC com horário local em servidores Windows, aceitando tokens já expirados."
            },
            scope=["auth", "password-recovery"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.SUPPORTED,
        )
    )
    repo.create_context_item(
        ContextItem(
            project_id=project.id,
            stage_id=None,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title="Arquitetura geral do serviço de usuários",
            payload={
                "text": "O serviço separa rotas FastAPI, casos de uso em services/auth.py e persistência em repositories/users.py."
            },
            scope=["architecture"],
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.SUPPORTED,
        )
    )

    # 3 Decisões Anteriores
    d1 = repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=stage.id,
            statement="Todos os timestamps de token devem ser comparados em UTC (timezone-aware).",
            rationale="Evita divergência entre ambientes locais e servidores em nuvem.",
            scope=["auth", "password-recovery"],
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=None,
            statement="Manter compatibilidade retroativa com clientes mobile v1 até Q3.",
            rationale="Base ativa de usuários ainda consome o formato atual de erro 400.",
            scope=["legacy-clients"],
            lifecycle_state=LifecycleState.APPROVED,
        )
    )
    repo.create_decision(
        Decision(
            project_id=project.id,
            stage_id=None,
            statement="Registrar eventos de reset em log estruturado sem incluir token ou e-mail em texto claro.",
            rationale="Garante trilha de auditoria sem exposição de dados pessoais (LGPD).",
            scope=["observability", "security"],
            lifecycle_state=LifecycleState.APPROVED,
        )
    )

    # Evidências e Relações
    ev1 = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.DOCUMENT,
            locator="docs/openapi-v1.yaml#password-reset",
            commit_sha="a1b2c3d",
            content_hash="sha256:demo-openapi-v1",
            verification_method="contract_test",
        )
    )
    ev2 = repo.create_evidence(
        Evidence(
            project_id=project.id,
            source_type=EvidenceSourceType.TEST_RUN,
            locator="tests/auth/test_password_reset.py",
            commit_sha="d4e5f6a",
            verification_method="pytest",
        )
    )
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=ev1.id,
            context_item_id=f1.id,
            relation_type=EvidenceRelationType.SUPPORTS,
        )
    )
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=ev2.id,
            context_item_id=f2.id,
            relation_type=EvidenceRelationType.VERIFIES,
        )
    )
    repo.link_evidence(
        ContextItemEvidence(
            evidence_id=ev1.id,
            context_item_id=f5.id,
            relation_type=EvidenceRelationType.DERIVED_FROM,
        )
    )

    # Relações tipadas explícitas no grafo
    repo.create_relation(
        ContextRelation(
            project_id=project.id,
            from_entity_type="context_item",
            from_entity_id=f1.id,
            to_entity_type="context_item",
            to_entity_id=f2.id,
            relation_type=ContextRelationType.DEPENDS_ON,
        )
    )
    repo.create_relation(
        ContextRelation(
            project_id=project.id,
            from_entity_type="context_item",
            from_entity_id=r1.id,
            to_entity_type="decision",
            to_entity_id=d1.id,
            relation_type=ContextRelationType.ACCEPTED_AS,
        )
    )
    repo.create_relation(
        ContextRelation(
            project_id=project.id,
            from_entity_type="context_item",
            from_entity_id=f3.id,
            to_entity_type="context_item",
            to_entity_id=f1.id,
            relation_type=ContextRelationType.RELATED_TO,
        )
    )

    # 5 Skills candidatas no catálogo (2 habilitadas para demonstrar Foco vs Cobertura, 3 desligadas)
    skills_data = [
        (
            "test-driven-development",
            "Guia ciclo RED-GREEN-REFACTOR antes de alterar lógica crítica.",
            "## Fluxo TDD\n1. Escreva um teste que reproduza a falha de expiração UTC.\n2. Confirme a falha (RED).\n3. Implemente a correção mínima (GREEN).\n4. Refatore preservando o contrato público.\n" * 12,
            ["auth", "password-recovery", "testing"],
            True,
        ),
        (
            "systematic-debugging",
            "Diagnóstico por causa-raiz em falhas reproduzíveis antes de propor patch.",
            "## Depuração Sistemática\n1. Reproduza o bug com entrada mínima.\n2. Isole o ponto exato de divergência de fuso horário.\n3. Verifique efeitos colaterais em testes vizinhos.\n" * 10,
            ["auth", "debugging"],
            True,
        ),
        (
            "verification-before-completion",
            "Exige evidência real de testes e lint antes de declarar conclusão.",
            "## Verificação\nExecute pytest e ruff completos e cite a saída real antes de encerrar.",
            ["quality"],
            False,
        ),
        (
            "security-audit-checklist",
            "Checklist de segurança para fluxos de autenticação e tokens.",
            "## Auditoria de Auth\nVerifique entropia do token, uso único, expiração UTC e ausência de vazamento em logs.",
            ["security"],
            False,
        ),
        (
            "frontend-design",
            "Direção visual e acessibilidade para telas web.",
            "## Direção Visual\nMantenha contraste AA, hierarquia clara e estados acessíveis.",
            ["ui"],
            False,
        ),
    ]
    for name, desc, body, tags, enable in skills_data:
        skl = repo.create_skill(
            Skill(
                name=name,
                description=desc,
                body_markdown=body,
                tags=tags,
                repo_url="https://github.com/obra/superpowers",
                skill_path=f"skills/{name}/SKILL.md",
                commit_sha="9f8e7d6",
                license="MIT",
                review_state=LifecycleState.APPROVED,
                reviewed_by="human",
            )
        )
        if enable:
            repo.set_project_skill(
                ProjectSkill(project_id=project.id, skill_id=skl.id, enabled=True, approved_by="human")
            )

    return project.id, stage.id


if __name__ == "__main__":
    prj_id, stg_id = seed_user_management_api()
    print(f"Seed pronto: project_id={prj_id}, stage_id={stg_id}")
