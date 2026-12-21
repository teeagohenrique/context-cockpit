export interface Project {
  id: string;
  name: string;
  north_star: string;
  description: string;
  source_root?: string | null;
  created_at: string;
  updated_at: string;
}

export interface Stage {
  id: string;
  project_id: string;
  parent_stage_id: string | null;
  title: string;
  objective: string;
  scope: string[];
  done_criteria: string[];
  status: string;
}

export interface GraphNode {
  id: string;
  label: string;
  nodeType:
    | "stage"
    | "hard_fact"
    | "narrative_summary"
    | "constraint"
    | "acceptance_criterion"
    | "decision"
    | "skill"
    | "evidence";
  lifecycleState: string;
  verificationState: string;
  hashState?: "hashed" | "unhashed" | null;
  mandatory: boolean;
  selected: boolean;
  includedLevel?: string | null;
  reasonCode: string;
  reasonText: string;
  estimatedTokens: number;
  details: Record<string, unknown>;
}

export interface GraphEdge {
  id: string;
  source: string;
  target: string;
  relationType: string;
  dashed: boolean;
}

export interface StageGraphResponse {
  stage: Stage;
  route: "focus" | "coverage";
  budgetLimit: number;
  estimatedTokens: number;
  status: string;
  warnings: string[];
  blockingReasons: string[];
  nodes: GraphNode[];
  edges: GraphEdge[];
  stats: { nodes: number; edges: number };
}

export interface CompilationCandidate {
  entity_type: "context_item" | "decision" | "skill";
  entity_id: string;
  title: string;
  decision: "included" | "excluded";
  included_level: string | null;
  reason_code: string;
  reason_text: string;
  estimated_tokens: number;
  origin: string;
}

export interface BlockingReason {
  code: string;
  entity_type: string | null;
  entity_id: string | null;
  message: string;
}

export interface CompiledRouteResult {
  route: "focus" | "coverage";
  status: string;
  can_approve: boolean;
  budget_limit: number;
  fixed_tokens: number;
  required_tokens: number;
  available_tokens: number;
  estimated_tokens: number;
  estimator: string;
  precision: string;
  candidates: CompilationCandidate[];
  warnings: string[];
  blocking_reasons: string[];
  blockers?: BlockingReason[];
  snapshot: Record<string, unknown>;
  markdown_render: string;
  content_hash: string;
  compilation_fingerprint: string;
}

export interface PackageRecord {
  id: string;
  stage_id: string;
  version: number;
  route: "focus" | "coverage";
  budget_limit: number;
  estimated_tokens: number;
  estimator: string;
  precision: string;
  status: string;
  snapshot: Record<string, unknown>;
  markdown_render: string;
  content_hash: string;
  approved_by: string | null;
  approved_at: string | null;
  approval_rationale: string | null;
  overrides: Array<{ entity_id: string; decision: string }>;
  created_at: string;
}

export interface PackageDiff {
  previous_package_id: string;
  current_package_id: string;
  added: string[];
  removed: string[];
  changed_hash: string[];
  level_changed: Array<{ entity_id: string; from_level: string; to_level: string }>;
}

export type ContextSufficiency = "sufficient" | "insufficient" | "not_assessed";

export interface OutcomeRecord {
  id: string;
  package_id: string;
  harness: string;
  result: "success" | "partial" | "failed" | "aborted";
  tests_summary: string;
  actual_tokens: number | null;
  measurement_source: string | null;
  prep_time_minutes?: number | null;
  task_label?: string;
  alternative_route_note?: string;
  context_sufficiency?: ContextSufficiency;
  missing_context_categories?: string[];
  missing_context: string;
  unnecessary_context: string;
  rework_notes: string;
  recorded_at: string;
}

export interface ProjectSkillRecord {
  id: string;
  name: string;
  description: string;
  tags: string[];
  license: string;
  commit_sha: string;
  review_state: string;
  enabled: boolean;
}

export interface ProjectMetrics {
  efficiency: {
    packages_approved: number;
    avg_package_estimated_tokens: number;
    paired_avg_estimated_tokens?: number | null;
    measured_outcomes_count: number;
    avg_harness_actual_tokens: number | null;
    avg_prep_time_minutes?: number | null;
    total_human_overrides: number;
  };
  sufficiency: {
    outcomes_recorded: number;
    success_count: number;
    partial_count: number;
    missing_context_reports: number;
    unnecessary_context_reports: number;
    sufficient_count?: number;
    insufficient_count?: number;
    not_assessed_count?: number;
    assessed_count?: number;
    sufficiency_rate_pct?: number | null;
  };
  governance: {
    total_context_items: number;
    review_required_items: number;
    pending_items?: number;
    conflicts_count?: number;
    total_decisions: number;
    total_evidence: number;
  };
}

export interface DiscoveredCandidateRecord {
  id: string;
  project_id: string;
  source_root: string;
  relative_path: string;
  source_hash: string;
  excerpt: string;
  excerpt_hash: string;
  candidate_type: "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion";
  title: string;
  payload: Record<string, unknown>;
  scope: string[];
  status: "suggested" | "promoted" | "dismissed";
  was_edited: boolean;
  payload_edited?: boolean;
  review_duration_seconds?: number | null;
  promoted_item_id: string | null;
  evidence_id: string | null;
  discovered_at: string;
  updated_at: string;
}

export type ResourceAuthorizationState =
  | "not_reviewed"
  | "pending"
  | "authorized"
  | "denied"
  | "revoked";

export interface ResourceSelectionInput {
  resource_path: string;
  priority: number;
  observed_commit_sha?: string | null;
}

export interface SkillResourceCatalogItem {
  resource_path: string;
  size_bytes: number;
  estimated_tokens: number | null;
  origin_type: "O1(a)";
  observed_commit_sha: string;
  skill_tree_oid: string;
  blob_git_oid: string;
  content_hash: string | null;
  effective_state: ResourceAuthorizationState;
  latest_decision_id: string | null;
  authorized_skill_commit_sha: string | null;
  preview: string | null;
  preview_truncated: boolean;
  preview_status: "ok" | "blocked_secret" | "blocked_size" | "blocked_integrity";
  error_code: string | null;
  status_note: string;
}

export interface SkillResourceCatalogResponse {
  project_id: string;
  skill_id: string;
  skill_name: string;
  observed_commit_sha: string;
  max_resource_bytes: number;
  max_selected_per_skill: number;
  resources: SkillResourceCatalogItem[];
}

export interface SkillResourceAuthorizeRequest {
  resource_path: string;
  state: "pending" | "authorized" | "denied";
  rationale?: string;
  decided_by?: string;
}

export interface SkillResourceRevokeRequest {
  decision_id: string;
  rationale: string;
  revoked_by?: string;
}

export interface SnapshotSkillResource {
  resource_path: string;
  priority?: number;
  estimated_tokens?: number;
  content_hash?: string;
  authorized_skill_commit_sha?: string;
  observed_skill_commit_sha?: string;
}

export interface SnapshotExcludedResource {
  resource_path: string;
  reason_code: string;
  reason_text?: string;
}

export interface CandidateBatchResponse {
  items: DiscoveredCandidateRecord[];
  remaining_in_status: number;
  summary: {
    total: number;
    suggested: number;
    promoted: number;
    promoted_with_supporting_evidence?: number;
    dismissed: number;
    edited_count: number;
    avg_review_seconds?: number | null;
  };
}

export type EngineeringMemoryType =
  | "verified_fact"
  | "hypothesis"
  | "recommendation"
  | "lesson_learned"
  | "execution_failure"
  | "regression"
  | "fix_pattern";

export type MemoryValidityStatus =
  | "candidate"
  | "active"
  | "stale"
  | "superseded"
  | "retired";

export type MemoryReviewState = "unreviewed" | "approved" | "rejected";

export interface EngineeringMemory {
  id: string;
  project_id: string;
  memory_type: EngineeringMemoryType;
  title: string;
  summary: string;
  origin_kind: string;
  origin_ref: string;
  author: string;
  mission_id: string | null;
  envelope_id: string | null;
  context_text: string;
  cause_text: string;
  fix_text: string;
  applicability_scope: string[];
  tags: string[];
  evidence_ids: string[];
  transient_env_failure: boolean;
  validity_status: MemoryValidityStatus;
  review_state: MemoryReviewState;
  reviewed_by: string | null;
  reviewed_at: string | null;
  review_rationale: string | null;
  supersedes_memory_id: string | null;
  version: number;
  content_hash: string;
  created_at: string;
  updated_at: string;
}

export interface MemoryEvent {
  id: string;
  memory_id: string;
  seq: number;
  event_type: string;
  from_validity: MemoryValidityStatus | null;
  to_validity: MemoryValidityStatus;
  from_review: MemoryReviewState | null;
  to_review: MemoryReviewState;
  actor: string;
  rationale: string;
  recorded_at: string;
}

export interface MemoryQueryParams {
  memory_type?: EngineeringMemoryType;
  validity_status?: MemoryValidityStatus;
  review_state?: MemoryReviewState;
  tag?: string;
  scope_prefix?: string;
  envelope_id?: string;
  include_historical?: boolean;
}

export interface RecordMemoryPayload {
  memory_type: EngineeringMemoryType;
  title: string;
  summary: string;
  origin_kind: string;
  origin_ref: string;
  author: string;
  mission_id?: string | null;
  envelope_id?: string | null;
  context_text?: string;
  cause_text?: string;
  fix_text?: string;
  applicability_scope?: string[];
  tags?: string[];
  evidence_ids?: string[];
  transient_env_failure?: boolean;
}

export interface ReviewMemoryPayload {
  approved: boolean;
  reviewed_by: string;
  review_rationale: string;
}

export interface MemoryTransitionPayload {
  actor: string;
  rationale: string;
}

export interface SupersedeMemoryPayload {
  project_id: string;
  actor: string;
  rationale: string;
  title?: string | null;
  summary?: string | null;
  context_text?: string | null;
  cause_text?: string | null;
  fix_text?: string | null;
  applicability_scope?: string[] | null;
  tags?: string[] | null;
  evidence_ids?: string[] | null;
  transient_env_failure?: boolean | null;
}

export type PlanningVerdict = "valid" | "adjusted" | "clarification_required" | "blocked";
export type GoalPlanStatus = "planned" | "waiting_human" | "blocked" | "completed" | "exhausted";
export type MissionEnvelopeStatus =
  | "draft"
  | "validated"
  | "authorized"
  | "dispatched"
  | "completed"
  | "interrupted"
  | "superseded"
  | "rejected";

export interface GoalBudget {
  max_missions_per_goal: number;
  max_total_retries_per_goal: number;
  missions_created_count: number;
  retries_used_count: number;
}

export interface GoalPlanStep {
  id: string;
  plan_id: string;
  step_order: number;
  step_key: string;
  mission_id: string;
  envelope_id: string;
  depends_on_mission_ids: string[];
  status: string;
}

export interface GoalPlan {
  id: string;
  project_id: string;
  goal_id: string;
  objective: string;
  package_id: string | null;
  planning_verdict: PlanningVerdict;
  verdict_reason: string;
  budget: GoalBudget;
  status: GoalPlanStatus;
  steps: GoalPlanStep[];
  created_at: string;
  updated_at: string;
}

export interface MissionEnvelope {
  id: string;
  mission_id: string;
  envelope_version: number;
  supersedes_envelope_id: string | null;
  goal_id: string;
  project_id: string;
  base_ref: string;
  objective: string;
  package_id: string | null;
  context_hash: string;
  decision_ids: string[];
  check_rule_refs: string[];
  assumptions: string[];
  planning_verdict: PlanningVerdict;
  knowledge_refs: string[];
  allowed_read_paths: string[];
  allowed_write_paths: string[];
  forbidden_paths: string[];
  resource_budget: Record<string, number>;
  retry_budget: number;
  acceptance_criteria: string[];
  required_checks: string[];
  expected_evidence: string[];
  stop_conditions: string[];
  replan_rationale: string | null;
  status: MissionEnvelopeStatus;
  authorized_by: string | null;
  authorized_at: string | null;
  authorization_ref: string | null;
  envelope_hash: string;
  created_at: string;
  updated_at: string;
}

export interface MissionEnvelopeTransition {
  seq: number | null;
  id: string;
  envelope_id: string;
  from_status: MissionEnvelopeStatus | null;
  to_status: MissionEnvelopeStatus;
  actor: string;
  decision_ref: string | null;
  reason: string;
  recorded_at: string;
}

export interface PlannedStepSpecPayload {
  step_key: string;
  objective: string;
  allowed_write_paths: string[];
  forbidden_paths?: string[];
  acceptance_criteria: string[];
  depends_on?: string[];
}

export interface CreatePlanPayload {
  goal_id: string;
  objective: string;
  base_ref: string;
  steps: PlannedStepSpecPayload[];
  max_missions_per_goal: number;
  max_total_retries_per_goal: number;
  actor?: string;
  package_id?: string | null;
  decision_ids?: string[];
  requires_clarification?: boolean;
}

export interface ReplanStepPayload {
  actor: string;
  replan_rationale: string;
  objective?: string | null;
  allowed_write_paths?: string[] | null;
  acceptance_criteria?: string[] | null;
}

export interface ExecutionViolation {
  rel_path: string;
  reason: string;
}

export interface ExecutionCheckResult {
  executable: string;
  argv: string[];
  exit_code: number | null;
  stdout: string;
  stderr: string;
  passed: boolean;
  result_state_hash?: string;
}

export interface MissionExecutionRecord {
  id: string;
  project_id: string;
  mission_id: string;
  envelope_id: string;
  base_commit_sha: string;
  result_state_hash: string;
  termination_state: string;
  exit_code: number | null;
  stdout: string;
  stderr: string;
  output_truncated: boolean;
  timed_out: boolean;
  scope_allowed: boolean;
  patch_discarded: boolean;
  diff_text: string;
  violations: ExecutionViolation[];
  check_results: ExecutionCheckResult[];
  evidence_ids: string[];
  final_status: MissionEnvelopeStatus;
  error_message: string;
  started_at: string;
  finished_at: string | null;
}

export interface AuthorizeEnvelopePayload {
  authorized_by: string;
  authorization_ref: string;
  rationale: string;
}

export interface ExecuteEnvelopePayload {
  repo_root: string;
  python_args: string[];
  actor?: string;
}

export type IntegrationDecisionAction =
  | "accept_and_apply"
  | "reject_and_discard"
  | "hold_for_review";

export type IntegrationStatus =
  | "held"
  | "rejected"
  | "drift_blocked"
  | "applying"
  | "applied"
  | "apply_failed"
  | "outcome_unknown";

export interface WorkspaceIntegrationRecord {
  id: string;
  execution_id: string;
  project_id: string;
  envelope_id: string;
  status: IntegrationStatus;
  patch_hash: string;
  expected_base_commit_sha: string;
  observed_head_sha: string;
  target_paths: string[];
  decided_by: string;
  decision_ref: string | null;
  rationale: string;
  error_message: string;
  created_at: string;
  updated_at: string;
}

export interface WorkspaceIntegrationEvent {
  seq: number | null;
  id: string;
  integration_id: string;
  execution_id: string;
  action: string;
  from_status: IntegrationStatus | null;
  to_status: IntegrationStatus;
  actor: string;
  decision_ref: string | null;
  rationale: string;
  observed_head_sha: string;
  recorded_at: string;
}

export interface WorkspaceIntegrationStateResponse {
  integration: WorkspaceIntegrationRecord | null;
  events: WorkspaceIntegrationEvent[];
}

export interface IntegrateExecutionPayload {
  action: IntegrationDecisionAction;
  decided_by: string;
  rationale: string;
  repo_root?: string | null;
  decision_ref?: string | null;
}

export interface ExecutionFeedbackDraft {
  execution_id: string;
  project_id: string;
  mission_id: string;
  envelope_id: string;
  memory_type: EngineeringMemoryType;
  title: string;
  summary: string;
  origin_kind: string;
  origin_ref: string;
  applicability_scope: string[];
  tags: string[];
  evidence_ids: string[];
  transient_env_failure: boolean;
  execution_status: string;
  integration_status: string | null;
}

export interface RecordFeedbackPayload {
  author: string;
  memory_type?: EngineeringMemoryType;
  title?: string;
  summary?: string;
  applicability_scope?: string[];
  tags?: string[];
}

export interface EvolutionSnapshot {
  id: string;
  project_id: string;
  version: number;
  label: string;
  notes: string;
  actor: string;
  captured_at: string;
  snapshot_hash: string;
  metrics: Record<string, number>;
  state: Record<string, Array<Record<string, unknown>>>;
}

export interface DimensionDiff {
  added: string[];
  removed: string[];
  changed: Array<{
    id: string;
    before: Record<string, unknown>;
    after: Record<string, unknown>;
  }>;
}

export interface EvolutionComparison {
  project_id: string;
  from_snapshot_id: string;
  to_snapshot_id: string;
  from_version: number;
  to_version: number;
  summary_deltas: Record<string, number>;
  dimensions: Record<string, DimensionDiff>;
  improvements: string[];
  regressions: string[];
}

export interface CaptureEvolutionSnapshotPayload {
  actor: string;
  label?: string;
  notes?: string;
}

export type SignalCategory =
  | "required_work"
  | "recommended_work"
  | "monitored_risk"
  | "stale_knowledge"
  | "no_work_needed";

export type SignalSeverity = "high" | "medium" | "low" | "info";
export type SignalConfidence = "factual" | "heuristic";

export type RecommendationActionKind =
  | "create_draft_plan"
  | "review_memories"
  | "reconcile_integration"
  | "review_decision"
  | "inspect_regression";

export type RecommendationDecisionType =
  | "accepted"
  | "modified_and_accepted"
  | "rejected"
  | "deferred";

export interface OperationalSignal {
  signal_id: string;
  signal_code: string;
  category: SignalCategory;
  severity: SignalSeverity;
  title: string;
  explanation: string;
  frequency: number;
  recurrence: number;
  impact: string;
  confidence: SignalConfidence;
  related_ids: string[];
}

export interface OperationalRecommendation {
  recommendation_key: string;
  signal_id: string;
  signal_code: string;
  action_kind: RecommendationActionKind;
  proposed_title: string;
  proposed_objective: string;
  proposed_steps: Array<Record<string, unknown>>;
  target_area: string;
  related_ids: string[];
  current_decision: RecommendationDecisionType | null;
  decided_by: string | null;
  decision_rationale: string | null;
  created_plan_id: string | null;
  decided_at: string | null;
}

export interface RecommendationDecisionRecord {
  seq: number | null;
  id: string;
  project_id: string;
  recommendation_key: string;
  action_kind: RecommendationActionKind;
  decision: RecommendationDecisionType;
  actor: string;
  rationale: string;
  modifications: Record<string, unknown>;
  created_plan_id: string | null;
  related_ids: string[];
  recorded_at: string;
}

export interface ProjectSignalsReport {
  project_id: string;
  coverage: Record<string, number>;
  signals: OperationalSignal[];
  recommendations: OperationalRecommendation[];
  decision_history: RecommendationDecisionRecord[];
}

export interface DecideRecommendationPayload {
  decision: RecommendationDecisionType;
  actor: string;
  rationale: string;
  modifications?: Record<string, unknown>;
}

export interface DecisionRecord {
  id: string;
  project_id: string;
  stage_id?: string | null;
  statement: string;
  rationale: string;
  lifecycle_state: string;
  verification_state?: string;
  mandatory?: boolean;
  author?: string;
}
