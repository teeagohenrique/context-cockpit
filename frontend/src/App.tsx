import { useCallback, useEffect, useState } from "react";
import { Compass, Network, Scale, PackageCheck, ClipboardList, HelpCircle } from "lucide-react";
import { api } from "./api";
import type {
  CompiledRouteResult,
  OutcomeRecord,
  PackageDiff,
  PackageRecord,
  Project,
  ProjectMetrics,
  ProjectSkillRecord,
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
  const [guideOpen, setGuideOpen] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem("cockpit_guide_seen") !== "1";
    } catch {
      return false;
    }
  });

  const closeGuide = () => {
    setGuideOpen(false);
    try {
      window.localStorage.setItem("cockpit_guide_seen", "1");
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
      ov: Record<string, "included" | "excluded">
    ) => {
      try {
        setError(null);
        const [g, comp, skls, pkgs, met] = await Promise.all([
          api.getStageGraph(stg.id, limit, activeRoute),
          api.compileStage(stg.id, limit, ov),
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
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Não foi possível conectar à API local.");
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (project && stage) {
      void loadStageData(project, stage, budgetLimit, route, overrides);
    }
  }, [project, stage, budgetLimit, route, overrides, loadStageData]);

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
        idempotencyKey
      );
      if (res.status !== "ok") {
        setError(`${res.message} ${JSON.stringify(res.details ?? {})}`);
        return false;
      }
      await loadStageData(project, stage, budgetLimit, chosenRoute, overrides);
      setTab("package");
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : "Erro inesperado ao aprovar pacote.");
      return false;
    }
  };

  const navItems: Array<{ id: TabId; label: string; icon: typeof Compass }> = [
    { id: "overview", label: "1. Visão", icon: Compass },
    { id: "graph", label: "2. Mapa Vivo", icon: Network },
    { id: "decision", label: "3. Sala de Decisão", icon: Scale },
    { id: "package", label: "4. Pacote Aprovado", icon: PackageCheck },
    { id: "outcomes", label: "5. Resultado", icon: ClipboardList },
  ];

  return (
    <div className="min-h-screen bg-canvas text-slate-100">
      <header className="flex h-14 items-center justify-between gap-2 border-b border-borderSubtle bg-panel px-4">
        <div className="flex items-center gap-2.5">
          <div className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-cyan-500/20 font-mono text-xs font-bold text-cyan-400">
            CC
          </div>
          <span className="hidden text-sm font-semibold tracking-tight text-slate-100 xl:inline">
            Cockpit
          </span>
          {projects.length > 0 && (
            <select
              aria-label="Projeto Ativo"
              value={project?.id ?? ""}
              onChange={(e) => void selectProjectById(e.target.value)}
              className="max-w-[160px] rounded-md border border-borderSubtle bg-canvas px-2 py-1 text-xs text-slate-200 focus:border-cyan-500 focus:outline-none"
            >
              {projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          )}
          {stages.length > 0 && (
            <select
              aria-label="Etapa Ativa"
              value={stage?.id ?? ""}
              onChange={(e) => {
                const stg = stages.find((s) => s.id === e.target.value) ?? null;
                setOverrides({});
                setStage(stg);
                if (project && stg) void loadStageData(project, stg, budgetLimit, route, {});
              }}
              className="max-w-[190px] rounded-md border border-borderSubtle bg-canvas px-2 py-1 text-xs text-cyan-300 focus:border-cyan-500 focus:outline-none"
            >
              {stages.map((s) => (
                <option key={s.id} value={s.id}>
                  {s.title}
                </option>
              ))}
            </select>
          )}
        </div>

        <nav className="flex items-center gap-1">
          {navItems.map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              onClick={() => setTab(id)}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                tab === id
                  ? "bg-cyan-500/20 text-cyan-300"
                  : "text-slate-400 hover:bg-panelHover hover:text-slate-200"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
            </button>
          ))}
        </nav>

        <div className="flex items-center gap-2 font-mono text-[11px]">
          {graph && (
            <>
              <span className="hidden rounded bg-canvas px-2 py-1 text-cyan-400 lg:inline">
                {graph.stats.nodes} itens
              </span>
              <span className="hidden rounded bg-canvas px-2 py-1 text-slate-300 lg:inline">
                {graph.stats.edges} ligações
              </span>
            </>
          )}
          <button
            onClick={() => setGuideOpen(true)}
            className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1 font-sans text-xs font-medium text-cyan-300 hover:border-cyan-500"
          >
            <HelpCircle className="h-3.5 w-3.5" /> Guia
          </button>
        </div>
      </header>

      <OnboardingGuide open={guideOpen} onClose={closeGuide} />

      {error && (
        <div className="border-b border-rose-500/40 bg-rose-500/10 px-4 py-2 text-xs text-rose-200">
          {error}
        </div>
      )}

      {tab === "overview" && (
        <ProjectOverview
          project={project}
          stage={stage}
          graph={graph}
          skills={skills}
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
    </div>
  );
}
