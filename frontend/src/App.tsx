import { useCallback, useEffect, useState } from "react";
import { Compass, Network, Scale, PackageCheck, ClipboardList } from "lucide-react";
import { api } from "./api";
import type {
  CompiledRouteResult,
  OutcomeRecord,
  PackageDiff,
  PackageRecord,
  Project,
  ProjectSkillRecord,
  Stage,
  StageGraphResponse,
} from "./types";
import { ProjectOverview } from "./components/ProjectOverview";
import { ContextGraphView } from "./components/ContextGraphView";
import { DecisionRoomView } from "./components/DecisionRoomView";
import { PackageExportView } from "./components/PackageExportView";
import { OutcomesView } from "./components/OutcomesView";

type TabId = "overview" | "graph" | "decision" | "package" | "outcomes";

export default function App() {
  const [tab, setTab] = useState<TabId>("graph");
  const [projects, setProjects] = useState<Project[]>([]);
  const [project, setProject] = useState<Project | null>(null);
  const [stage, setStage] = useState<Stage | null>(null);
  const [skills, setSkills] = useState<ProjectSkillRecord[]>([]);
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

  const loadStageData = useCallback(
    async (prj: Project, stg: Stage, limit: number, activeRoute: "focus" | "coverage", ov: Record<string, "included" | "excluded">) => {
      try {
        setError(null);
        const [g, comp, skls, pkgs] = await Promise.all([
          api.getStageGraph(stg.id, limit, activeRoute),
          api.compileStage(stg.id, limit, ov),
          api.listProjectSkills(prj.id),
          api.listPackages(stg.id),
        ]);
        setGraph(g);
        setCompiled(comp);
        setSkills(skls);
        setPackages(pkgs);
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
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Erro ao carregar dados do Cockpit.");
      }
    },
    []
  );

  useEffect(() => {
    (async () => {
      try {
        const list = await api.listProjects();
        setProjects(list);
        if (list.length > 0) {
          const prj = list[0];
          setProject(prj);
          const stages = await api.listStages(prj.id);
          if (stages.length > 0) {
            setStage(stages[0]);
            await loadStageData(prj, stages[0], 1200, "focus", {});
          }
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : "Não foi possível conectar à API local.");
      }
    })();
  }, [loadStageData]);

  useEffect(() => {
    if (project && stage) {
      void loadStageData(project, stage, budgetLimit, route, overrides);
    }
  }, [project, stage, budgetLimit, route, overrides, loadStageData]);

  const handleToggleOverride = (entityId: string, decision: "included" | "excluded") => {
    setOverrides((prev) => ({ ...prev, [entityId]: decision }));
  };

  const handleApprove = async (chosenRoute: "focus" | "coverage", rationale: string) => {
    if (!project || !stage) return;
    const res = await api.approveStage(stage.id, chosenRoute, budgetLimit, rationale, overrides);
    if (res.status !== "ok") {
      setError(`${res.message} ${JSON.stringify(res.details ?? {})}`);
      return;
    }
    await loadStageData(project, stage, budgetLimit, chosenRoute, overrides);
    setTab("package");
  };

  const navItems: Array<{ id: TabId; label: string; icon: typeof Compass }> = [
    { id: "overview", label: "Visão", icon: Compass },
    { id: "graph", label: "Mapa Vivo", icon: Network },
    { id: "decision", label: "Sala de Decisão", icon: Scale },
    { id: "package", label: "Pacote Aprovado", icon: PackageCheck },
    { id: "outcomes", label: "Resultado", icon: ClipboardList },
  ];

  return (
    <div className="min-h-screen bg-canvas text-slate-100">
      <header className="flex h-14 items-center justify-between border-b border-borderSubtle bg-panel px-4">
        <div className="flex items-center gap-3">
          <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-cyan-500/20 font-mono text-xs font-bold text-cyan-400">
            CC
          </div>
          <span className="text-sm font-semibold tracking-tight text-slate-100">
            Cockpit de Contexto
          </span>
          {projects.length > 0 && (
            <span className="hidden rounded-md border border-borderSubtle bg-canvas px-2.5 py-1 text-xs text-slate-300 md:inline">
              {project?.name}
            </span>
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
              <span className="rounded bg-canvas px-2 py-1 text-cyan-400">
                {graph.stats.nodes} nodes
              </span>
              <span className="rounded bg-canvas px-2 py-1 text-slate-300">
                {graph.stats.edges} edges
              </span>
            </>
          )}
        </div>
      </header>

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
          onRouteChange={setRoute}
          onBudgetChange={setBudgetLimit}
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
          onRecordOutcome={async (body) => {
            if (!activePackage) return;
            await api.createOutcome(activePackage.id, body);
            setOutcomes(await api.listOutcomes(activePackage.id));
          }}
        />
      )}
    </div>
  );
}
