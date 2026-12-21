import { useEffect, useMemo, useState } from "react";
import {
  ShieldCheck,
  RefreshCw,
  Plus,
  ArrowRight,
  FolderPlus,
  ListPlus,
  AlertTriangle,
  CheckCircle2,
  Compass,
} from "lucide-react";
import type {
  CompiledRouteResult,
  OutcomeRecord,
  PackageRecord,
  Project,
  ProjectSkillRecord,
  Stage,
  StageGraphResponse,
} from "../types";
import { useI18n } from "../contexts/I18nContext";
import { BootstrapReviewPanel } from "./BootstrapReviewPanel";

interface Props {
  project: Project | null;
  stage: Stage | null;
  graph: StageGraphResponse | null;
  skills: ProjectSkillRecord[];
  compiled?: { focus: CompiledRouteResult; coverage: CompiledRouteResult } | null;
  packages?: PackageRecord[];
  outcomes?: OutcomeRecord[];
  onNavigate?: (tab: "overview" | "graph" | "decision" | "package" | "outcomes") => void;
  onCreateProject: (name: string, northStar: string) => Promise<boolean | void>;
  onCreateStage: (
    title: string,
    objective: string,
    scope: string[],
    doneCriteria: string[]
  ) => Promise<boolean | void>;
  onCreateItem: (body: {
    item_type: "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion";
    title: string;
    payload: Record<string, unknown>;
    scope: string[];
    mandatory: boolean;
  }) => Promise<{ error?: string; createdId?: string }>;
  onJumpToNode: (nodeId: string) => void;
  onCreateDecision: (statement: string, rationale: string) => Promise<void>;
  onToggleSkill: (skillId: string, enabled: boolean) => Promise<void>;
  onVerifySources: () => Promise<void>;
  onCandidatesChanged?: () => Promise<void> | void;
  openNewProjectNonce?: number;
  openNewStageNonce?: number;
  hasProjects?: boolean;
  verifyMessage: string | null;
}

export function ProjectOverview({
  project,
  stage,
  graph,
  skills,
  compiled = null,
  packages = [],
  outcomes = [],
  onNavigate,
  onCreateProject,
  onCreateStage,
  onCreateItem,
  onJumpToNode,
  onCreateDecision,
  onToggleSkill,
  onVerifySources,
  onCandidatesChanged,
  openNewProjectNonce = 0,
  openNewStageNonce = 0,
  hasProjects = false,
  verifyMessage,
}: Props) {
  const { t, locale } = useI18n();
  const [showNewProject, setShowNewProject] = useState(false);
  const [showNewStage, setShowNewStage] = useState(false);

  useEffect(() => {
    if (openNewProjectNonce > 0) {
      setShowNewProject(true);
      setShowNewStage(false);
    }
  }, [openNewProjectNonce]);

  useEffect(() => {
    if (openNewStageNonce > 0) {
      setShowNewStage(true);
      setShowNewProject(false);
    }
  }, [openNewStageNonce]);

  const [newPrjName, setNewPrjName] = useState("");
  const [newPrjStar, setNewPrjStar] = useState("");
  const [newStgTitle, setNewStgTitle] = useState("");
  const [newStgObj, setNewStgObj] = useState("");
  const [newStgScope, setNewStgScope] = useState("");

  const [itemType, setItemType] = useState<
    "hard_fact" | "narrative_summary" | "constraint" | "acceptance_criterion"
  >("hard_fact");
  const [itemTitle, setItemTitle] = useState("");
  const [itemBody, setItemBody] = useState("");
  const [itemMandatory, setItemMandatory] = useState(false);
  const [itemFeedback, setItemFeedback] = useState<string | null>(null);
  const [lastCreatedId, setLastCreatedId] = useState<string | null>(null);

  const [decStatement, setDecStatement] = useState("");
  const [decRationale, setDecRationale] = useState("");

  // Central de Próximas Ações: determinística, máximo 3 prioridades
  const nextActions = useMemo(() => {
    const actions: Array<{
      id: string;
      tone: "danger" | "warn" | "brand" | "ok";
      title: string;
      reason: string;
      cta: string;
      onClick: () => void;
    }> = [];

    const blockersCount = compiled?.focus.blockers?.length ?? 0;
    if (blockersCount > 0) {
      actions.push({
        id: "blockers",
        tone: "danger",
        title: `${t.nextActions.resolveBlockersTitle} (${blockersCount})`,
        reason: t.nextActions.resolveBlockersReason,
        cta: t.nextActions.resolveBlockersCta,
        onClick: () => onNavigate?.("decision"),
      });
    }

    const pending = (graph?.nodes ?? []).filter(
      (n) =>
        n.nodeType !== "evidence" &&
        n.nodeType !== "stage" &&
        (n.lifecycleState === "captured" ||
          n.lifecycleState === "in_review" ||
          n.lifecycleState === "review_required")
    );
    if (pending.length > 0) {
      actions.push({
        id: "pending",
        tone: "warn",
        title: `${t.nextActions.reviewPendingTitle} (${pending.length})`,
        reason: t.nextActions.reviewPendingReason,
        cta: t.nextActions.reviewPendingCta,
        onClick: () => onJumpToNode(pending[0].id),
      });
    }

    if (packages.length > 0 && outcomes.length === 0) {
      actions.push({
        id: "outcome",
        tone: "brand",
        title: t.nextActions.recordOutcomeTitle,
        reason: t.nextActions.recordOutcomeReason,
        cta: t.nextActions.recordOutcomeCta,
        onClick: () => onNavigate?.("outcomes"),
      });
    } else if (packages.length === 0 && stage) {
      actions.push({
        id: "compare",
        tone: "brand",
        title: t.nextActions.compareRoutesTitle,
        reason: t.nextActions.compareRoutesReason,
        cta: t.nextActions.compareRoutesCta,
        onClick: () => onNavigate?.("decision"),
      });
    } else if (packages.length > 0 && outcomes.length > 0) {
      actions.push({
        id: "next-stage",
        tone: "ok",
        title: t.nextActions.nextStageTitle,
        reason: t.nextActions.nextStageReason,
        cta: t.nextActions.nextStageCta,
        onClick: () => setShowNewStage(true),
      });
    }

    return actions.slice(0, 3);
  }, [compiled, graph, packages, outcomes, stage, t, onNavigate, onJumpToNode]);

  const handleAddItem = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!itemTitle.trim() || !itemBody.trim()) return;
    setLastCreatedId(null);

    let payload: Record<string, unknown>;
    if (itemType === "hard_fact") {
      const raw = itemBody.trim();
      if (raw.startsWith("{") && raw.endsWith("}")) {
        try {
          payload = JSON.parse(raw);
        } catch {
          payload = { regra: raw };
        }
      } else {
        payload = { regra: raw };
      }
    } else {
      payload = { text: itemBody.trim() };
    }

    const res = await onCreateItem({
      item_type: itemType,
      title: itemTitle.trim(),
      payload,
      scope: stage?.scope ?? [],
      mandatory: itemMandatory,
    });
    if (res.error) {
      setItemFeedback(res.error);
      return;
    }
    setLastCreatedId(res.createdId ?? null);
    setItemFeedback(
      locale === "en"
        ? "Saved as draft! Open on Live Map to approve."
        : "Salvo como Rascunho! Clique ao lado para aprovar no Mapa Vivo."
    );
    setItemTitle("");
    setItemBody("");
    setItemMandatory(false);
  };

  return (
    <div className="mx-auto max-w-5xl space-y-5 p-6">
      {/* Faixa superior discreta */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-borderSubtle bg-panel px-4 py-3 text-xs text-ink-secondary shadow-card">
        <span>
          <strong className="text-ink-primary">{t.nav.overview}:</strong>{" "}
          {t.overview.captureSubtitle}
        </span>
      </div>

      {/* Painel de Início Rápido orientado à ação (estilo VS Code) quando falta projeto ou etapa */}
      {(!project || !stage) && (
        <section
          aria-labelledby="quick-start-heading"
          className="rounded-xl border border-brand-500/40 bg-panel p-5 shadow-card"
        >
          <div className="mb-4">
            <span className="inline-flex items-center gap-1.5 rounded-full bg-brand-600/15 px-2.5 py-0.5 text-[11px] font-semibold uppercase tracking-wider text-brand-600 dark:text-brand-400">
              <Compass className="h-3.5 w-3.5" /> {t.overview.quickStartTitle}
            </span>
            <h2
              id="quick-start-heading"
              className="mt-2 font-display text-base font-bold text-ink-primary"
            >
              {t.overview.quickStartSubtitle}
            </h2>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {/* Passo 1: Projeto */}
            <div
              className={`flex flex-col justify-between gap-3 rounded-lg border p-4 text-xs ${
                !project
                  ? "border-brand-500/60 bg-canvas ring-1 ring-brand-500/20"
                  : "border-emerald-500/40 bg-emerald-500/5"
              }`}
            >
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5 font-semibold text-ink-primary">
                  {project ? (
                    <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
                  ) : (
                    <FolderPlus className="h-4 w-4 shrink-0 text-brand-600 dark:text-brand-400" />
                  )}
                  <span>
                    {!project && hasProjects
                      ? locale === "en"
                        ? "1. Select a project"
                        : "1. Selecionar projeto"
                      : t.overview.quickStartStep1Title}
                  </span>
                </div>
                <p className="leading-relaxed text-ink-secondary">
                  {project
                    ? `${t.overview.quickStartStep1Done}: ${project.name}`
                    : hasProjects
                      ? locale === "en"
                        ? "Choose an existing project in the top selector to continue."
                        : "Selecione um projeto existente no seletor acima para continuar."
                      : t.overview.quickStartStep1Desc}
                </p>
              </div>
              {!project && !hasProjects && (
                <button
                  type="button"
                  onClick={() => {
                    setShowNewProject(true);
                    setShowNewStage(false);
                  }}
                  className="flex items-center justify-center gap-1.5 rounded-lg bg-brand-600 px-3 py-2 text-xs font-semibold text-white transition hover:bg-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500 focus:ring-offset-1"
                >
                  <FolderPlus className="h-3.5 w-3.5" /> {t.overview.quickStartStep1Cta}
                </button>
              )}
            </div>

            {/* Passo 2: Primeira Etapa */}
            <div
              className={`flex flex-col justify-between gap-3 rounded-lg border p-4 text-xs ${
                project && !stage
                  ? "border-brand-500/60 bg-canvas ring-1 ring-brand-500/20"
                  : "border-borderSubtle bg-canvas/60"
              }`}
            >
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5 font-semibold text-ink-primary">
                  <ListPlus className="h-4 w-4 shrink-0 text-brand-600 dark:text-brand-400" />
                  <span>{t.overview.quickStartStep2Title}</span>
                </div>
                <p className="leading-relaxed text-ink-secondary">
                  {project ? t.overview.quickStartStep2Desc : t.overview.quickStartStep2Waiting}
                </p>
              </div>
              {project && !stage && (
                <button
                  type="button"
                  onClick={() => {
                    setShowNewStage(true);
                    setShowNewProject(false);
                  }}
                  className="flex items-center justify-center gap-1.5 rounded-lg bg-brand-600 px-3 py-2 text-xs font-semibold text-white transition hover:bg-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500 focus:ring-offset-1"
                >
                  <ListPlus className="h-3.5 w-3.5" /> {t.overview.quickStartStep2Cta}
                </button>
              )}
            </div>

            {/* Passo 3: Pasta local opcional */}
            <div className="flex flex-col justify-between gap-3 rounded-lg border border-borderSubtle bg-canvas/60 p-4 text-xs">
              <div className="space-y-1.5">
                <div className="flex items-center gap-1.5 font-semibold text-ink-primary">
                  <ShieldCheck className="h-4 w-4 shrink-0 text-ink-muted" />
                  <span>{t.overview.quickStartStep3Title}</span>
                </div>
                <p className="leading-relaxed text-ink-secondary">
                  {t.overview.quickStartStep3Desc}
                </p>
              </div>
              <span className="text-[11px] font-medium text-ink-muted">
                {t.overview.quickStartStep3Ready}
              </span>
            </div>
          </div>
        </section>
      )}

      {/* Formulários expansíveis */}
      {showNewProject && (
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!newPrjName.trim() || !newPrjStar.trim()) return;
            const ok = await onCreateProject(newPrjName.trim(), newPrjStar.trim());
            if (ok === false) return;
            setNewPrjName("");
            setNewPrjStar("");
            setShowNewProject(false);
          }}
          className="space-y-2.5 rounded-xl border border-brand-500/40 bg-panel p-4 shadow-card"
        >
          <h3 className="flex items-center gap-1.5 text-xs font-semibold text-brand-600 dark:text-brand-400">
            <Plus className="h-3.5 w-3.5" /> {t.overview.createProjectTitle}
          </h3>
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            <input
              value={newPrjName}
              onChange={(e) => setNewPrjName(e.target.value)}
              placeholder={t.overview.projectNamePlaceholder}
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <input
              value={newPrjStar}
              onChange={(e) => setNewPrjStar(e.target.value)}
              placeholder={t.overview.projectStarPlaceholder}
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="submit"
              className="rounded-lg bg-brand-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-brand-500"
            >
              {t.overview.saveProjectBtn}
            </button>
            <button
              type="button"
              onClick={() => {
                setNewPrjName("");
                setNewPrjStar("");
                setShowNewProject(false);
              }}
              className="rounded-lg border border-borderSubtle bg-canvas px-4 py-1.5 text-xs font-medium text-ink-secondary hover:border-brand-500 hover:text-ink-primary"
            >
              {t.common.cancel}
            </button>
          </div>
        </form>
      )}

      {showNewStage && (
        <form
          onSubmit={async (e) => {
            e.preventDefault();
            if (!newStgTitle.trim() || !newStgObj.trim()) return;
            const scopes = newStgScope
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean);
            const ok = await onCreateStage(newStgTitle.trim(), newStgObj.trim(), scopes, []);
            if (ok === false) return;
            setNewStgTitle("");
            setNewStgObj("");
            setNewStgScope("");
            setShowNewStage(false);
          }}
          className="space-y-2.5 rounded-xl border border-brand-500/40 bg-panel p-4 shadow-card"
        >
          <h3 className="flex items-center gap-1.5 text-xs font-semibold text-brand-600 dark:text-brand-400">
            <Plus className="h-3.5 w-3.5" /> {t.overview.createStageTitle} {project?.name}
          </h3>
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3">
            <input
              value={newStgTitle}
              onChange={(e) => setNewStgTitle(e.target.value)}
              placeholder={t.overview.stageTitlePlaceholder}
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <input
              value={newStgObj}
              onChange={(e) => setNewStgObj(e.target.value)}
              placeholder={t.overview.stageObjPlaceholder}
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <input
              value={newStgScope}
              onChange={(e) => setNewStgScope(e.target.value)}
              placeholder={t.overview.stageScopePlaceholder}
              className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
          </div>
          <button
            type="submit"
            className="rounded-lg bg-brand-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-brand-500"
          >
            {t.overview.saveStageBtn}
          </button>
        </form>
      )}

      {/* Resumo do Projeto */}
      {project && (
        <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div>
              <span className="text-[11px] font-semibold uppercase tracking-wider text-brand-600 dark:text-brand-400">
                {t.overview.northStarLabel}
              </span>
              <h1 className="mt-1 font-display text-xl font-bold text-ink-primary">{project.name}</h1>
              <p className="mt-1.5 max-w-3xl text-sm text-ink-secondary">{project.north_star}</p>
              {stage && (
                <p className="mt-2 text-xs text-ink-muted">
                  <strong className="text-ink-primary">{t.overview.activeStageBadge}:</strong>{" "}
                  {stage.title} — {stage.objective}
                </p>
              )}
              {stage && (
                <button
                  type="button"
                  onClick={() => {
                    setShowNewStage(true);
                    setShowNewProject(false);
                  }}
                  className="mt-3 flex items-center gap-1 rounded-lg border border-brand-500/60 bg-brand-600/10 px-3 py-1.5 text-xs font-semibold text-brand-600 dark:text-brand-400 hover:bg-brand-600/20"
                >
                  <ListPlus className="h-3 w-3 shrink-0" /> {t.overview.newStageBtn}
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={onVerifySources}
              className="flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs font-medium text-ink-primary hover:border-brand-500"
            >
              <RefreshCw className="h-3.5 w-3.5" /> {t.overview.verifySourcesBtn}
            </button>
          </div>
          {verifyMessage && (
            <p className="mt-3 rounded-md border border-borderSubtle bg-canvas px-3 py-2 text-xs text-brand-700 dark:text-accent-cyan">
              {verifyMessage}
            </p>
          )}
        </div>
      )}

      {/* Central de Próximas Ações (determinística, até 3 prioridades) */}
      {project && stage && nextActions.length > 0 && (
        <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
          <div className="mb-3">
            <h2 className="flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
              <Compass className="h-4 w-4 text-brand-600 dark:text-brand-400" />{" "}
              {t.nextActions.title}
            </h2>
            <p className="mt-0.5 text-xs text-ink-muted">{t.nextActions.subtitle}</p>
          </div>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {nextActions.map((act) => (
              <div
                key={act.id}
                className="flex flex-col justify-between gap-3 rounded-lg border border-borderSubtle bg-canvas p-3.5 text-xs"
              >
                <div className="space-y-1">
                  <div className="flex items-center gap-1.5 font-semibold text-ink-primary">
                    {act.tone === "danger" || act.tone === "warn" ? (
                      <AlertTriangle
                        className={`h-3.5 w-3.5 shrink-0 ${
                          act.tone === "danger"
                            ? "text-rose-600 dark:text-rose-400"
                            : "text-amber-600 dark:text-amber-400"
                        }`}
                      />
                    ) : (
                      <CheckCircle2
                        className={`h-3.5 w-3.5 shrink-0 ${
                          act.tone === "ok"
                            ? "text-emerald-600 dark:text-emerald-400"
                            : "text-brand-600 dark:text-brand-400"
                        }`}
                      />
                    )}
                    <span>{act.title}</span>
                  </div>
                  <p className="text-[11px] leading-relaxed text-ink-muted">{act.reason}</p>
                </div>
                <button
                  type="button"
                  onClick={act.onClick}
                  className={`flex items-center justify-center gap-1.5 rounded-md px-3 py-1.5 text-[11px] font-semibold transition ${
                    act.tone === "brand"
                      ? "bg-brand-600 text-white hover:bg-brand-500"
                      : "border border-borderSubtle bg-panel text-ink-primary hover:border-brand-500"
                  }`}
                >
                  {act.cta} <ArrowRight className="h-3 w-3" />
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Cadastro principal — simples e sem exigir JSON */}
      {project && stage && (
        <div className="grid grid-cols-1 gap-5 md:grid-cols-2">
          <form
            onSubmit={handleAddItem}
            className="space-y-3 rounded-xl border border-borderSubtle bg-panel p-5 shadow-card"
          >
            <div>
              <h3 className="font-display text-sm font-semibold text-ink-primary">
                {t.overview.captureTitle}
              </h3>
              <p className="mt-0.5 text-xs text-ink-muted">{t.overview.captureSubtitle}</p>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <select
                value={itemType}
                onChange={(e) => setItemType(e.target.value as typeof itemType)}
                className="rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
              >
                <option value="hard_fact">{t.graph.types.hard_fact}</option>
                <option value="constraint">{t.graph.types.constraint}</option>
                <option value="narrative_summary">{t.graph.types.narrative_summary}</option>
                <option value="acceptance_criterion">{t.graph.types.acceptance_criterion}</option>
              </select>
              <label className="flex items-center gap-2 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-secondary">
                <input
                  type="checkbox"
                  checked={itemMandatory}
                  onChange={(e) => setItemMandatory(e.target.checked)}
                />
                {t.overview.mandatoryLabel}
              </label>
            </div>

            <input
              value={itemTitle}
              onChange={(e) => setItemTitle(e.target.value)}
              placeholder={t.overview.itemTitlePlaceholder}
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <textarea
              value={itemBody}
              onChange={(e) => setItemBody(e.target.value)}
              rows={3}
              placeholder={t.overview.itemTextPlaceholder}
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <button
              type="submit"
              className="rounded-lg bg-brand-600 px-4 py-2 text-xs font-semibold text-white hover:bg-brand-500"
            >
              {t.overview.saveItemBtn}
            </button>

            {itemFeedback && (
              <div
                className={`mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border p-2.5 text-xs ${
                  lastCreatedId
                    ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-800 dark:text-emerald-200"
                    : "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200"
                }`}
              >
                <span>{itemFeedback}</span>
                {lastCreatedId && (
                  <button
                    type="button"
                    onClick={() => onJumpToNode(lastCreatedId)}
                    className="flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 font-semibold text-white hover:bg-emerald-500"
                  >
                    {t.overview.inspectInMap} <ArrowRight className="h-3.5 w-3.5" />
                  </button>
                )}
              </div>
            )}
          </form>

          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (!decStatement.trim() || !decRationale.trim()) return;
              await onCreateDecision(decStatement.trim(), decRationale.trim());
              setDecStatement("");
              setDecRationale("");
            }}
            className="space-y-3 rounded-xl border border-borderSubtle bg-panel p-5 shadow-card"
          >
            <div>
              <h3 className="font-display text-sm font-semibold text-ink-primary">
                {t.overview.decisionTitle}
              </h3>
              <p className="mt-0.5 text-xs text-ink-muted">
                {locale === "en"
                  ? "Record key choices so AI never undoes settled decisions."
                  : "Guarde combinados importantes para a IA nunca desfazer o que você já decidiu."}
              </p>
            </div>
            <input
              value={decStatement}
              onChange={(e) => setDecStatement(e.target.value)}
              placeholder={t.overview.decisionStatementPlaceholder}
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <textarea
              value={decRationale}
              onChange={(e) => setDecRationale(e.target.value)}
              rows={3}
              placeholder={t.overview.decisionRationalePlaceholder}
              className="w-full rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
            />
            <button
              type="submit"
              className="rounded-lg bg-violet-600 px-4 py-2 text-xs font-semibold text-white hover:bg-violet-500"
            >
              {t.overview.saveDecisionBtn}
            </button>
          </form>
        </div>
      )}

      {/* Descoberta de Contexto Read-only (Marco 4A — opcional, sem funil obrigatório) */}
      {project && (
        <BootstrapReviewPanel
          project={project}
          stage={stage}
          onChanged={onCandidatesChanged}
        />
      )}

      {/* Skills */}
      {project && (
      <div className="rounded-xl border border-borderSubtle bg-panel p-5 shadow-card">
        <h2 className="mb-1 flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
          <ShieldCheck className="h-4 w-4 text-brand-600 dark:text-brand-400" />{" "}
          {t.overview.skillsTitle}
        </h2>
        <p className="mb-3 text-xs text-ink-muted">
          {locale === "en"
            ? "Enable only skills relevant to this project. Cockpit compiles them selectively per stage."
            : "Ative apenas os manuais úteis para este projeto. O Cockpit só envia quando fizer sentido para a etapa."}
        </p>
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {skills.map((skl) => (
            <div
              key={skl.id}
              className="flex items-center justify-between rounded-lg border border-borderSubtle bg-canvas p-3"
            >
              <div className="pr-3">
                <p className="font-mono text-xs font-semibold text-ink-primary">{skl.name}</p>
                <p className="mt-0.5 text-[11px] text-ink-muted">{skl.description}</p>
              </div>
              <button
                type="button"
                onClick={() => onToggleSkill(skl.id, !skl.enabled)}
                className={`shrink-0 rounded-md px-3 py-1 text-xs font-medium transition ${
                  skl.enabled
                    ? "bg-brand-600 text-white"
                    : "border border-borderSubtle bg-panel text-ink-secondary hover:bg-panelHover"
                }`}
              >
                {skl.enabled ? t.overview.skillEnabled : t.overview.skillDisabled}
              </button>
            </div>
          ))}
        </div>
      </div>
      )}

      {graph && graph.warnings.length > 0 && (
        <div className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-4 text-xs text-amber-800 dark:text-amber-200">
          <p className="mb-1 font-semibold">{t.decisionRoom.warningsTitle}</p>
          {graph.warnings.map((w, i) => (
            <p key={i}>• {w}</p>
          ))}
        </div>
      )}
    </div>
  );
}
