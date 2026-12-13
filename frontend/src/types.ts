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
