import { useState } from "react";
import { Compass, Network, Scale, CopyCheck, X, ArrowRight, ArrowLeft } from "lucide-react";
import { useI18n } from "../contexts/I18nContext";

interface Props {
  open: boolean;
  onClose: () => void;
}

export function OnboardingGuide({ open, onClose }: Props) {
  const { t, locale } = useI18n();
  const [step, setStep] = useState(0);
  if (!open) return null;

  const steps = [
    {
      title: t.guide.step1Title,
      icon: Compass,
      color: "text-brand-600 dark:text-brand-400",
      body: t.guide.step1Desc,
    },
    {
      title: t.guide.step2Title,
      icon: Network,
      color: "text-violet-600 dark:text-violet-400",
      body: t.guide.step2Desc,
    },
    {
      title: t.guide.step3Title,
      icon: Scale,
      color: "text-emerald-600 dark:text-emerald-400",
      body: t.guide.step3Desc,
    },
    {
      title: t.guide.step4Title,
      icon: CopyCheck,
      color: "text-amber-600 dark:text-amber-400",
      body: t.guide.step4Desc,
    },
  ];

  const current = steps[step];
  const Icon = current.icon;
  const isLast = step === steps.length - 1;

  return (
    <div
      role="dialog"
      aria-label={t.guide.title}
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-lg rounded-2xl border border-borderSubtle bg-panel p-6 shadow-2xl">
        <div className="mb-4 flex items-center justify-between">
          <span className="rounded-full bg-brand-600/12 px-3 py-1 text-xs font-semibold text-brand-700 dark:bg-brand-500/20 dark:text-brand-400">
            {t.common.quickGuide} · {step + 1} / {steps.length}
          </span>
          <button
            type="button"
            aria-label={t.common.cancel}
            onClick={onClose}
            className="rounded-lg p-1 text-ink-muted hover:bg-panelHover hover:text-ink-primary"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mb-3 flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-borderSubtle bg-canvas">
            <Icon className={`h-5 w-5 ${current.color}`} />
          </div>
          <div>
            <h2 className="font-display text-lg font-semibold text-ink-primary">{current.title}</h2>
            <p className="text-xs text-ink-muted">{t.guide.subtitle}</p>
          </div>
        </div>

        <p className="text-sm leading-relaxed text-ink-secondary">{current.body}</p>

        <div className="mt-6 flex items-center justify-between">
          <button
            type="button"
            onClick={onClose}
            className="text-xs text-ink-muted hover:text-ink-primary"
          >
            {locale === "en" ? "Skip guide" : "Pular guia"}
          </button>
          <div className="flex items-center gap-2">
            {step > 0 && (
              <button
                type="button"
                onClick={() => setStep((s) => s - 1)}
                className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-secondary hover:bg-panelHover hover:text-ink-primary"
              >
                <ArrowLeft className="h-3.5 w-3.5" /> {locale === "en" ? "Back" : "Voltar"}
              </button>
            )}
            {!isLast ? (
              <button
                type="button"
                onClick={() => setStep((s) => s + 1)}
                className="flex items-center gap-1 rounded-lg bg-brand-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-brand-500"
              >
                {locale === "en" ? "Next" : "Próximo"} <ArrowRight className="h-3.5 w-3.5" />
              </button>
            ) : (
              <button
                type="button"
                onClick={onClose}
                className="rounded-lg bg-emerald-600 px-4 py-1.5 text-xs font-semibold text-white hover:bg-emerald-500"
              >
                {t.guide.closeBtn}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
