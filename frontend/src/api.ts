import type {
  AuthorizeEnvelopePayload,
  CandidateBatchResponse,
  CaptureEvolutionSnapshotPayload,
  CompiledRouteResult,
  CreatePlanPayload,
  DecideRecommendationPayload,
  DecisionRecord,
  DiscoveredCandidateRecord,
  EngineeringMemory,
  EvolutionComparison,
  EvolutionSnapshot,
  ExecuteEnvelopePayload,
  ExecutionFeedbackDraft,
  GoalPlan,
  IntegrateExecutionPayload,
  MemoryEvent,
  MemoryQueryParams,
  MemoryTransitionPayload,
  MissionEnvelope,
  MissionEnvelopeTransition,
  MissionExecutionRecord,
  OutcomeRecord,
  PackageDiff,
  PackageRecord,
  Project,
  ProjectMetrics,
  ProjectSignalsReport,
  ProjectSkillRecord,
  RecommendationDecisionRecord,
  RecordFeedbackPayload,
  RecordMemoryPayload,
  ReplanStepPayload,
  ResourceSelectionInput,
  ReviewMemoryPayload,
  SkillResourceAuthorizeRequest,
  SkillResourceCatalogResponse,
  SkillResourceRevokeRequest,
  Stage,
  StageGraphResponse,
  SupersedeMemoryPayload,
  WorkspaceIntegrationStateResponse,
} from "./types";

const BASE = "/api";

export const SESSION_EXPIRED_MESSAGE =
  "Sessão local ausente ou expirada (HTTP 401). Reabra a URL de bootstrap exibida no terminal do Cockpit.";

export class SessionAuthError extends Error {
  readonly status = 401;
  constructor(message = SESSION_EXPIRED_MESSAGE) {
    super(message);
    this.name = "SessionAuthError";
  }
}

export async function fetchWithSession(path: string, init?: RequestInit): Promise<Response> {
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (res.status === 401) {
    throw new SessionAuthError();
  }
  return res;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetchWithSession(path, init);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`HTTP ${res.status}: ${text}`);
  }
  return (await res.json()) as T;
}

export const api = {
  logout: () => request<{ status: string }>("/session/logout", { method: "POST" }),
  listProjects: () => request<Project[]>("/projects"),
  createProject: (body: { name: string; north_star: string; description?: string }) =>
    request<Project>("/projects", { method: "POST", body: JSON.stringify(body) }),
  listStages: (projectId: string) => request<Stage[]>(`/projects/${projectId}/stages`),
  createStage: (
    projectId: string,
    body: { title: string; objective: string; scope: string[]; done_criteria: string[] }
  ) => request<Stage>(`/projects/${projectId}/stages`, { method: "POST", body: JSON.stringify(body) }),
  createItem: (
    projectId: string,
    body: {
      stage_id: string | null;
      item_type: "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion";
      title: string;
      payload: Record<string, unknown>;
      scope: string[];
      mandatory: boolean;
    }
  ) =>
    request<{ status: string; message: string; data: { id: string } | null }>(
      `/projects/${projectId}/items`,
      { method: "POST", body: JSON.stringify(body) }
    ),
  listDecisions: (projectId: string) =>
    request<DecisionRecord[]>(`/projects/${projectId}/decisions`),
  createDecision: (
    projectId: string,
    body: { stage_id: string | null; statement: string; rationale: string; scope: string[] }
  ) => request(`/projects/${projectId}/decisions`, { method: "POST", body: JSON.stringify(body) }),
  getProjectMetrics: (projectId: string) =>
    request<{ status: string; message: string; data: ProjectMetrics | null }>(
      `/projects/${projectId}/metrics`
    ),
  listProjectSkills: (projectId: string) =>
    request<ProjectSkillRecord[]>(`/projects/${projectId}/skills`),
  toggleProjectSkill: (projectId: string, skillId: string, enabled: boolean) =>
    request(`/projects/${projectId}/skills/${skillId}/toggle`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),
  verifySources: (projectId: string) =>
    request<{ status: string; message: string; data: string[] }>(
      `/projects/${projectId}/verify-sources`,
      { method: "POST" }
    ),
  updateItemState: (itemId: string, lifecycle_state: string) =>
    request(`/items/${itemId}/state`, {
      method: "PATCH",
      body: JSON.stringify({ lifecycle_state }),
    }),
  confirmItemEvidence: async (itemId: string) => {
    const res = await fetchWithSession(`/items/${itemId}/confirm-evidence`, {
      method: "POST",
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(`HTTP ${res.status}: ${text}`);
    }
    return (await res.json()) as {
      status: string;
      message: string;
      details?: { before?: string; after?: string | null; reason?: string; selector?: string };
    };
  },
  retireItem: (itemId: string, rationale: string, stageId?: string) =>
    request(`/items/${itemId}/retire`, {
      method: "POST",
      body: JSON.stringify(stageId ? { rationale, stage_id: stageId } : { rationale }),
    }),
  getStageGraph: (stageId: string, budgetLimit: number, route: "focus" | "coverage") =>
    request<StageGraphResponse>(
      `/stages/${stageId}/graph?budget_limit=${budgetLimit}&route=${route}`
    ),
  compileStage: (
    stageId: string,
    budgetLimit: number,
    optionalOverrides: Record<string, "included" | "excluded">,
    resourceSelections?: Record<string, ResourceSelectionInput[]>,
    resourceOverrides?: Record<string, Record<string, "included" | "excluded">>
  ) =>
    request<{ focus: CompiledRouteResult; coverage: CompiledRouteResult }>(
      `/stages/${stageId}/compile`,
      {
        method: "POST",
        body: JSON.stringify({
          budget_limit: budgetLimit,
          optional_overrides: optionalOverrides,
          ...(resourceSelections && Object.keys(resourceSelections).length > 0
            ? { resource_selections: resourceSelections }
            : {}),
          ...(resourceOverrides && Object.keys(resourceOverrides).length > 0
            ? { resource_overrides: resourceOverrides }
            : {}),
        }),
      }
    ),
  approveStage: async (
    stageId: string,
    route: "focus" | "coverage",
    budgetLimit: number,
    rationale: string,
    optionalOverrides: Record<string, "included" | "excluded">,
    expectedCompilationFingerprint: string,
    idempotencyKey: string,
    resourceSelections?: Record<string, ResourceSelectionInput[]>,
    resourceOverrides?: Record<string, Record<string, "included" | "excluded">>
  ) => {
    const res = await fetchWithSession(`/stages/${stageId}/approve`, {
      method: "POST",
      headers: {
        "Idempotency-Key": idempotencyKey,
      },
      body: JSON.stringify({
        route,
        budget_limit: budgetLimit,
        rationale,
        optional_overrides: optionalOverrides,
        expected_compilation_fingerprint: expectedCompilationFingerprint,
        ...(resourceSelections && Object.keys(resourceSelections).length > 0
          ? { resource_selections: resourceSelections }
          : {}),
        ...(resourceOverrides && Object.keys(resourceOverrides).length > 0
          ? { resource_overrides: resourceOverrides }
          : {}),
      }),
    });
    const payload = (await res.json()) as {
      status: string;
      message: string;
      data: PackageRecord | null;
      details?: Record<string, unknown>;
    };
    if (!res.ok && res.status !== 409) {
      throw new Error(`HTTP ${res.status}: ${payload.message ?? "Erro na aprovação"}`);
    }
    return payload;
  },
  listPackages: (stageId: string) => request<PackageRecord[]>(`/stages/${stageId}/packages`),
  diffPackages: (previousId: string, currentId: string) =>
    request<{ status: string; message: string; data: PackageDiff | null }>(
      `/packages/diff?previous_id=${previousId}&current_id=${currentId}`
    ),
  revokeDecision: (decisionId: string, rationale: string) =>
    request<{ status: string; message: string; data: unknown }>(`/decisions/${decisionId}/revoke`, {
      method: "PATCH",
      body: JSON.stringify({ rationale }),
    }),
  listOutcomes: (packageId: string) => request<OutcomeRecord[]>(`/packages/${packageId}/outcomes`),
  createOutcome: (
    packageId: string,
    body: {
      harness: string;
      result: "success" | "partial" | "failed" | "aborted";
      tests_summary: string;
      actual_tokens: number | null;
      measurement_source: string | null;
      prep_time_minutes?: number | null;
      task_label?: string;
      alternative_route_note?: string;
      context_sufficiency?: "sufficient" | "insufficient" | "not_assessed";
      missing_context_categories?: string[];
      missing_context: string;
      unnecessary_context: string;
      rework_notes: string;
    }
  ) =>
    request<{ status: string; message: string; data: OutcomeRecord | null }>(
      `/packages/${packageId}/outcomes`,
      { method: "POST", body: JSON.stringify(body) }
    ),
  setProjectSourceRoot: (projectId: string, sourceRoot: string) =>
    request<Project>(`/projects/${projectId}/source-root`, {
      method: "PATCH",
      body: JSON.stringify({ source_root: sourceRoot }),
    }),
  scanProjectCandidates: (projectId: string) =>
    request<{ status: string; message: string; data: DiscoveredCandidateRecord[] | null }>(
      `/projects/${projectId}/candidates/scan`,
      { method: "POST" }
    ),
  listProjectCandidates: (projectId: string, stageId?: string | null, limit = 5) => {
    const qs = new URLSearchParams({ limit: String(limit) });
    if (stageId) qs.set("stage_id", stageId);
    return request<{ status: string; message: string; data: CandidateBatchResponse | null }>(
      `/projects/${projectId}/candidates?${qs.toString()}`
    );
  },
  promoteCandidate: (
    candidateId: string,
    body: {
      stage_id?: string | null;
      title?: string;
      payload?: Record<string, unknown>;
      mandatory?: boolean;
      review_duration_seconds?: number | null;
    }
  ) =>
    request<{
      status: string;
      message: string;
      data: unknown;
      details?: { was_edited?: boolean; payload_edited?: boolean; evidence_relation?: string };
    }>(`/candidates/${candidateId}/promote`, { method: "POST", body: JSON.stringify(body) }),
  listSkillResources: (projectId: string, skillId: string, commitSha?: string) => {
    const qs = commitSha ? `?commit_sha=${encodeURIComponent(commitSha)}` : "";
    return request<SkillResourceCatalogResponse>(
      `/projects/${projectId}/skills/${skillId}/resources${qs}`
    );
  },
  authorizeSkillResource: async (
    projectId: string,
    skillId: string,
    body: SkillResourceAuthorizeRequest
  ) => {
    const res = await fetchWithSession(`/projects/${projectId}/skills/${skillId}/resources/authorize`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = (await res.json().catch(() => ({}))) as { detail?: { message?: string } | string };
      const msg =
        typeof err.detail === "object" && err.detail?.message
          ? err.detail.message
          : typeof err.detail === "string"
            ? err.detail
            : `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return res.json();
  },
  revokeSkillResource: async (
    projectId: string,
    skillId: string,
    body: SkillResourceRevokeRequest
  ) => {
    const res = await fetchWithSession(`/projects/${projectId}/skills/${skillId}/resources/revoke`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const err = (await res.json().catch(() => ({}))) as { detail?: { message?: string } | string };
      const msg =
        typeof err.detail === "object" && err.detail?.message
          ? err.detail.message
          : typeof err.detail === "string"
            ? err.detail
            : `HTTP ${res.status}`;
      throw new Error(msg);
    }
    return res.json();
  },
  dismissCandidate: (candidateId: string, reviewDurationSeconds?: number | null) =>
    request<{ status: string; message: string; data: DiscoveredCandidateRecord | null }>(
      `/candidates/${candidateId}/dismiss`,
      {
        method: "POST",
        body: JSON.stringify({
          review_duration_seconds: reviewDurationSeconds ?? null,
        }),
      }
    ),
  listMemories: (projectId: string, params?: MemoryQueryParams) => {
    const qs = new URLSearchParams();
    if (params?.memory_type) qs.set("memory_type", params.memory_type);
    if (params?.validity_status) qs.set("validity_status", params.validity_status);
    if (params?.review_state) qs.set("review_state", params.review_state);
    if (params?.tag) qs.set("tag", params.tag);
    if (params?.scope_prefix) qs.set("scope_prefix", params.scope_prefix);
    if (params?.envelope_id) qs.set("envelope_id", params.envelope_id);
    if (params?.include_historical) qs.set("include_historical", "true");
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<EngineeringMemory[]>(`/projects/${projectId}/memories${suffix}`);
  },
  listMemoryEvents: (memoryId: string) =>
    request<MemoryEvent[]>(`/memories/${memoryId}/events`),
  recordMemory: (projectId: string, body: RecordMemoryPayload) =>
    request<EngineeringMemory>(`/projects/${projectId}/memories`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  reviewMemory: (memoryId: string, body: ReviewMemoryPayload) =>
    request<EngineeringMemory>(`/memories/${memoryId}/review`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  markMemoryStale: (memoryId: string, body: MemoryTransitionPayload) =>
    request<EngineeringMemory>(`/memories/${memoryId}/stale`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  retireMemory: (memoryId: string, body: MemoryTransitionPayload) =>
    request<EngineeringMemory>(`/memories/${memoryId}/retire`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  supersedeMemory: (memoryId: string, body: SupersedeMemoryPayload) =>
    request<EngineeringMemory>(`/memories/${memoryId}/supersede`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listPlans: (projectId: string) => request<GoalPlan[]>(`/projects/${projectId}/plans`),
  createPlan: (projectId: string, body: CreatePlanPayload) =>
    request<GoalPlan>(`/projects/${projectId}/plans`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listEnvelopes: (projectId: string, missionId?: string) => {
    const qs = missionId ? `?mission_id=${encodeURIComponent(missionId)}` : "";
    return request<MissionEnvelope[]>(`/projects/${projectId}/envelopes${qs}`);
  },
  listEnvelopeTransitions: (envelopeId: string) =>
    request<MissionEnvelopeTransition[]>(`/envelopes/${envelopeId}/transitions`),
  validateEnvelope: (envelopeId: string, actor = "validator") =>
    request<MissionEnvelope>(`/envelopes/${envelopeId}/validate`, {
      method: "POST",
      body: JSON.stringify({ actor }),
    }),
  replanStep: (planId: string, stepId: string, body: ReplanStepPayload) =>
    request<{ plan: GoalPlan; envelope: MissionEnvelope }>(
      `/plans/${planId}/steps/${stepId}/replan`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),
  authorizeEnvelope: (envelopeId: string, body: AuthorizeEnvelopePayload) =>
    request<MissionEnvelope>(`/envelopes/${envelopeId}/authorize`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  executeEnvelope: (envelopeId: string, body: ExecuteEnvelopePayload) =>
    request<MissionExecutionRecord>(`/envelopes/${envelopeId}/execute`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listProjectExecutions: (
    projectId: string,
    params?: { mission_id?: string; envelope_id?: string }
  ) => {
    const qs = new URLSearchParams();
    if (params?.mission_id) qs.set("mission_id", params.mission_id);
    if (params?.envelope_id) qs.set("envelope_id", params.envelope_id);
    const suffix = qs.toString() ? `?${qs.toString()}` : "";
    return request<MissionExecutionRecord[]>(`/projects/${projectId}/executions${suffix}`);
  },
  getExecution: (executionId: string) =>
    request<MissionExecutionRecord>(`/executions/${executionId}`),
  reconcileExecutions: (projectId: string) =>
    request<MissionExecutionRecord[]>(`/projects/${projectId}/executions/reconcile`, {
      method: "POST",
    }),
  getExecutionIntegration: (executionId: string) =>
    request<WorkspaceIntegrationStateResponse>(`/executions/${executionId}/integration`),
  integrateExecution: (executionId: string, body: IntegrateExecutionPayload) =>
    request<WorkspaceIntegrationStateResponse>(`/executions/${executionId}/integrate`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  reconcileExecutionIntegration: (executionId: string) =>
    request<WorkspaceIntegrationStateResponse>(
      `/executions/${executionId}/integration/reconcile`,
      { method: "POST" }
    ),
  getExecutionFeedbackDraft: (executionId: string) =>
    request<ExecutionFeedbackDraft>(`/executions/${executionId}/feedback-draft`),
  recordExecutionFeedback: (executionId: string, body: RecordFeedbackPayload) =>
    request<EngineeringMemory>(`/executions/${executionId}/feedback`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  listEvolutionSnapshots: (projectId: string) =>
    request<EvolutionSnapshot[]>(`/projects/${projectId}/evolution-snapshots`),
  captureEvolutionSnapshot: (projectId: string, body: CaptureEvolutionSnapshotPayload) =>
    request<EvolutionSnapshot>(`/projects/${projectId}/evolution-snapshots`, {
      method: "POST",
      body: JSON.stringify(body),
    }),
  compareEvolutionSnapshots: (projectId: string, fromId: string, toId: string) =>
    request<EvolutionComparison>(
      `/projects/${projectId}/evolution-snapshots/compare?from_id=${encodeURIComponent(fromId)}&to_id=${encodeURIComponent(toId)}`
    ),
  getProjectSignals: (projectId: string) =>
    request<ProjectSignalsReport>(`/projects/${projectId}/signals`),
  decideRecommendation: (
    projectId: string,
    recommendationKey: string,
    body: DecideRecommendationPayload
  ) =>
    request<RecommendationDecisionRecord>(
      `/projects/${projectId}/recommendations/${encodeURIComponent(recommendationKey)}/decide`,
      {
        method: "POST",
        body: JSON.stringify(body),
      }
    ),
};
