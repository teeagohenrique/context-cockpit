import { ArrowRight, Construction } from "lucide-react";

interface AreaPlaceholderViewProps {
  title: string;
  subtitle: string;
  backendStatus: string;
  actionLabel: string;
  onAction: () => void;
}

export function AreaPlaceholderView({
  title,
  subtitle,
  backendStatus,
  actionLabel,
  onAction,
}: AreaPlaceholderViewProps) {
  return (
    <div className="mx-auto max-w-3xl p-6">
      <div className="rounded-xl border border-borderSubtle bg-panel p-6 shadow-card">
        <div className="flex items-start justify-between gap-4">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-lg border border-amber-500/30 bg-amber-500/10 text-amber-500">
              <Construction className="h-5 w-5" />
            </div>
            <div>
              <h2 className="font-display text-base font-semibold text-ink-primary">{title}</h2>
              <p className="mt-0.5 text-xs text-ink-secondary">{subtitle}</p>
            </div>
          </div>
          <span className="rounded-md border border-amber-500/30 bg-amber-500/10 px-2 py-1 font-mono text-[11px] font-medium text-amber-600 dark:text-amber-400">
            {backendStatus}
          </span>
        </div>

        <div className="mt-5 flex items-center justify-end border-t border-borderSubtle pt-4">
          <button
            type="button"
            onClick={onAction}
            className="inline-flex items-center gap-1.5 rounded-lg border border-borderStrong bg-canvas px-3 py-1.5 text-xs font-medium text-ink-primary transition hover:border-amber-500/60"
          >
            <span>{actionLabel}</span>
            <ArrowRight className="h-3.5 w-3.5 text-amber-500" />
          </button>
        </div>
      </div>
    </div>
  );
}
