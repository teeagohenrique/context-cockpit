"""Fachada pública do repositório SQLite para todas as entidades do Cockpit de Contexto."""

from __future__ import annotations

from typing import TYPE_CHECKING

from cockpit.repositories._core_mixin import CoreContextMixin
from cockpit.repositories._errors import (
    ConcurrentModificationError,
    GoalBudgetExhaustedError,
    MissingEvidenceReferenceError,
    PackageIntegrityError,
)
from cockpit.repositories._evolution_mixin import EvolutionAndSignalsMixin
from cockpit.repositories._execution_mixin import MissionExecutionMixin
from cockpit.repositories._integration_mixin import WorkspaceIntegrationMixin
from cockpit.repositories._memory_mixin import EngineeringMemoryMixin
from cockpit.repositories._packages_candidates_mixin import PackagesAndCandidatesMixin
from cockpit.repositories._planner_envelopes_mixin import PlannerAndEnvelopesMixin
from cockpit.repositories._skills_n3_mixin import SkillsAndN3Mixin
from cockpit.repositories._telemetry_mixin import TelemetryMixin

if TYPE_CHECKING:
    from cockpit.repositories.database import Database

__all__ = [
    "CockpitRepository",
    "ConcurrentModificationError",
    "GoalBudgetExhaustedError",
    "MissingEvidenceReferenceError",
    "PackageIntegrityError",
]


class CockpitRepository(
    CoreContextMixin,
    SkillsAndN3Mixin,
    PackagesAndCandidatesMixin,
    EngineeringMemoryMixin,
    PlannerAndEnvelopesMixin,
    MissionExecutionMixin,
    WorkspaceIntegrationMixin,
    EvolutionAndSignalsMixin,
    TelemetryMixin,
):
    """Operações CRUD determinísticas sobre SQLite (sem regras de negócio do compilador)."""

    def __init__(self, db: Database) -> None:
        self.db = db
