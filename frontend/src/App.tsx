import { useCallback, useEffect, useState } from "react";
import {
  Compass,
  Network,
  Scale,
  PackageCheck,
  ClipboardList,
  HelpCircle,
  Sun,
  Moon,
  HardDrive,
  Languages,
  FolderPlus,
} from "lucide-react";
import { BrandLogo } from "./components/BrandLogo";
import { useTheme } from "./contexts/ThemeContext";
import { useI18n } from "./contexts/I18nContext";
import { api } from "./api";
import type {
  CompiledRouteResult,
  OutcomeRecord,
  PackageDiff,
  PackageRecord,
  Project,
  ProjectMetrics,
  ProjectSkillRecord,
  ResourceSelectionInput,
  Stage,
  StageGraphResponse,
} from "./types";
import { ProjectOverview } from "./components/ProjectOverview";
import { ContextGraphView } from "./components/ContextGraphView";
import { DecisionRoomView } from "./components/DecisionRoomView";
import { PackageExportView } from "./components/PackageExportView";
import { OutcomesView } from "./components/OutcomesView";
import { OnboardingGuide } from "./components/OnboardingGuide";

type TabId = "overview" | "graph" | "decision" | "package" | "outcomes";

export default function App() {
  const { theme, toggleTheme } = useTheme();
  const { locale, setLocale, t } = useI18n();
  const [tab, setTab] = useState<TabId>("graph");
  const [projects, setProjects] = useState<Project[]>([]);
  const [stages, setStages] = useState<Stage[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [stage, setStage] = useState<Stage | null>(null);
  const [skills, setSkills] = useState<ProjectSkillRecord[]>([]);
  const [metrics, setMetrics] = useState<ProjectMetrics | null>(null);
  const [graph, setGraph] = useState<StageGraphResponse | null>(null);
  const [route, setRoute] = useState<"focus" | "coverage">("focus");
  const [budgetLimit, setBudgetLimit] = useState(1200);
  const [overrides, setOverrides] = useState<Record<string, "included" | "excluded">>({});
  const [resourceSelections, setResourceSelections] = useState<
    Record<string, ResourceSelectionInput[]>
  >({});
  const [compiled, setCompiled] = useState<{
    focus: CompiledRouteResult;
    coverage: CompiledRouteResult;
  } | null>(null);
  const [packages, setPackages] = useState<PackageRecord[]>([]);
  const [activePackage, setActivePackage] = useState<PackageRecord | null>(null);
  const [diff, setDiff] = useState<PackageDiff | null>(null);
  const [outcomes, setOutcomes] = useState<OutcomeRecord[]>([]);
  const [verifyMessage, setVerifyMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [focusNodeId, setFocusNodeId] = useState<string | null>(null);
  const [openNewProjectNonce, setOpenNewProjectNonce] = useState(0);
  const [openNewStageNonce, setOpenNewStageNonce] = useState(0);
  const [guideOpen, setGuideOpen] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("cockpit_guide_seen_v2") !== "1";
    } catch {
      return false;
    }
  });

  const closeGuide = () => {
    setGuideOpen(false);
    try {
      window.localStorage.setItem("cockpit_guide_seen_v2", "1");
    } catch {
      // Ignora indisponibilidade de localStorage
    }
  };

  const loadStageData = useCallback(
    async (
      prj: Project,
      stg: Stage,
      limit: number,
      activeRoute: "focus" | "coverage",
      ov: Record<string, "included" | "excluded">,
      resSel?: Record<string, ResourceSelectionInput[]>
    ) => {
      try {
        setError(null);
        const [g, comp, skls, pkgs, met] = await Promise.all([
          api.getStageGraph(stg.id, limit, activeRoute),
          api.compileStage(stg.id, limit, ov, resSel),
          api.listProjectSkills(prj.id),
          api.listPackages(stg.id),
          api.getProjectMetrics(prj.id),
        ]);
        setGraph(g);
        setCompiled(comp);
        setSkills(skls);
        setPackages(pkgs);
        setMetrics(met.data);
        if (pkgs.length > 0) {
          const latest = pkgs[pkgs.length - 1];
          setActivePackage(latest);
          const outs = await api.listOutcomes(latest.id);
          setOutcomes(outs);
          if (pkgs.length >= 2) {
            const d = await api.diffPackages(pkgs[pkgs.length - 2].id, latest.id);
            setDiff(d.data);
          } else {
            setDiff(null);
          }
        } else {
          setActivePackage(null);
          setOutcomes([]);
          setDiff(null);
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Erro ao carregar dados do Cockpit.");
      }
    },
    []
  );

  const selectProjectById = useCallback(
    async (projectId: string, allProjects?: Project[]) => {
      const list = allProjects ?? projects;
      const prj = list.find((p) => p.id === projectId) ?? null;
      setProject(prj);
      setOverrides({});
      setResourceSelections({});
      if (!prj) return;
      const stgs = await api.listStages(prj.id);
      setStages(stgs);
      if (stgs.length > 0) {
        setStage(stgs[0]);
        await loadStageData(prj, stgs[0], budgetLimit, route, {});
      } else {
        setStage(null);
        setGraph(null);
        setCompiled(null);
        setPackages([]);
        setTab("overview");
      }
    },
    [projects, budgetLimit, route, loadStageData]
  );

  useEffect(() => {
    (async () => {
      try {
        const list = await api.listProjects();
        setProjects(list);
        if (list.length > 0) {
          await selectProjectById(list[0].id, list);
        } else {
          setTab("overview");
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Não foi possível conectar à API local.");
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (project && stage) {
      void loadStageData(project, stage, budgetLimit, route, overrides, resourceSelections);
    }
  }, [project, stage, budgetLimit, route, overrides, resourceSelections, loadStageData]);

  const handleToggleOverride = (entityId: string, decision: "included" | "excluded") => {
    setOverrides((prev) => ({ ...prev, [entityId]: decision }));
  };

  const handleApprove = async (
    chosenRoute: "focus" | "coverage",
    rationale: string,
    expectedCompilationFingerprint: string,
    idempotencyKey: string
  ): Promise<boolean> => {
    if (!project || !stage) return false;
    try {
      const res = await api.approveStage(
        stage.id,
        chosenRoute,
        budgetLimit,
        rationale,
        overrides,
        expectedCompilationFingerprint,
        idempotencyKey,
        resourceSelections
      );
      if (res.status !== "ok") {
        setError(`${res.message} ${JSON.stringify(res.details ?? {})}`);
        return false;
      }
      await loadStageData(project, stage, budgetLimit, chosenRoute, overrides, resourceSelections);
      setTab("package");
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro inesperado ao aprovar pacote.");
      return false;
    }
  };

  const navGroups: Array<{
    groupLabel: string;
    items: Array<{ id: TabId; label: string; icon: typeof Compass }>;
  }> = [
    {
      groupLabel: t.nav.groupProject,
      items: [
        { id: "overview", label: t.nav.overview, icon: Compass },
        { id: "graph", label: t.nav.graph, icon: Network },
      ],
    },
    {
      groupLabel: t.nav.groupDev,
      items: [
        { id: "decision", label: t.nav.decision, icon: Scale },
        { id: "package", label: t.nav.package, icon: PackageCheck },
      ],
    },
    {
      groupLabel: t.nav.groupTrack,
      items: [{ id: "outcomes", label: t.nav.outcomes, icon: ClipboardList }],
    },
  ];

  return (
    <div className="flex min-h-screen flex-col bg-canvas text-ink-primary lg:flex-row">
      {/* Sidebar principal com logomarca, navegação e alternância de tema */}
      <aside className="flex shrink-0 flex-col border-b border-borderSubtle bg-sidebar lg:w-64 lg:border-b-0 lg:border-r">
        <div className="flex h-16 items-center justify-between border-b border-borderSubtle px-4">
          <BrandLogo variant="horizontal" size={34} />
          <div className="flex items-center gap-1.5 lg:hidden">
            <button
              type="button"
              onClick={toggleTheme}
              aria-label={theme === "dark" ? t.nav.enableLightAria : t.nav.enableDarkAria}
              className="rounded-lg border border-borderSubtle bg-canvas p-1.5 text-ink-secondary hover:border-brand-500 hover:text-brand-600 dark:hover:text-brand-400"
            >
              {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
            </button>
            <button
              type="button"
              onClick={() => setLocale(locale === "pt-BR" ? "en" : "pt-BR")}
              aria-label={t.common.language}
              className="rounded-lg border border-borderSubtle bg-canvas px-2 py-1.5 font-mono text-[11px] font-medium text-ink-secondary hover:border-brand-500 hover:text-ink-primary"
            >
              {locale === "pt-BR" ? "EN" : "PT-BR"}
            </button>
            <button
              type="button"
              onClick={() => setGuideOpen(true)}
              className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs font-medium text-brand-600 hover:border-brand-500 dark:text-brand-400"
            >
              <HelpCircle className="h-3.5 w-3.5" /> {t.common.guide}
            </button>
          </div>
        </div>

        <nav
          aria-label={t.nav.mainAria}
          className="flex gap-2 overflow-x-auto px-3 py-2.5 lg:flex-1 lg:flex-col lg:gap-4 lg:overflow-visible lg:py-4"
        >
          {navGroups.map((group) => (
            <div key={group.groupLabel} className="flex items-center gap-1 lg:block">
              <p className="mb-1 hidden px-2.5 text-[10px] font-semibold uppercase tracking-wider text-ink-muted lg:block">
                {group.groupLabel}
              </p>
              <div className="flex gap-1 lg:flex-col lg:space-y-0.5">
                {group.items.map(({ id, label, icon: Icon }) => {
                  const active = tab === id;
                  return (
                    <button
                      key={id}
                      type="button"
                      onClick={() => setTab(id)}
                      className={`group flex shrink-0 items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs font-medium transition ${
                        active
                          ? "bg-panelHover text-ink-primary ring-1 ring-borderStrong"
                          : "text-ink-secondary hover:bg-panelHover/60 hover:text-ink-primary"
                      }`}
                    >
                      <Icon
                        className={`h-4 w-4 shrink-0 transition ${
                          active
                            ? "text-brand-600 dark:text-brand-400"
                            : "text-ink-muted group-hover:text-ink-primary"
                        }`}
                      />
                      <span>{label}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>

        <div className="hidden space-y-2 border-t border-borderSubtle p-3 lg:block">
          <div className="grid grid-cols-2 gap-1.5">
            <button
              type="button"
              onClick={toggleTheme}
              aria-label={theme === "dark" ? t.nav.enableLightAria : t.nav.enableDarkAria}
              className="flex items-center justify-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-2 py-2 text-[11px] font-medium text-ink-secondary transition hover:border-brand-500/60 hover:text-ink-primary"
            >
              {theme === "dark" ? (
                <Sun className="h-3.5 w-3.5 text-accent-cyan" />
              ) : (
                <Moon className="h-3.5 w-3.5 text-brand-600" />
              )}
              <span>{theme === "dark" ? "Light" : "Dark"}</span>
            </button>
            <button
              type="button"
              onClick={() => setLocale(locale === "pt-BR" ? "en" : "pt-BR")}
              aria-label={t.common.language}
              className="flex items-center justify-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-2 py-2 text-[11px] font-medium text-ink-secondary transition hover:border-brand-500/60 hover:text-ink-primary"
            >
              <Languages className="h-3.5 w-3.5 text-brand-500" />
              <span>{locale === "pt-BR" ? "EN" : "PT-BR"}</span>
            </button>
          </div>

          <button
            type="button"
            onClick={() => setGuideOpen(true)}
            className="flex w-full items-center gap-2 rounded-lg border border-borderSubtle bg-canvas px-3 py-2 text-xs font-medium text-brand-600 transition hover:border-brand-500/60 dark:text-brand-400"
          >
            <HelpCircle className="h-3.5 w-3.5" /> {t.common.quickGuide}
          </button>

          <div className="flex items-center gap-2 rounded-lg bg-canvas/70 px-3 py-2 text-[11px] text-ink-muted">
            <HardDrive className="h-3.5 w-3.5 shrink-0 text-brand-500" />
            <span>{t.common.localBadge}</span>
          </div>
        </div>
      </aside>

      {/* Área principal */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex min-h-[3.5rem] flex-wrap items-center justify-between gap-2 border-b border-borderSubtle bg-panel/90 px-4 py-2 backdrop-blur">
          <div className="flex flex-wrap items-center gap-2.5">
            {projects.length > 0 && (
              <div className="flex items-center gap-1.5">
                <span className="hidden text-[11px] font-medium text-ink-muted sm:inline">
                  {t.common.project}
                </span>
                <select
                  aria-label={t.nav.activeProjectAria}
                  value={project?.id ?? ""}
                  onChange={(e) => void selectProjectById(e.target.value)}
                  className="max-w-[180px] rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs font-medium text-ink-primary focus:border-brand-500 focus:outline-none"
                >
                  {projects.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.name}
                    </option>
                  ))}
                </select>
              </div>
            )}
            {project && (
              <button
                type="button"
                onClick={() => {
                  setTab("overview");
                  setOpenNewProjectNonce((n) => n + 1);
                }}
                aria-label={t.overview.createProjectTitle}
                className="flex items-center gap-1.5 rounded-lg border border-brand-500/60 bg-brand-600/15 px-2.5 py-1.5 text-xs font-semibold text-ink-primary transition hover:bg-brand-600 hover:text-white focus:outline-none focus:ring-2 focus:ring-brand-500"
              >
                <FolderPlus className="h-3.5 w-3.5 text-brand-600 dark:text-brand-400" />
                <span>{t.overview.newProjectBtn}</span>
              </button>
            )}
            {stages.length > 0 && (
              <div className="flex items-center gap-1.5">
                <span className="hidden text-[11px] font-medium text-ink-muted sm:inline">
                  {t.common.stage}
                </span>
                <select
                  aria-label={t.nav.activeStageAria}
                  value={stage?.id ?? ""}
                  onChange={(e) => {
                    const stg = stages.find((s) => s.id === e.target.value) ?? null;
                    setOverrides({});
                    setResourceSelections({});
                    setStage(stg);
                    if (project && stg) void loadStageData(project, stg, budgetLimit, route, {}, {});
                  }}
                  className="max-w-[260px] rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1.5 text-xs font-medium text-brand-600 focus:border-brand-500 focus:outline-none dark:text-accent-cyan"
                >
                  {stages.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.title}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </div>

          <div className="flex items-center gap-2 font-mono text-[11px] tabular-nums">
            {graph && (
              <>
                <span className="rounded-md border border-borderSubtle bg-canvas px-2 py-1 text-brand-600 dark:text-accent-cyan">
                  {graph.stats.nodes} {t.common.items}
                </span>
                <span className="rounded-md border border-borderSubtle bg-canvas px-2 py-1 text-ink-secondary">
                  {graph.stats.edges} {t.common.links}
                </span>
              </>
            )}
          </div>
        </header>

        <OnboardingGuide open={guideOpen} onClose={closeGuide} />

        {error && (
          <div className="border-b border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs text-rose-700 dark:text-rose-200">
            {error}
          </div>
        )}

        <main className="flex-1">

      {tab === "overview" && (
        <ProjectOverview
          project={project}
          stage={stage}
          graph={graph}
          skills={skills}
          compiled={compiled}
          packages={packages}
          outcomes={outcomes}
          onNavigate={setTab}
          verifyMessage={verifyMessage}
          onCreateProject={async (name, northStar) => {
            const created = await api.createProject({ name, north_star: northStar });
            const list = [...projects, created];
            setProjects(list);
            await selectProjectById(created.id, list);
          }}
          onCreateStage={async (title, objective, scope, doneCriteria) => {
            if (!project) return;
            const created = await api.createStage(project.id, {
              title,
              objective,
              scope,
              done_criteria: doneCriteria,
            });
            const list = [...stages, created];
            setStages(list);
            setStage(created);
            await loadStageData(project, created, budgetLimit, route, {});
          }}
          onCreateItem={async (body) => {
            if (!project || !stage) return { error: "Selecione um projeto e uma etapa." };
            const res = await api.createItem(project.id, { ...body, stage_id: stage.id });
            if (res.status !== "ok") return { error: res.message };
            await loadStageData(project, stage, budgetLimit, route, overrides);
            return { createdId: res.data?.id };
          }}
          onJumpToNode={(nodeId) => {
            setFocusNodeId(nodeId);
            setTab("graph");
          }}
          onCreateDecision={async (statement, rationale) => {
            if (!project || !stage) return;
            await api.createDecision(project.id, {
              stage_id: stage.id,
              statement,
              rationale,
              scope: stage.scope,
            });
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
          onToggleSkill={async (skillId, enabled) => {
            if (!project || !stage) return;
            await api.toggleProjectSkill(project.id, skillId, enabled);
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
          onVerifySources={async () => {
            if (!project || !stage) return;
            const res = await api.verifySources(project.id);
            setVerifyMessage(res.message);
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
          onCandidatesChanged={async () => {
            if (!project || !stage) return;
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
          openNewProjectNonce={openNewProjectNonce}
          openNewStageNonce={openNewStageNonce}
        />
      )}

      {tab === "graph" && (
        <ContextGraphView
          graph={graph}
          route={route}
          budgetLimit={budgetLimit}
          initialSelectedNodeId={focusNodeId}
          onRouteChange={setRoute}
          onBudgetChange={setBudgetLimit}
          onGoToDecisionRoom={() => setTab("decision")}
          onUpdateItemState={async (itemId, state) => {
            if (!project || !stage) return;
            await api.updateItemState(itemId, state);
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
          onConfirmItemEvidence={async (itemId) => {
            const res = await api.confirmItemEvidence(itemId);
            if (res.status === "ok" && project && stage) {
              await loadStageData(project, stage, budgetLimit, route, overrides);
            }
            return res;
          }}
          onRetireItem={async (itemId, rationale) => {
            if (!project || !stage) return;
            await api.retireItem(itemId, rationale, stage.id);
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
          onRevokeDecision={async (decisionId, rationale) => {
            if (!project || !stage) return;
            await api.revokeDecision(decisionId, rationale);
            await loadStageData(project, stage, budgetLimit, route, overrides);
          }}
        />
      )}

      {tab === "decision" && (
        <DecisionRoomView
          focus={compiled?.focus ?? null}
          coverage={compiled?.coverage ?? null}
          budgetLimit={budgetLimit}
          overrides={overrides}
          onBudgetChange={setBudgetLimit}
          onToggleOverride={handleToggleOverride}
          onApprove={handleApprove}
          onGoToMap={() => setTab("graph")}
          projectId={project?.id ?? null}
          skills={skills}
          resourceSelections={resourceSelections}
          onResourceSelectionsChange={(skillId, next) =>
            setResourceSelections((prev) => ({ ...prev, [skillId]: next }))
          }
          onResourceCatalogChanged={async () => {
            if (project && stage) {
              await loadStageData(project, stage, budgetLimit, route, overrides, resourceSelections);
            }
          }}
        />
      )}

      {tab === "package" && (
        <PackageExportView
          packages={packages}
          activePackage={activePackage}
          diff={diff}
          onSelectPackage={async (pkg) => {
            setActivePackage(pkg);
            setOutcomes(await api.listOutcomes(pkg.id));
          }}
          onGoToOutcomes={() => setTab("outcomes")}
          onGoToNextStage={() => {
            setTab("overview");
            setOpenNewStageNonce((n) => n + 1);
          }}
        />
      )}

      {tab === "outcomes" && (
        <OutcomesView
          activePackage={activePackage}
          outcomes={outcomes}
          metrics={metrics}
          onRecordOutcome={async (body) => {
            if (!activePackage || !project || !stage) return false;
            try {
              const res = await api.createOutcome(activePackage.id, body);
              if (res.status !== "ok") {
                setError(res.message);
                return false;
              }
              await loadStageData(project, stage, budgetLimit, route, overrides);
              return true;
            } catch (err) {
              setError(err instanceof Error ? err.message : "Erro ao registrar resultado.");
              return false;
            }
          }}
        />
      )}
        </main>
      </div>
    </div>
  );
}
