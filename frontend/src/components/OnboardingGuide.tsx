import {
  BookOpen,
  CheckCircle2,
  Compass,
  FileSearch,
  Layers,
  Network,
  Scale,
} from "lucide-react";
import { useI18n } from "../contexts/I18nContext";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function OnboardingGuide({ open, onClose }: Props) {
  const { locale } = useI18n();
  if (!open) return null;

  const isEn = locale === "en";

  const categories = isEn
    ? [
        { name: "Active Stage", desc: "Goal and scope keywords of what you are solving right now." },
        { name: "Facts", desc: "Objective, verifiable technical rules of the project." },
        { name: "Decisions", desc: "Architectural choices already settled so AI never undoes them." },
        { name: "Constraints", desc: "Hard limits and prohibitions AI must respect." },
        { name: "Criteria", desc: "Conditions required to consider the stage done." },
        { name: "Summaries", desc: "Broader narrative context about modules or flows." },
        { name: "Skills", desc: "Technical playbooks included only when matching the stage scope." },
        { name: "Evidence", desc: "Real files/sources with SHA-256 hash backing a fact." },
      ]
    : [
        { name: "Etapa Ativa", desc: "Objetivo e palavras-chave do que você está resolvendo agora." },
        { name: "Fatos", desc: "Regras técnicas objetivas e verificáveis do projeto." },
        { name: "Decisões", desc: "Combinados já tomados para a IA nunca desfazer o que foi decidido." },
        { name: "Restrições", desc: "Limites e proibições que a IA precisa respeitar." },
        { name: "Critérios", desc: "Condições para considerar a etapa pronta." },
        { name: "Resumos", desc: "Contexto explicativo mais amplo sobre módulos ou fluxos." },
        { name: "Skills", desc: "Manuais técnicos que só entram quando combinam com o escopo da etapa." },
        { name: "Evidências", desc: "Arquivos e fontes reais com hash SHA-256 que comprovam um fato." },
      ];

  const states = isEn
    ? [
        { name: "Approved", desc: "Authorized by you to enter compiled packages." },
        { name: "Pending", desc: "Newly captured items awaiting your review and approval." },
        { name: "Needs review", desc: "The underlying source changed; verify before reusing." },
        { name: "Revoked", desc: "No longer valid; kept in history but excluded from new packages." },
        { name: "Included in package", desc: "Nodes selected by the compiler within your token budget." },
      ]
    : [
        { name: "Aprovados", desc: "Autorizados por você para entrar nos pacotes compilados." },
        { name: "Pendentes", desc: "Recém-capturados; aguardam sua revisão e aprovação." },
        { name: "Em revisão", desc: "A fonte original mudou; precisa conferir antes de reutilizar." },
        { name: "Revogados", desc: "Não valem mais; ficam no histórico, mas não entram em pacotes novos." },
        { name: "Incluídos no pacote", desc: "Nós selecionados pelo compilador dentro do seu teto de tokens." },
      ];

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="welcome-terms-title"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
    >
      <div className="flex max-h-[90vh] w-full max-w-3xl flex-col overflow-hidden rounded-2xl border border-borderStrong bg-panel shadow-2xl">
        {/* Cabeçalho fixo */}
        <div className="border-b border-borderSubtle bg-canvas/80 px-6 py-4">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-brand-600 dark:text-brand-400">
            <BookOpen className="h-4 w-4" />
            <span>
              {isEn
                ? "Before you start · How Context Cockpit works"
                : "Antes de começar · Termo de Uso do Context Cockpit"}
            </span>
          </div>
          <h2
            id="welcome-terms-title"
            className="mt-1 font-display text-lg font-bold text-ink-primary"
          >
            {isEn
              ? "Decide what AI needs to know before spending tokens"
              : "Decida o que a IA precisa saber antes de gastar tokens"}
          </h2>
          <p className="mt-1 text-xs text-ink-secondary">
            {isEn
              ? "100% local, deterministic (no LLM required), and always under human approval."
              : "100% local, determinístico (sem depender de LLM) e sempre sob sua aprovação."}
          </p>
        </div>

        {/* Corpo com rolagem */}
        <div className="space-y-5 overflow-y-auto px-6 py-5 text-xs leading-relaxed text-ink-secondary">
          {/* 1. O que faz e ciclo contínuo */}
          <section className="space-y-2 rounded-xl border border-borderSubtle bg-canvas p-4">
            <h3 className="flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
              <Compass className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              {isEn
                ? "1. What it does (and how the continuous cycle works)"
                : "1. Para que serve (e como funciona o ciclo contínuo)"}
            </h3>
            <p>
              {isEn
                ? "Context Cockpit organizes your project's rules, decisions, and evidence locally in SQLite and compiles an exact Markdown/JSON context package within your token budget to paste into your AI assistant."
                : "O Context Cockpit organiza regras, decisões e evidências do seu projeto localmente em SQLite e monta um pacote enxuto em Markdown/JSON dentro do seu teto de tokens para você entregar à sua IA."}
            </p>
            <p className="rounded-lg border border-borderSubtle bg-panel px-3 py-2 font-medium text-ink-primary">
              {isEn
                ? "Continuous cycle: Overview (Project + Stage) -> Live Map (review & approve) -> Decision Room (Focus vs Coverage) -> Packages (copy & run in AI) -> Outcomes (log results) -> Next Stage."
                : "Ciclo contínuo: Visão geral (Projeto + Etapa) -> Mapa Vivo (revisar e aprovar) -> Sala de decisão (Foco vs Cobertura) -> Pacotes (copiar e rodar na IA) -> Resultados (registrar o retorno) -> Próxima etapa."}
            </p>
            <p className="text-[11px] text-ink-muted">
              {isEn
                ? "Important: the token limit (e.g. 1200) is the maximum size of the context package sent to AI — Cockpit does not write code or modify your repository files."
                : "Importante: o limite de tokens (ex.: 1200) é o tamanho máximo do pacote de contexto enviado à IA — o Cockpit não escreve código nem altera arquivos da sua pasta."}
            </p>
          </section>

          {/* 2. Descoberta Read-only */}
          <section className="space-y-2 rounded-xl border border-borderSubtle bg-canvas p-4">
            <h3 className="flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
              <FileSearch className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              {isEn
                ? "2. Context Discovery (Read-only · Milestone 4A)"
                : "2. Descoberta de Contexto (Read-only · Marco 4A)"}
            </h3>
            <p>
              {isEn
                ? "Instead of typing every technical fact manually, you can authorize a local project folder in Overview. Cockpit reads pyproject.toml and package.json strictly read-only and queues up to 5 suggestions at a time, prioritized for the active stage."
                : "Em vez de digitar cada fato técnico manualmente, você pode autorizar uma pasta local em Visão geral. O Cockpit lê pyproject.toml e package.json somente em modo leitura e guarda até 5 sugestões por vez em uma fila separada, priorizando o que combina com a etapa ativa."}
            </p>
            <p>
              {isEn
                ? "Think-first flow: you inspect the real source excerpt first (marked Unverified), click 'View suggestion', and decide item by item: Promote, Edit & promote, or Discard — there is no 'Approve all' button."
                : "Fluxo 'pensar primeiro': você lê primeiro o trecho real do arquivo (com selo Ainda não conferido), clica em 'Ver sugestão' e decide item por item: Promover, Editar e promover ou Descartar — não existe botão 'Aprovar tudo'."}
            </p>
          </section>

          {/* 3. Categorias e Filtros por estado */}
          <section className="space-y-3 rounded-xl border border-borderSubtle bg-canvas p-4">
            <h3 className="flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
              <Network className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              {isEn
                ? "3. Live Map glossary: Categories & Status filters"
                : "3. Glossário do Mapa Vivo: Categorias e Filtros por estado"}
            </h3>

            <div>
              <p className="mb-1.5 flex items-center gap-1.5 font-semibold text-ink-primary">
                <Layers className="h-3.5 w-3.5 text-brand-600 dark:text-brand-400" />
                {isEn ? "Graph categories" : "Categorias do grafo"}
              </p>
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {categories.map((cat) => (
                  <div
                    key={cat.name}
                    className="rounded-lg border border-borderSubtle bg-panel px-3 py-2"
                  >
                    <span className="font-semibold text-ink-primary">{cat.name}:</span>{" "}
                    <span>{cat.desc}</span>
                  </div>
                ))}
              </div>
            </div>

            <div>
              <p className="mb-1.5 font-semibold text-ink-primary">
                {isEn
                  ? "Status filters (Status vs. Verification)"
                  : "Filtros por estado (Situação vs. Conferência)"}
              </p>
              <ul className="space-y-1 pl-4 list-disc">
                {states.map((st) => (
                  <li key={st.name}>
                    <strong className="text-ink-primary">{st.name}:</strong> {st.desc}
                  </li>
                ))}
              </ul>
              <p className="mt-2 text-[11px] text-ink-muted">
                {isEn
                  ? "Note: 'Status' is your human approval; 'Verification' is technical proof via evidence or test. Approving an item does not mark it as verified."
                  : "Atenção: 'Situação' é a sua aprovação humana; 'Conferência' é a comprovação técnica por evidência ou teste. Aprovar um item não o marca automaticamente como conferido."}
              </p>
            </div>
          </section>

          {/* 4. Foco vs Cobertura */}
          <section className="space-y-2 rounded-xl border border-borderSubtle bg-canvas p-4">
            <h3 className="flex items-center gap-2 font-display text-sm font-semibold text-ink-primary">
              <Scale className="h-4 w-4 text-brand-600 dark:text-brand-400" />
              {isEn
                ? "4. Focus vs. Coverage: what is the difference?"
                : "4. Foco vs. Cobertura: qual é a diferença?"}
            </h3>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="rounded-lg border border-borderSubtle bg-panel p-3">
                <p className="font-semibold text-ink-primary">
                  {isEn ? "Focus Route (Depth)" : "Rota de Foco (Profundidade)"}
                </p>
                <p className="mt-1">
                  {isEn
                    ? "Prioritizes fewer items closely tied to the current stage, included in full detail (N2). Best for bug fixes and surgical changes."
                    : "Prioriza menos itens, mais ligados diretamente à etapa atual, em texto completo (N2). Ideal para corrigir bugs ou mudanças cirúrgicas."}
                </p>
              </div>
              <div className="rounded-lg border border-borderSubtle bg-panel p-3">
                <p className="font-semibold text-ink-primary">
                  {isEn ? "Coverage Route (Breadth)" : "Rota de Cobertura (Amplitude)"}
                </p>
                <p className="mt-1">
                  {isEn
                    ? "Spreads the same token budget across more areas of the project, using compact summaries (N1) when needed. Best for new features touching multiple modules."
                    : "Distribui o mesmo teto de tokens por mais frentes do projeto, usando resumos compactos (N1) quando necessário. Ideal para novas funcionalidades que tocam vários módulos."}
                </p>
              </div>
            </div>
          </section>
        </div>

        {/* Rodapé fixo com confirmação */}
        <div className="flex flex-wrap items-center justify-between gap-3 border-t border-borderSubtle bg-canvas/80 px-6 py-4">
          <p className="text-[11px] text-ink-muted">
            {isEn
              ? "You can reopen this guide anytime from 'Quick guide' in the sidebar."
              : "Você pode reabrir este termo quando quiser em 'Guia rápido' na barra lateral."}
          </p>
          <button
            type="button"
            onClick={onClose}
            className="flex items-center gap-2 rounded-lg bg-brand-600 px-5 py-2 text-xs font-semibold text-white transition hover:bg-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500 focus:ring-offset-1"
          >
            <CheckCircle2 className="h-4 w-4" />
            {isEn
              ? "OK, I understand — start using Cockpit"
              : "OK, entendi — começar a usar o Cockpit"}
          </button>
        </div>
      </div>
    </div>
  );
}
