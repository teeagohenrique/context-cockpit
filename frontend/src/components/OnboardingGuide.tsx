import { useState } from "react";
import { Compass, Network, Scale, CopyCheck, X, ArrowRight, ArrowLeft } from "lucide-react";

interface Props {
  open: boolean;
  onClose: () => void;
}

const STEPS = [
  {
    title: "1. Diga o que a IA precisa saber",
    icon: Compass,
    color: "text-cyan-400",
    body: "Na aba '1. Meu Projeto', você cadastra informações importantes, regras do que a IA NÃO pode fazer e decisões já tomadas — em texto simples, sem precisar programar.",
    tip: "Tudo o que você cadastra nasce como Rascunho para você conferir antes de mandar para a IA.",
  },
  {
    title: "2. Veja e aprove no Mapa Visual",
    icon: Network,
    color: "text-violet-400",
    body: "Na aba '2. Mapa Visual', você enxerga como suas informações se conectam. Nós brilhantes entram no pacote; nós apagados ficaram de fora; borda amarela indica algo que precisa de revisão.",
    tip: "Use a caixa 'Pendentes de aprovação' à esquerda para aprovar itens novos com 1 clique.",
  },
  {
    title: "3. Escolha o melhor caminho",
    icon: Scale,
    color: "text-emerald-400",
    body: "Na aba '3. Escolher Caminho', o Cockpit monta duas opções sob o mesmo limite: Caminho Foco (direto ao ponto) e Caminho Cobertura (visão mais ampla).",
    tip: "Clique no caminho preferido, escreva em 1 linha por que escolheu e clique em Confirmar.",
  },
  {
    title: "4. Copie para sua IA e conte como foi",
    icon: CopyCheck,
    color: "text-amber-400",
    body: "Na aba '4. Copiar para a IA', clique em Copiar e cole o texto pronto no início da conversa no ChatGPT, Claude, Cursor ou Gemini. Depois, registre em '5. Como foi?' se deu certo.",
    tip: "Você pode reabrir este guia a qualquer momento clicando em '? Guia' no canto superior direito.",
  },
];

export function OnboardingGuide({ open, onClose }: Props) {
  const [step, setStep] = useState(0);
  if (!open) return null;

  const current = STEPS[step];
  const Icon = current.icon;
  const isLast = step === STEPS.length - 1;

  return (
    <div
      role="dialog"
      aria-label="Guia rápido do Cockpit de Contexto"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-lg rounded-2xl border border-borderSubtle bg-panel p-6 shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <span className="rounded-full bg-cyan-500/15 px-3 py-1 text-xs font-semibold text-cyan-300">
            Guia Rápido • Passo {step + 1} de {STEPS.length}
          </span>
          <button
            aria-label="Fechar guia"
            onClick={onClose}
            className="rounded-lg p-1 text-slate-400 hover:bg-panelHover hover:text-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mb-4 flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-canvas">
            <Icon className={`h-5 w-5 ${current.color}`} />
          </div>
          <h2 className="text-lg font-semibold text-slate-100">{current.title}</h2>
        </div>

        <p className="text-sm leading-relaxed text-slate-200">{current.body}</p>

        <div className="mt-4 rounded-xl border border-borderSubtle bg-canvas p-3 text-xs text-slate-300">
          <strong className="text-cyan-300">Dica:</strong> {current.tip}
        </div>

        <div className="mt-5 flex items-center justify-between">
          <button
            onClick={onClose}
            className="text-xs text-slate-400 hover:text-slate-200"
          >
            Pular guia
          </button>
          <div className="flex items-center gap-2">
            {step > 0 && (
              <button
                onClick={() => setStep((s) => s - 1)}
                className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-slate-200 hover:bg-panelHover"
              >
                <ArrowLeft className="h-3.5 w-3.5" /> Voltar
              </button>
            )}
            {!isLast ? (
              <button
                onClick={() => setStep((s) => s + 1)}
                className="flex items-center gap-1 rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
              >
                Próximo <ArrowRight className="h-3.5 w-3.5" />
              </button>
            ) : (
              <button
                onClick={onClose}
                className="rounded-lg bg-emerald-400 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-emerald-300"
              >
                Começar a usar
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
