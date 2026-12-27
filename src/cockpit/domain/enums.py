"""Enums canônicos do Cockpit de Contexto (alinhados a docs/DOMAIN_MODEL.md)."""

from enum import StrEnum


class StageStatus(StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    COMPLETED = "completed"
    ARCHIVED = "archived"


class ContextItemType(StrEnum):
    HARD_FACT = "hard_fact"
    NARRATIVE_SUMMARY = "narrative_summary"
    CONSTRAINT = "constraint"
    ACCEPTANCE_CRITERION = "acceptance_criterion"


class LifecycleState(StrEnum):
    CAPTURED = "captured"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REVIEW_REQUIRED = "review_required"
    SUPERSEDED = "superseded"
    REVOKED = "revoked"


class VerificationState(StrEnum):
    UNVERIFIED = "unverified"
    SUPPORTED = "supported"
    VERIFIED = "verified"
    CONTRADICTED = "contradicted"
    NOT_APPLICABLE = "not_applicable"


class EvidenceSourceType(StrEnum):
    LOCAL_FILE = "local_file"
    GIT_COMMIT = "git_commit"
    URL = "url"
    TEST_RUN = "test_run"
    MANUAL_NOTE = "manual_note"
    DOCUMENT = "document"


class EvidenceRelationType(StrEnum):
    SUPPORTS = "supports"
    DERIVED_FROM = "derived_from"
    CONTRADICTS = "contradicts"
    VERIFIES = "verifies"


class ContextRelationType(StrEnum):
    DEPENDS_ON = "depends_on"
    CONTRADICTS = "contradicts"
    SUPERSEDES = "supersedes"
    RELATED_TO = "related_to"
    ACCEPTED_AS = "accepted_as"


class SkillLevel(StrEnum):
    N1 = "N1"
    N2 = "N2"
    N3 = "N3"


class IncludedLevel(StrEnum):
    FULL = "full"
    COMPACT = "compact"
    N1 = "N1"
    N2 = "N2"
    N3 = "N3"


class RouteType(StrEnum):
    FOCUS = "focus"
    COVERAGE = "coverage"


class PackageFormat(StrEnum):
    V1 = "v1"
    V2 = "v2"


class PackageStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class SelectionDecision(StrEnum):
    INCLUDED = "included"
    EXCLUDED = "excluded"


class PrecisionType(StrEnum):
    EXACT = "exact"
    ESTIMATED = "estimated"


class ReasonCode(StrEnum):
    REQUIRED_BY_STAGE = "required_by_stage"
    DIRECTLY_RELEVANT = "directly_relevant"
    DEPENDENCY_OF_SELECTED_ITEM = "dependency_of_selected_item"
    INCLUDED_FOR_COVERAGE = "included_for_coverage"
    DOWNGRADED_FOR_COVERAGE = "downgraded_for_coverage"
    DOWNGRADED_BUDGET = "downgraded_budget"
    HUMAN_INCLUDED = "human_included"
    HUMAN_EXCLUDED = "human_excluded"
    EXCLUDED_LOW_RELEVANCE = "excluded_low_relevance"
    EXCLUDED_BUDGET = "excluded_budget"
    NOT_APPROVED = "not_approved"
    REVIEW_REQUIRED = "review_required"
    CONFLICT_UNRESOLVED = "conflict_unresolved"
    INCOMPATIBLE_SKILL = "incompatible_skill"
    DUPLICATE_OR_SUPERSEDED = "duplicate_or_superseded"
    RESOURCE_INCLUDED = "resource_included"
    EXCLUDED_NOT_AUTHORIZED = "excluded_not_authorized"
    EXCLUDED_INTEGRITY_MISMATCH = "excluded_integrity_mismatch"
    EXCLUDED_SECRET_SUSPECTED = "excluded_secret_suspected"


class ServiceStatus(StrEnum):
    OK = "ok"
    NEEDS_REVIEW = "needs_review"
    CONFLICT = "conflict"
    OVER_BUDGET = "over_budget"
    APPROVAL_REQUIRED = "approval_required"
    STALE_SOURCE = "stale_source"
    INVALID_INPUT = "invalid_input"
    AMBIGUOUS = "ambiguous"
    NOT_FOUND = "not_found"


class BlockingCode(StrEnum):
    SECRET_DETECTED = "secret_detected"
    OVER_BUDGET = "over_budget"
    CONFLICT_UNRESOLVED = "conflict_unresolved"
    MANDATORY_REVIEW_REQUIRED = "mandatory_review_required"
    MANDATORY_REVOKED = "mandatory_revoked"
    MANDATORY_NOT_APPROVED = "mandatory_not_approved"
    REQUIRED_DEPENDENCY_MISSING = "required_dependency_missing"
    STAGE_NOT_FOUND = "stage_not_found"


class OutcomeResult(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    ABORTED = "aborted"


class ContextSufficiency(StrEnum):
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"
    NOT_ASSESSED = "not_assessed"


class SnapshotHashStatus(StrEnum):
    VALID = "valid"
    TAMPERED = "tampered"
    LEGACY_UNVERIFIABLE = "legacy_unverifiable"


class CandidateStatus(StrEnum):
    SUGGESTED = "suggested"
    PROMOTED = "promoted"
    DISMISSED = "dismissed"


class ResourceAuthorizationState(StrEnum):
    NOT_REVIEWED = "not_reviewed"
    PENDING = "pending"
    AUTHORIZED = "authorized"
    DENIED = "denied"
    REVOKED = "revoked"


class MissionEnvelopeStatus(StrEnum):
    DRAFT = "draft"
    VALIDATED = "validated"
    AUTHORIZED = "authorized"
    DISPATCHED = "dispatched"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    SUPERSEDED = "superseded"
    REJECTED = "rejected"


class GovernanceVerdict(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    VERIFY = "verify"
    ESCALATE = "escalate"


class PlanningVerdict(StrEnum):
    VALID = "valid"
    ADJUSTED = "adjusted"
    CLARIFICATION_REQUIRED = "clarification_required"
    BLOCKED = "blocked"


class GoalPlanStatus(StrEnum):
    PLANNED = "planned"
    WAITING_HUMAN = "waiting_human"
    BLOCKED = "blocked"
    COMPLETED = "completed"
    EXHAUSTED = "exhausted"


class EngineeringMemoryType(StrEnum):
    VERIFIED_FACT = "verified_fact"
    HYPOTHESIS = "hypothesis"
    RECOMMENDATION = "recommendation"
    LESSON_LEARNED = "lesson_learned"
    EXECUTION_FAILURE = "execution_failure"
    REGRESSION = "regression"
    FIX_PATTERN = "fix_pattern"


class MemoryValidityStatus(StrEnum):
    CANDIDATE = "candidate"
    ACTIVE = "active"
    STALE = "stale"
    SUPERSEDED = "superseded"
    RETIRED = "retired"


class MemoryReviewState(StrEnum):
    UNREVIEWED = "unreviewed"
    APPROVED = "approved"
    REJECTED = "rejected"


class IntegrationDecisionAction(StrEnum):
    ACCEPT_AND_APPLY = "accept_and_apply"
    REJECT_AND_DISCARD = "reject_and_discard"
    HOLD_FOR_REVIEW = "hold_for_review"


class IntegrationStatus(StrEnum):
    HELD = "held"
    REJECTED = "rejected"
    DRIFT_BLOCKED = "drift_blocked"
    APPLYING = "applying"
    APPLIED = "applied"
    APPLY_FAILED = "apply_failed"
    OUTCOME_UNKNOWN = "outcome_unknown"


class SignalCategory(StrEnum):
    REQUIRED_WORK = "required_work"
    RECOMMENDED_WORK = "recommended_work"
    MONITORED_RISK = "monitored_risk"
    STALE_KNOWLEDGE = "stale_knowledge"
    NO_WORK_NEEDED = "no_work_needed"


class SignalSeverity(StrEnum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    INFO = "info"


class SignalConfidence(StrEnum):
    FACTUAL = "factual"
    HEURISTIC = "heuristic"


class RecommendationActionKind(StrEnum):
    CREATE_DRAFT_PLAN = "create_draft_plan"
    REVIEW_MEMORIES = "review_memories"
    RECONCILE_INTEGRATION = "reconcile_integration"
    REVIEW_DECISION = "review_decision"
    INSPECT_REGRESSION = "inspect_regression"


class RecommendationDecisionType(StrEnum):
    ACCEPTED = "accepted"
    MODIFIED_AND_ACCEPTED = "modified_and_accepted"
    REJECTED = "rejected"
    DEFERRED = "deferred"


class ValidityState(StrEnum):
    CURRENT = "CURRENT"
    STALE = "STALE"
    UNKNOWN = "UNKNOWN"


class ExternalCandidateType(StrEnum):
    CODE_SYMBOL = "CODE_SYMBOL"
    CODE_EXCERPT = "CODE_EXCERPT"
    FAILURE_DELTA = "FAILURE_DELTA"


class PointerResolutionStatus(StrEnum):
    RESOLVED_CURRENT = "resolved_current"
    RESOLVED_STALE = "resolved_stale"
    RESOLVED_UNKNOWN = "resolved_unknown"
    DENIED_OR_NOT_FOUND = "denied_or_not_found"
    SECRET_BLOCKED = "secret_blocked"
    LIMIT_EXCEEDED = "limit_exceeded"


class FailureClass(StrEnum):
    AGENT_TECHNICAL = "AGENT_TECHNICAL"
    TIMEOUT_OR_INTERRUPTED = "TIMEOUT_OR_INTERRUPTED"
    GOVERNANCE_OR_AUTH = "GOVERNANCE_OR_AUTH"
    VALIDATION_OR_VERIFICATION = "VALIDATION_OR_VERIFICATION"
    CONTEXT_MISSING = "CONTEXT_MISSING"
    CONTEXT_STALE = "CONTEXT_STALE"
    CONTEXT_EXCESSIVE = "CONTEXT_EXCESSIVE"
    UNKNOWN = "UNKNOWN"


class RecommendedContextAction(StrEnum):
    PRESERVE_AND_INVESTIGATE = "PRESERVE_AND_INVESTIGATE"
    RESOLVE_POINTER = "RESOLVE_POINTER"
    REFRESH_STALE_CANDIDATE = "REFRESH_STALE_CANDIDATE"
    INSPECT_EVIDENCE = "INSPECT_EVIDENCE"
    REQUEST_HUMAN_INTERVENTION = "REQUEST_HUMAN_INTERVENTION"
    DO_NOT_RETRY = "DO_NOT_RETRY"
