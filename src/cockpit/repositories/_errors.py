"""Exceções de repositório compartilhadas pelos mixins de CockpitRepository."""

from __future__ import annotations


class ConcurrentModificationError(RuntimeError):
    """Sinaliza que o registro alvo foi alterado concorrentemente antes da gravação atômica."""


class MissingEvidenceReferenceError(ValueError):
    """Sinaliza que uma ou mais evidências exigidas não existem no projeto alvo."""


class GoalBudgetExhaustedError(RuntimeError):
    """Sinaliza que o orçamento global de retentativas/missões do GoalPlan foi esgotado."""


class PackageIntegrityError(RuntimeError):
    """Sinaliza falha de integridade ou divergência de hash do pacote vinculado."""
