"""Serviços de governança: validação de segredos, desambiguação, aprovação, diff e verificação de hashes."""

from __future__ import annotations

import copy
import sqlite3
from pathlib import Path

from cockpit import COMPILER_VERSION, SCHEMA_VERSION
from cockpit.domain.enums import (
    CandidateStatus,
    ContextItemType,
    ContextRelationType,
    ContextSufficiency,
    EvidenceRelationType,
    EvidenceSourceType,
    LifecycleState,
    PackageStatus,
    RouteType,
    SelectionDecision,
    ServiceStatus,
    VerificationState,
)
from cockpit.domain.models import (
    ContextItem,
    ContextItemEvidence,
    Decision,
    DiscoveredCandidate,
    Evidence,
    Outcome,
    Package,
    PackageDiff,
    PackageItem,
    Project,
    ServiceResult,
    Stage,
    utc_now_iso,
)
from cockpit.domain.security import compute_content_hash, compute_file_sha256, detect_secrets
from cockpit.export.renderer import render_package_markdown
from cockpit.ingestion.manifest_scanner import (
    extract_manifest_selector_excerpt,
    infer_manifest_selector,
)
from cockpit.ingestion.manifest_scanner import scan_project_manifests as _scan_manifests
from cockpit.repositories.store import CockpitRepository
from cockpit.services.compiler import ContextCompiler


class GovernanceService:
    """Orquestra ações governadas do núcleo retornando envelopes estruturados."""

    def __init__(self, repo: CockpitRepository, compiler: ContextCompiler | None = None) -> None:
        self.repo = repo
        self.compiler = compiler or ContextCompiler(repo)

    def register_project(self, project: Project) -> ServiceResult[Project]:
        """Cadastra projeto após checar preventivamente por segredos."""
        findings = detect_secrets(
            {"name": project.name, "north_star": project.north_star, "description": project.description},
            "project",
        )
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado no projeto. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )
        saved = self.repo.create_project(project)
        return ServiceResult(status=ServiceStatus.OK, message="Projeto cadastrado.", data=saved)

    def register_stage(self, stage: Stage) -> ServiceResult[Stage]:
        """Cadastra etapa validando pertencimento ao projeto, etapa-pai e ausência de segredos."""
        if not self.repo.get_project(stage.project_id):
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {stage.project_id}",
            )
        if stage.parent_stage_id:
            parent = self.repo.get_stage(stage.parent_stage_id)
            if not parent or parent.project_id != stage.project_id:
                return ServiceResult(
                    status=ServiceStatus.INVALID_INPUT,
                    message="A etapa-pai deve existir e pertencer ao mesmo projeto.",
                )
        findings = detect_secrets(
            {
                "title": stage.title,
                "objective": stage.objective,
                "scope": stage.scope,
                "done_criteria": stage.done_criteria,
            },
            "stage",
        )
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado na etapa. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )
        saved = self.repo.create_stage(stage)
        return ServiceResult(status=ServiceStatus.OK, message="Etapa cadastrada.", data=saved)

    def register_decision(self, decision: Decision) -> ServiceResult[Decision]:
        """Cadastra decisão validando projeto, pertencimento da etapa e ausência de segredos."""
        if not self.repo.get_project(decision.project_id):
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {decision.project_id}",
            )
        if decision.stage_id:
            stage = self.repo.get_stage(decision.stage_id)
            if not stage or stage.project_id != decision.project_id:
                return ServiceResult(
                    status=ServiceStatus.INVALID_INPUT,
                    message="A etapa informada deve existir e pertencer ao mesmo projeto da decisão.",
                )
        findings = detect_secrets(
            {
                "statement": decision.statement,
                "rationale": decision.rationale,
                "scope": decision.scope,
                "author": decision.author,
            },
            "decision",
        )
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado na decisão. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )
        saved = self.repo.create_decision(decision)
        return ServiceResult(status=ServiceStatus.OK, message="Decisão cadastrada.", data=saved)

    def register_context_item(self, item: ContextItem) -> ServiceResult[ContextItem]:
        """Salva um item de contexto após checar pertencimento da etapa e segredos."""
        if item.stage_id:
            stage = self.repo.get_stage(item.stage_id)
            if not stage or stage.project_id != item.project_id:
                return ServiceResult(
                    status=ServiceStatus.INVALID_INPUT,
                    message="A etapa informada deve existir e pertencer ao mesmo projeto do item.",
                )
        findings = detect_secrets(
            {"title": item.title, "payload": item.payload, "author": item.author},
            f"context_item.{item.title}",
        )
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado no payload. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )
        saved = self.repo.create_context_item(item)
        return ServiceResult(status=ServiceStatus.OK, message="Item cadastrado.", data=saved)

    def resolve_item_by_title(self, project_id: str, title: str) -> ServiceResult[ContextItem]:
        """Resolve item por título sem jamais mutar em caso de ambiguidade."""
        matches = self.repo.find_context_items_by_title(project_id, title)
        if not matches:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Nenhum item encontrado com título '{title}'.",
            )
        if len(matches) > 1:
            return ServiceResult(
                status=ServiceStatus.AMBIGUOUS,
                message=f"Múltiplos itens encontrados com título '{title}'. Desambigue pelo ID.",
                details={"candidate_ids": [m.id for m in matches]},
            )
        return ServiceResult(status=ServiceStatus.OK, message="Item localizado.", data=matches[0])

    @staticmethod
    def _resolve_local_evidence_path(ev: Evidence) -> Path | None:
        """Resolve o caminho de uma evidência local garantindo contenção em source_root."""
        try:
            if ev.source_root:
                root = Path(ev.source_root).resolve(strict=True)
                path = (root / ev.locator).resolve(strict=True)
                if not path.is_relative_to(root) or not path.is_file():
                    return None
                return path
            path = Path(ev.locator)
            return path if path.is_file() else None
        except OSError:
            return None

    def verify_local_sources(self, project_id: str) -> ServiceResult[list[str]]:
        """Revalida evidências locais (por trecho quando há selector+excerpt_hash; arquivo inteiro caso contrário)."""
        evidences = self.repo.list_evidence(project_id)
        flagged_item_ids: list[str] = []

        for ev in evidences:
            if ev.source_type != EvidenceSourceType.LOCAL_FILE or not ev.content_hash:
                continue
            path = self._resolve_local_evidence_path(ev)
            if path is None:
                source_changed = True
            elif ev.selector and ev.excerpt_hash:
                _, _, current_excerpt_hash = extract_manifest_selector_excerpt(
                    path, ev.locator, ev.selector
                )
                source_changed = (current_excerpt_hash is None) or (
                    current_excerpt_hash != ev.excerpt_hash
                )
            else:
                try:
                    source_changed = compute_file_sha256(str(path)) != ev.content_hash
                except OSError:
                    source_changed = True

            if source_changed:
                links = self.repo.list_evidence_links_for_evidence(ev.id)
                for link in links:
                    if link.context_item_id:
                        ci = self.repo.get_context_item(link.context_item_id)
                        if ci is None or ci.lifecycle_state in (
                            LifecycleState.REVOKED,
                            LifecycleState.SUPERSEDED,
                        ):
                            continue
                        self.repo.update_context_item_state(
                            link.context_item_id, lifecycle_state=LifecycleState.REVIEW_REQUIRED
                        )
                        flagged_item_ids.append(link.context_item_id)
                    elif link.decision_id:
                        dec = self.repo.get_decision(link.decision_id)
                        if dec is None or dec.lifecycle_state in (
                            LifecycleState.REVOKED,
                            LifecycleState.SUPERSEDED,
                        ):
                            continue
                        self.repo.update_decision_state(
                            link.decision_id, lifecycle_state=LifecycleState.REVIEW_REQUIRED
                        )
                        flagged_item_ids.append(link.decision_id)

        status = ServiceStatus.STALE_SOURCE if flagged_item_ids else ServiceStatus.OK
        message = (
            f"{len(flagged_item_ids)} item(ns) marcados como review_required por alteração de fonte."
            if flagged_item_ids
            else "Todas as fontes locais verificadas estão íntegras."
        )
        return ServiceResult(status=status, message=message, data=flagged_item_ids)

    def confirm_item_evidence_revalidation(
        self, item_id: str, *, actor: str = "human"
    ) -> ServiceResult[ContextItem]:
        """Confirma 'Continua válido' somente se o trecho original permanecer igual (ADR-016)."""
        item = self.repo.get_context_item(item_id)
        if not item:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Item não encontrado: {item_id}",
            )
        if item.lifecycle_state in (LifecycleState.REVOKED, LifecycleState.SUPERSEDED):
            return ServiceResult(
                status=ServiceStatus.CONFLICT,
                message=f"Não é possível revalidar item em estado '{item.lifecycle_state.value}'.",
            )

        evidences = self.repo.list_evidence_for_context_item(item_id)
        evidence_updates: list[tuple[str, str | None, str | None, str | None]] = []

        for ev in evidences:
            if ev.source_type != EvidenceSourceType.LOCAL_FILE:
                continue
            path = self._resolve_local_evidence_path(ev)
            if path is None:
                return ServiceResult(
                    status=ServiceStatus.CONFLICT,
                    message=f"Arquivo-fonte '{ev.locator}' não encontrado. Substitua o item em vez de confirmar.",
                    details={
                        "reason": "file_not_found",
                        "evidence_id": ev.id,
                        "locator": ev.locator,
                        "before": ev.notes,
                        "after": None,
                    },
                )
            if ev.selector and ev.excerpt_hash:
                current_file_hash, current_excerpt, current_excerpt_hash = (
                    extract_manifest_selector_excerpt(path, ev.locator, ev.selector)
                )
                if current_excerpt_hash is None:
                    return ServiceResult(
                        status=ServiceStatus.CONFLICT,
                        message=(
                            f"O trecho '{ev.selector}' não existe mais em '{ev.locator}'. "
                            "Substitua o item para preservar o histórico."
                        ),
                        details={
                            "reason": "selector_not_found",
                            "evidence_id": ev.id,
                            "selector": ev.selector,
                            "before": ev.notes,
                            "after": None,
                        },
                    )
                if current_excerpt_hash != ev.excerpt_hash:
                    return ServiceResult(
                        status=ServiceStatus.CONFLICT,
                        message=(
                            f"O trecho '{ev.selector}' mudou em '{ev.locator}'. "
                            "Promova ou crie um item substituto em vez de confirmar o antigo."
                        ),
                        details={
                            "reason": "excerpt_changed",
                            "evidence_id": ev.id,
                            "selector": ev.selector,
                            "before": ev.notes,
                            "after": current_excerpt,
                        },
                    )
                evidence_updates.append(
                    (ev.id, current_file_hash, current_excerpt_hash, ev.content_hash)
                )
            else:
                # Se a evidência veio do manifest_scanner mas não pôde receber backfill de excerpt_hash
                # (ex.: rescan pré-migração sobrescreveu discovered_candidates), validamos contra evidence.notes
                # tanto em itens não editados ("Trecho extraído: ") quanto editados ("Trecho original: ").
                if ev.verification_method == "manifest_scanner_v1":
                    orig_excerpt: str | None = None
                    if "Trecho extraído: " in ev.notes:
                        orig_excerpt = ev.notes.split("Trecho extraído: ", 1)[1]
                    elif "Trecho original: " in ev.notes:
                        orig_excerpt = ev.notes.split("Trecho original: ", 1)[1]
                    if orig_excerpt is not None:
                        inferred_sel = infer_manifest_selector(ev.locator, item.title, orig_excerpt)
                        if inferred_sel:
                            _, current_excerpt, _ = extract_manifest_selector_excerpt(
                                path, ev.locator, inferred_sel
                            )
                            if current_excerpt != orig_excerpt:
                                return ServiceResult(
                                    status=ServiceStatus.CONFLICT,
                                    message=(
                                        f"O trecho original em '{ev.locator}' mudou ou foi removido. "
                                        "Substitua ou aposente o item em vez de confirmar o antigo."
                                    ),
                                    details={
                                        "reason": "excerpt_changed",
                                        "evidence_id": ev.id,
                                        "selector": inferred_sel,
                                        "before": orig_excerpt,
                                        "after": current_excerpt,
                                    },
                                )
                try:
                    current_file_hash = compute_file_sha256(str(path))
                except OSError:
                    return ServiceResult(
                        status=ServiceStatus.CONFLICT,
                        message=f"Não foi possível ler '{ev.locator}' para revalidação.",
                        details={"reason": "file_unreadable", "evidence_id": ev.id},
                    )
                evidence_updates.append((ev.id, current_file_hash, None, ev.content_hash))

        updated = self.repo.revalidate_item_evidence_atomic(
            item_id=item.id,
            evidence_updates=evidence_updates,
            actor=actor,
        )
        return ServiceResult(
            status=ServiceStatus.OK,
            message="Evidência confirmada e item restaurado para aprovado.",
            data=updated,
            details={"revalidated_evidence_count": len(evidence_updates), "actor": actor},
        )

    def retire_context_item(
        self, item_id: str, *, rationale: str, actor: str = "human"
    ) -> ServiceResult[ContextItem]:
        """Aposenta um item com justificativa humana, preservando histórico e destravando compilação (ADR-016)."""
        clean_rationale = rationale.strip()
        if not clean_rationale:
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Justificativa curta é obrigatória para aposentar um item.",
            )
        findings = detect_secrets({"rationale": clean_rationale, "actor": actor}, "retire_item")
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado na justificativa. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )

        item = self.repo.get_context_item(item_id)
        if not item:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Item não encontrado: {item_id}",
            )
        if item.lifecycle_state in (LifecycleState.SUPERSEDED, LifecycleState.REVOKED):
            return ServiceResult(
                status=ServiceStatus.CONFLICT,
                message=f"Item já está em estado '{item.lifecycle_state.value}'.",
            )

        successor = ContextItem(
            project_id=item.project_id,
            stage_id=item.stage_id,
            item_type=ContextItemType.NARRATIVE_SUMMARY,
            title=f"Aposentadoria: {item.title}",
            payload={
                "retired_item_id": item.id,
                "retired_title": item.title,
                "rationale": clean_rationale,
            },
            scope=item.scope,
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.NOT_APPLICABLE,
            mandatory=False,
            author=actor,
            supersedes_id=item.id,
        )
        saved = self.repo.retire_context_item_atomic(
            retired_item_id=item.id,
            successor_item=successor,
        )
        return ServiceResult(
            status=ServiceStatus.OK,
            message="Item aposentado com justificativa registrada e histórico preservado.",
            data=saved,
            details={"retired_item_id": item.id, "successor_item_id": saved.id},
        )

    def approve_and_freeze_package(
        self,
        *,
        stage_id: str,
        route: RouteType,
        budget_limit: int,
        rationale: str,
        actor: str = "human",
        target_harness: str | None = None,
        optional_overrides: dict[str, SelectionDecision] | None = None,
        expected_compilation_fingerprint: str | None = None,
        idempotency_key: str | None = None,
    ) -> ServiceResult[Package]:
        """Revalida fontes, confere fingerprint/idempotência e congela snapshot + mini-ADR atomicamente."""
        if not rationale.strip():
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Justificativa curta (rationale) é obrigatória para aprovação.",
            )

        request_fingerprint = compute_content_hash(
            {
                "stage_id": stage_id,
                "route": route.value,
                "budget_limit": budget_limit,
                "rationale": rationale.strip(),
                "actor": actor,
                "target_harness": target_harness,
                "optional_overrides": {
                    k: v.value for k, v in sorted((optional_overrides or {}).items())
                },
                "expected_compilation_fingerprint": expected_compilation_fingerprint,
            }
        )

        # Verificação de idempotência antes de criar novo pacote
        if idempotency_key:
            existing = self.repo.get_approval_idempotency(idempotency_key)
            if existing is not None:
                prev_fp, prev_pkg_id = existing
                if prev_fp == request_fingerprint:
                    prev_pkg = self.repo.get_package(prev_pkg_id)
                    if prev_pkg:
                        return ServiceResult(
                            status=ServiceStatus.OK,
                            message=f"Aprovação idempotente: retornando pacote existente v{prev_pkg.version}.",
                            data=prev_pkg,
                            details={"idempotent_replay": True},
                        )
                return ServiceResult(
                    status=ServiceStatus.CONFLICT,
                    message="Idempotency-Key já utilizada com conteúdo diferente.",
                    details={"idempotency_key": idempotency_key},
                )

        stage = self.repo.get_stage(stage_id)
        if not stage:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Etapa não encontrada: {stage_id}",
            )

        # Revalida fontes locais imediatamente antes da recompilação final
        self.verify_local_sources(stage.project_id)

        compiled = self.compiler.compile_route(
            stage_id,
            route,
            budget_limit,
            target_harness=target_harness,
            optional_overrides=optional_overrides,
        )

        if (
            expected_compilation_fingerprint is not None
            and compiled.compilation_fingerprint != expected_compilation_fingerprint
        ):
            return ServiceResult(
                status=ServiceStatus.STALE_SOURCE,
                message="As entradas ou fontes mudaram desde a compilação revisada. Recompile e revise antes de aprovar.",
                details={
                    "expected_compilation_fingerprint": expected_compilation_fingerprint,
                    "current_compilation_fingerprint": compiled.compilation_fingerprint,
                },
            )

        if not compiled.can_approve or compiled.status in (
            ServiceStatus.NOT_FOUND,
            ServiceStatus.OVER_BUDGET,
            ServiceStatus.CONFLICT,
            ServiceStatus.STALE_SOURCE,
            ServiceStatus.INVALID_INPUT,
            ServiceStatus.APPROVAL_REQUIRED,
        ):
            return ServiceResult(
                status=compiled.status if compiled.status != ServiceStatus.OK else ServiceStatus.CONFLICT,
                message="Aprovação bloqueada pelos guardrails determinísticos.",
                details={
                    "blocking_reasons": compiled.blocking_reasons,
                    "can_approve": compiled.can_approve,
                },
            )

        approved_at = utc_now_iso()
        approval_meta = {
            "actor": actor,
            "approved_at": approved_at,
            "rationale": rationale,
        }

        # Congela diretamente a partir do snapshot já compilado (sem reler tabelas no SQLite)
        snapshot = copy.deepcopy(compiled.snapshot)
        snapshot["approval"] = approval_meta
        content_hash = compiled.content_hash
        markdown_render = render_package_markdown(snapshot)

        overrides_list = [
            {"entity_id": k, "decision": v.value} for k, v in (optional_overrides or {}).items()
        ]
        version = self.repo.next_package_version(stage_id)
        package = Package(
            stage_id=stage_id,
            version=version,
            route=route,
            schema_version=SCHEMA_VERSION,
            compiler_version=COMPILER_VERSION,
            budget_limit=budget_limit,
            fixed_tokens=compiled.fixed_tokens,
            required_tokens=compiled.required_tokens,
            estimated_tokens=compiled.estimated_tokens,
            estimator=compiled.estimator,
            precision=compiled.precision,
            status=PackageStatus.APPROVED,
            snapshot=snapshot,
            markdown_render=markdown_render,
            content_hash=content_hash,
            approved_by=actor,
            approved_at=approved_at,
            approval_rationale=rationale,
            overrides=overrides_list,
        )
        pkg_items = [
            PackageItem(
                package_id=package.id,
                entity_type=c.entity_type,
                entity_id=c.entity_id,
                decision=c.decision,
                included_level=c.included_level,
                reason_code=c.reason_code,
                reason_text=c.reason_text,
                estimated_tokens=c.estimated_tokens,
            )
            for c in compiled.candidates
        ]
        mini_adr = Decision(
            project_id=stage.project_id,
            stage_id=stage.id,
            statement=f"Aprovado pacote v{version} ({route.value}) para etapa '{stage.title}'.",
            rationale=rationale,
            scope=stage.scope,
            author=actor,
            lifecycle_state=LifecycleState.APPROVED,
            package_id=package.id,
        )
        try:
            saved_pkg, _ = self.repo.save_approved_package_with_decision(
                package,
                pkg_items,
                mini_adr,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
            )
        except sqlite3.IntegrityError:
            if idempotency_key:
                existing = self.repo.get_approval_idempotency(idempotency_key)
                if existing is not None:
                    prev_fp, prev_pkg_id = existing
                    if prev_fp == request_fingerprint:
                        prev_pkg = self.repo.get_package(prev_pkg_id)
                        if prev_pkg:
                            return ServiceResult(
                                status=ServiceStatus.OK,
                                message=f"Aprovação idempotente concorrente: retornando pacote existente v{prev_pkg.version}.",
                                data=prev_pkg,
                                details={"idempotent_replay": True},
                            )
                    return ServiceResult(
                        status=ServiceStatus.CONFLICT,
                        message="Idempotency-Key já utilizada concorrentemente com conteúdo diferente.",
                        details={"idempotency_key": idempotency_key},
                    )
            raise

        return ServiceResult(
            status=ServiceStatus.OK,
            message=f"Pacote v{version} aprovado e congelado com sucesso.",
            data=saved_pkg,
        )

    def diff_packages(self, previous_package_id: str, current_package_id: str) -> ServiceResult[PackageDiff]:
        """Calcula diferenças determinísticas entre dois snapshots de pacotes."""
        prev = self.repo.get_package(previous_package_id)
        curr = self.repo.get_package(current_package_id)
        if not prev or not curr:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message="Um ou ambos os pacotes não foram encontrados para diff.",
            )

        prev_sel = {x["entity_id"]: x for x in prev.snapshot.get("selection", {}).get("included", [])}
        curr_sel = {x["entity_id"]: x for x in curr.snapshot.get("selection", {}).get("included", [])}

        prev_hashes = self._extract_snapshot_hashes(prev.snapshot)
        curr_hashes = self._extract_snapshot_hashes(curr.snapshot)

        added = sorted(set(curr_sel) - set(prev_sel))
        removed = sorted(set(prev_sel) - set(curr_sel))
        common = sorted(set(prev_sel) & set(curr_sel))

        changed_hash = [
            eid for eid in common if prev_hashes.get(eid) and curr_hashes.get(eid) and prev_hashes[eid] != curr_hashes[eid]
        ]
        level_changed = [
            {
                "entity_id": eid,
                "from_level": str(prev_sel[eid].get("level")),
                "to_level": str(curr_sel[eid].get("level")),
            }
            for eid in common
            if prev_sel[eid].get("level") != curr_sel[eid].get("level")
        ]

        return ServiceResult(
            status=ServiceStatus.OK,
            message="Diff calculado com sucesso.",
            data=PackageDiff(
                previous_package_id=previous_package_id,
                current_package_id=current_package_id,
                added=added,
                removed=removed,
                changed_hash=changed_hash,
                level_changed=level_changed,
            ),
        )

    def revoke_decision(self, decision_id: str, rationale: str) -> ServiceResult[Decision]:
        """Revoga uma decisão com justificativa obrigatória preservando histórico e snapshots."""
        clean_rationale = rationale.strip()
        if not clean_rationale:
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Justificativa é obrigatória para revogar uma decisão.",
            )
        findings = detect_secrets(clean_rationale, "decision.revocation_rationale")
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado na justificativa de revogação. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )
        existing = self.repo.get_decision(decision_id)
        if not existing:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Decisão não encontrada: {decision_id}",
            )
        updated = self.repo.revoke_decision(decision_id, clean_rationale, utc_now_iso())
        return ServiceResult(
            status=ServiceStatus.OK,
            message="Decisão revogada com histórico preservado.",
            data=updated,
        )

    def record_outcome(self, outcome: Outcome) -> ServiceResult[Outcome]:
        """Registra resultado pós-execução mantendo separação entre estimativa e consumo real."""
        pkg = self.repo.get_package(outcome.package_id)
        if not pkg:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Pacote não encontrado: {outcome.package_id}",
            )
        findings = detect_secrets(
            {
                "harness": outcome.harness,
                "measurement_source": outcome.measurement_source,
                "tests_summary": outcome.tests_summary,
                "task_label": outcome.task_label,
                "alternative_route_note": outcome.alternative_route_note,
                "missing_context": outcome.missing_context,
                "unnecessary_context": outcome.unnecessary_context,
                "rework_notes": outcome.rework_notes,
            },
            "outcome",
        )
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado no registro de resultado. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )
        saved = self.repo.create_outcome(outcome)
        return ServiceResult(status=ServiceStatus.OK, message="Resultado registrado.", data=saved)

    def get_project_metrics(self, project_id: str) -> ServiceResult[dict]:
        """Consolida métricas reais da Seção 17 (Eficiência, Suficiência e Governança) sem score inventado."""
        project = self.repo.get_project(project_id)
        if not project:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {project_id}",
            )

        stages = self.repo.list_stages(project_id)
        items = self.repo.list_context_items(project_id)
        decisions = self.repo.list_decisions(project_id)
        evidences = self.repo.list_evidence(project_id)

        all_packages: list[Package] = []
        all_outcomes: list[Outcome] = []
        for stg in stages:
            pkgs = self.repo.list_packages_for_stage(stg.id)
            all_packages.extend(pkgs)
            for pkg in pkgs:
                all_outcomes.extend(self.repo.list_outcomes(pkg.id))

        pkg_by_id = {p.id: p for p in all_packages}
        avg_estimated = (
            round(sum(p.estimated_tokens for p in all_packages) / len(all_packages), 1)
            if all_packages
            else 0.0
        )
        measured_outcomes = [o for o in all_outcomes if o.actual_tokens is not None]
        avg_actual = (
            round(
                sum(o.actual_tokens or 0 for o in measured_outcomes) / len(measured_outcomes), 1
            )
            if measured_outcomes
            else None
        )
        paired_avg_estimated = (
            round(
                sum(
                    pkg_by_id[o.package_id].estimated_tokens
                    for o in measured_outcomes
                    if o.package_id in pkg_by_id
                )
                / len(measured_outcomes),
                1,
            )
            if measured_outcomes
            else None
        )
        timed_outcomes = [o for o in all_outcomes if o.prep_time_minutes is not None]
        avg_prep_time = (
            round(
                sum(o.prep_time_minutes or 0.0 for o in timed_outcomes) / len(timed_outcomes), 2
            )
            if timed_outcomes
            else None
        )
        success_count = sum(1 for o in all_outcomes if o.result.value == "success")
        partial_count = sum(1 for o in all_outcomes if o.result.value == "partial")
        missing_count = sum(1 for o in all_outcomes if o.missing_context.strip())
        unnecessary_count = sum(1 for o in all_outcomes if o.unnecessary_context.strip())
        sufficient_count = sum(
            1 for o in all_outcomes if o.context_sufficiency == ContextSufficiency.SUFFICIENT
        )
        insufficient_count = sum(
            1 for o in all_outcomes if o.context_sufficiency == ContextSufficiency.INSUFFICIENT
        )
        not_assessed_count = sum(
            1 for o in all_outcomes if o.context_sufficiency == ContextSufficiency.NOT_ASSESSED
        )
        assessed_count = sufficient_count + insufficient_count
        sufficiency_rate_pct = (
            round((sufficient_count / assessed_count) * 100, 1) if assessed_count > 0 else None
        )

        review_required_items = sum(
            1 for i in items if i.lifecycle_state == LifecycleState.REVIEW_REQUIRED
        )
        pending_items = sum(
            1
            for i in items
            if i.lifecycle_state in (LifecycleState.CAPTURED, LifecycleState.IN_REVIEW)
        )
        relations = self.repo.list_relations(project_id)
        conflicts_count = sum(
            1 for r in relations if r.relation_type == ContextRelationType.CONTRADICTS
        )
        overrides_total = sum(len(p.overrides) for p in all_packages)

        metrics = {
            "efficiency": {
                "packages_approved": len(all_packages),
                "avg_package_estimated_tokens": avg_estimated,
                "paired_avg_estimated_tokens": paired_avg_estimated,
                "measured_outcomes_count": len(measured_outcomes),
                "avg_harness_actual_tokens": avg_actual,
                "avg_prep_time_minutes": avg_prep_time,
                "total_human_overrides": overrides_total,
            },
            "sufficiency": {
                "outcomes_recorded": len(all_outcomes),
                "success_count": success_count,
                "partial_count": partial_count,
                "missing_context_reports": missing_count,
                "unnecessary_context_reports": unnecessary_count,
                "sufficient_count": sufficient_count,
                "insufficient_count": insufficient_count,
                "not_assessed_count": not_assessed_count,
                "assessed_count": assessed_count,
                "sufficiency_rate_pct": sufficiency_rate_pct,
            },
            "governance": {
                "total_context_items": len(items),
                "review_required_items": review_required_items,
                "pending_items": pending_items,
                "conflicts_count": conflicts_count,
                "total_decisions": len(decisions),
                "total_evidence": len(evidences),
            },
        }
        return ServiceResult(status=ServiceStatus.OK, message="Métricas consolidadas.", data=metrics)

    # --- Marco 4A: Bootstrap Determinístico (ADR-013 e ADR-014) ---

    def set_project_source_root(self, project_id: str, root_dir: str | Path) -> ServiceResult[Project]:
        """Registra a pasta raiz autorizada do projeto após validar existência e ausência de segredos."""
        if not self.repo.get_project(project_id):
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {project_id}",
            )
        raw_str = str(root_dir).strip()
        if not raw_str:
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Informe um diretório raiz válido.",
            )
        findings = detect_secrets(raw_str, "project.source_root")
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado no caminho informado.",
                details={"findings": rules},
            )
        try:
            resolved = Path(raw_str).resolve(strict=True)
        except OSError:
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message=f"Diretório não encontrado: {raw_str}",
            )
        if not resolved.is_dir():
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message=f"O caminho informado não é um diretório: {raw_str}",
            )
        updated = self.repo.update_project_source_root(project_id, str(resolved))
        return ServiceResult(
            status=ServiceStatus.OK,
            message="Pasta raiz autorizada registrada com sucesso.",
            data=updated,
        )

    def scan_registered_project_manifests(
        self, project_id: str
    ) -> ServiceResult[list[DiscoveredCandidate]]:
        """Executa leitura read-only usando exclusivamente a pasta raiz autorizada do projeto."""
        project = self.repo.get_project(project_id)
        if not project:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {project_id}",
            )
        if not project.source_root:
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Nenhuma pasta autorizada registrada para este projeto. Defina source_root primeiro.",
            )
        return self.scan_project_manifests(project_id, project.source_root)

    def list_candidates_for_review(
        self,
        project_id: str,
        *,
        stage_id: str | None = None,
        status: CandidateStatus = CandidateStatus.SUGGESTED,
        limit: int = 5,
    ) -> ServiceResult[dict]:
        """Lista até `limit` candidatos priorizando os ligados à etapa ativa, mais resumo para meta do 4A."""
        if not self.repo.get_project(project_id):
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {project_id}",
            )
        all_candidates = self.repo.list_discovered_candidates(project_id)
        durations = [
            c.review_duration_seconds
            for c in all_candidates
            if c.review_duration_seconds is not None
        ]
        summary = {
            "total": len(all_candidates),
            "suggested": sum(1 for c in all_candidates if c.status == CandidateStatus.SUGGESTED),
            "promoted": sum(1 for c in all_candidates if c.status == CandidateStatus.PROMOTED),
            "promoted_with_supporting_evidence": sum(
                1
                for c in all_candidates
                if c.status == CandidateStatus.PROMOTED and not c.payload_edited
            ),
            "dismissed": sum(1 for c in all_candidates if c.status == CandidateStatus.DISMISSED),
            "edited_count": sum(1 for c in all_candidates if c.was_edited),
            "avg_review_seconds": round(sum(durations) / len(durations), 1) if durations else None,
        }

        filtered = [c for c in all_candidates if c.status == status]
        stage_scope: set[str] = set()
        if stage_id:
            stage = self.repo.get_stage(stage_id)
            if stage and stage.project_id == project_id:
                stage_scope = {s.lower() for s in stage.scope}

        def _priority_key(cand: DiscoveredCandidate) -> tuple[int, str, str]:
            cand_scope = {s.lower() for s in cand.scope}
            matches_stage = 0 if (stage_scope and bool(stage_scope & cand_scope)) else 1
            return (matches_stage, cand.relative_path, cand.title)

        filtered.sort(key=_priority_key)
        batch = filtered[: max(1, min(limit, 5))]
        return ServiceResult(
            status=ServiceStatus.OK,
            message=f"{len(batch)} candidato(s) no lote de revisão.",
            data={
                "items": [c.model_dump() for c in batch],
                "remaining_in_status": max(0, len(filtered) - len(batch)),
                "summary": summary,
            },
        )

    def scan_project_manifests(
        self, project_id: str, root_dir: str | Path
    ) -> ServiceResult[list[DiscoveredCandidate]]:
        """Executa leitura read-only de pyproject.toml e package.json gravando apenas em discovered_candidates."""
        if not self.repo.get_project(project_id):
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Projeto não encontrado: {project_id}",
            )
        try:
            report = _scan_manifests(project_id, root_dir)
        except (OSError, ValueError) as exc:
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message=f"Diretório inválido para varredura: {exc}",
            )

        persisted = [self.repo.upsert_discovered_candidate(c) for c in report.candidates]
        return ServiceResult(
            status=ServiceStatus.OK,
            message=f"{len(persisted)} candidato(s) processado(s) no inventário estrutural.",
            data=persisted,
            details={
                "source_root": report.source_root,
                "skipped_files": report.skipped_files,
                "secret_blocked": report.secret_blocked,
            },
        )

    def promote_candidate(
        self,
        candidate_id: str,
        *,
        stage_id: str | None = None,
        title: str | None = None,
        payload: dict | None = None,
        scope: list[str] | None = None,
        mandatory: bool = False,
        author: str = "human",
        review_duration_seconds: float | None = None,
    ) -> ServiceResult[ContextItem]:
        """Promove um candidato individual para context_items (approved + unverified) com Evidence vinculada."""
        cand = self.repo.get_discovered_candidate(candidate_id)
        if not cand:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Candidato não encontrado: {candidate_id}",
            )
        if cand.status != CandidateStatus.SUGGESTED:
            existing_item = (
                self.repo.get_context_item(cand.promoted_item_id) if cand.promoted_item_id else None
            )
            return ServiceResult(
                status=ServiceStatus.CONFLICT,
                message=f"Somente candidatos com status 'suggested' podem ser promovidos (atual: {cand.status.value}).",
                data=existing_item,
            )

        final_title = title.strip() if title is not None else cand.title
        final_payload = payload if payload is not None else cand.payload
        final_scope = scope if scope is not None else cand.scope
        payload_edited = final_payload != cand.payload
        was_edited = (
            final_title != cand.title
            or payload_edited
            or final_scope != cand.scope
        )
        previous_item_id = cand.promoted_item_id
        prev_item = self.repo.get_context_item(previous_item_id) if previous_item_id else None
        effective_stage_id = stage_id if stage_id is not None else (prev_item.stage_id if prev_item else None)
        effective_mandatory = mandatory or (prev_item.mandatory if prev_item else False)

        item = ContextItem(
            project_id=cand.project_id,
            stage_id=effective_stage_id,
            item_type=cand.candidate_type,
            title=final_title,
            payload=final_payload,
            scope=final_scope,
            lifecycle_state=LifecycleState.APPROVED,
            verification_state=VerificationState.UNVERIFIED,
            mandatory=effective_mandatory,
            author=author,
            supersedes_id=previous_item_id,
        )
        # Validações antes da transação atômica (mesmas regras de register_context_item)
        if item.stage_id:
            stage = self.repo.get_stage(item.stage_id)
            if not stage or stage.project_id != item.project_id:
                return ServiceResult(
                    status=ServiceStatus.INVALID_INPUT,
                    message="A etapa informada deve existir e pertencer ao mesmo projeto do item.",
                )
        findings = detect_secrets(
            {"title": item.title, "payload": item.payload, "author": item.author},
            f"context_item.{item.title}",
        )
        if findings:
            rules = [f"{f.rule_name} ({f.field_path})" for f in findings]
            return ServiceResult(
                status=ServiceStatus.INVALID_INPUT,
                message="Possível segredo detectado no payload. Remova credenciais antes de salvar.",
                details={"findings": rules},
            )

        ev_relation = (
            EvidenceRelationType.DERIVED_FROM if payload_edited else EvidenceRelationType.SUPPORTS
        )
        ev_notes = (
            f"Derivado com edição de conteúdo pelo humano (não conta como SUPPORTS). Trecho original: {cand.excerpt}"
            if payload_edited
            else f"Trecho extraído: {cand.excerpt}"
        )
        selector = infer_manifest_selector(cand.relative_path, cand.title, cand.excerpt)
        ev = Evidence(
            project_id=cand.project_id,
            source_type=EvidenceSourceType.LOCAL_FILE,
            locator=cand.relative_path,
            source_root=cand.source_root,
            content_hash=cand.source_hash,
            verification_method="manifest_scanner_v1",
            notes=ev_notes,
            selector=selector,
            excerpt_hash=cand.excerpt_hash if selector else None,
        )
        link = ContextItemEvidence(
            evidence_id=ev.id,
            context_item_id=item.id,
            relation_type=ev_relation,
        )
        saved_item, saved_ev = self.repo.promote_candidate_atomic(
            candidate_id=cand.id,
            item=item,
            evidence=ev,
            link=link,
            previous_item_id=previous_item_id,
            was_edited=was_edited,
            payload_edited=payload_edited,
            review_duration_seconds=review_duration_seconds,
        )
        return ServiceResult(
            status=ServiceStatus.OK,
            message=(
                "Candidato promovido com conteúdo editado (relação DERIVED_FROM; fora da meta SUPPORTS)."
                if payload_edited
                else "Candidato promovido com evidência vinculada (verification_state = unverified)."
            ),
            data=saved_item,
            details={
                "evidence_id": saved_ev.id,
                "was_edited": was_edited,
                "payload_edited": payload_edited,
                "evidence_relation": ev_relation.value,
                "counts_toward_provenance_goal": not payload_edited,
            },
        )

    def dismiss_candidate(
        self, candidate_id: str, *, review_duration_seconds: float | None = None
    ) -> ServiceResult[DiscoveredCandidate]:
        """Descarta um candidato sugerido; ele só reaparece se o excerpt_hash do trecho mudar (ADR-013)."""
        cand = self.repo.get_discovered_candidate(candidate_id)
        if not cand:
            return ServiceResult(
                status=ServiceStatus.NOT_FOUND,
                message=f"Candidato não encontrado: {candidate_id}",
            )
        if cand.status != CandidateStatus.SUGGESTED:
            return ServiceResult(
                status=ServiceStatus.CONFLICT,
                message=f"Somente candidatos com status 'suggested' podem ser descartados (atual: {cand.status.value}).",
                data=cand,
            )
        updated = self.repo.update_discovered_candidate(
            candidate_id,
            status=CandidateStatus.DISMISSED,
            review_duration_seconds=review_duration_seconds,
        )
        return ServiceResult(
            status=ServiceStatus.OK,
            message="Candidato descartado (não reaparecerá enquanto o trecho não mudar).",
            data=updated,
        )

    @staticmethod
    def _extract_snapshot_hashes(snapshot: dict) -> dict[str, str]:
        hashes: dict[str, str] = {}
        for section in ("hard_facts", "constraints", "acceptance_criteria", "narrative_summary", "skills"):
            for entry in snapshot.get(section, []):
                if "id" in entry and "content_hash" in entry:
                    hashes[entry["id"]] = entry["content_hash"]
        return hashes
