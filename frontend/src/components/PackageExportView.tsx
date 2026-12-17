import { useState } from "react";
import {
  Copy,
  Check,
  FileJson,
  FileText,
  Download,
  ArrowRight,
  ClipboardList,
  ListPlus,
} from "lucide-react";
import type {
  PackageDiff,
  PackageRecord,
  SnapshotExcludedResource,
  SnapshotSkillResource,
} from "../types";
import { humanReason } from "../utils/labels";
import { useI18n } from "../contexts/I18nContext";

interface Props {
  packages: PackageRecord[];
  activePackage: PackageRecord | null;
  diff: PackageDiff | null;
  onSelectPackage: (pkg: PackageRecord) => void;
  onGoToOutcomes?: () => void;
  onGoToNextStage?: () => void;
}

export function PackageExportView({
  packages,
  activePackage,
  diff,
  onSelectPackage,
  onGoToOutcomes,
  onGoToNextStage,
}: Props) {
  const { t, locale } = useI18n();
  const [format, setFormat] = useState<"markdown" | "json">("markdown");
  const [copied, setCopied] = useState(false);
  const [hashCopied, setHashCopied] = useState(false);

  if (packages.length === 0) {
    return (
      <div className="mx-auto max-w-4xl p-8 text-center text-sm text-ink-muted">
        {t.packageExport.emptyState}
      </div>
    );
  }

  const pkg = activePackage ?? packages[packages.length - 1];
  const snapshotSkills = Array.isArray(pkg.snapshot?.skills)
    ? (pkg.snapshot.skills as Array<{
        id?: string;
        name?: string;
        selected_resources?: SnapshotSkillResource[];
        excluded_resources?: SnapshotExcludedResource[];
      }>)
    : [];
  const includedN3 = snapshotSkills.flatMap((s) =>
    (s.selected_resources ?? []).map((r) => ({ skillName: s.name ?? s.id ?? "", ...r }))
  );
  const excludedN3 = snapshotSkills.flatMap((s) =>
    (s.excluded_resources ?? []).map((r) => ({ skillName: s.name ?? s.id ?? "", ...r }))
  );
  const content =
    format === "markdown" ? pkg.markdown_render : JSON.stringify(pkg.snapshot, null, 2);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  // Download direto do snapshot congelado e imutável (nunca recompila)
  const handleDownload = (ext: "md" | "json") => {
    const raw =
      ext === "md" ? pkg.markdown_render : JSON.stringify(pkg.snapshot, null, 2);
    const mime = ext === "md" ? "text/markdown;charset=utf-8" : "application/json;charset=utf-8";
    const blob = new Blob([raw], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `cockpit-v${pkg.version}-${pkg.id}.${ext}`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleCopyHash = async () => {
    await navigator.clipboard.writeText(pkg.content_hash);
    setHashCopied(true);
    setTimeout(() => setHashCopied(false), 1800);
  };

  return (
    <div className="mx-auto max-w-6xl space-y-6 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-borderSubtle bg-panel p-4 shadow-card">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">
            {t.packageExport.versionPrefix} {pkg.version} (
            {pkg.route === "focus" ? t.graph.focus : t.graph.coverage})
          </h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            {t.packageExport.rationaleLabel}:{" "}
            <span className="text-ink-primary">{pkg.approval_rationale}</span>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <select
            value={pkg.id}
            onChange={(e) => {
              const found = packages.find((p) => p.id === e.target.value);
              if (found) onSelectPackage(found);
            }}
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-ink-primary focus:border-brand-500 focus:outline-none"
          >
            {packages.map((p) => (
              <option key={p.id} value={p.id}>
                v{p.version} — {p.route === "focus" ? t.graph.focus : t.graph.coverage} (
                {p.estimated_tokens} tok)
              </option>
            ))}
          </select>
          <button
            type="button"
            onClick={() => setFormat("markdown")}
            className={`flex items-center gap-1 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
              format === "markdown"
                ? "border-brand-500 bg-brand-600 text-white"
                : "border-borderSubtle bg-canvas text-ink-secondary hover:text-ink-primary"
            }`}
          >
            <FileText className="h-3.5 w-3.5" /> Markdown
          </button>
          <button
            type="button"
            onClick={() => setFormat("json")}
            className={`flex items-center gap-1 rounded-lg border px-3 py-1.5 text-xs font-medium transition ${
              format === "json"
                ? "border-brand-500 bg-brand-600 text-white"
                : "border-borderSubtle bg-canvas text-ink-secondary hover:text-ink-primary"
            }`}
          >
            <FileJson className="h-3.5 w-3.5" /> JSON
          </button>
          <button
            type="button"
            onClick={handleCopy}
            className="flex items-center gap-1.5 rounded-lg bg-brand-600 px-4 py-1.5 text-xs font-semibold text-white transition hover:bg-brand-500"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? t.packageExport.copied : t.packageExport.copyMarkdown}
          </button>
          <button
            type="button"
            onClick={() => handleDownload("md")}
            className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-primary transition hover:border-brand-500"
          >
            <Download className="h-3.5 w-3.5" /> {t.packageExport.downloadMd}
          </button>
          <button
            type="button"
            onClick={() => handleDownload("json")}
            className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs font-medium text-ink-primary transition hover:border-brand-500"
          >
            <Download className="h-3.5 w-3.5" /> {t.packageExport.downloadJson}
          </button>
        </div>
      </div>

      {/* Próximo passo do ciclo contínuo (evita sensação de beco sem saída em Pacotes) */}
      {(onGoToOutcomes || onGoToNextStage) && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-brand-500/40 bg-panel p-4 shadow-card">
          <div className="space-y-0.5 text-xs">
            <p className="font-semibold text-ink-primary">
              {locale === "en"
                ? "Next step in the continuous cycle"
                : "Próximo passo do ciclo contínuo"}
            </p>
            <p className="text-ink-secondary">
              {locale === "en"
                ? "Copy the Markdown above, run it in your AI assistant, then log the outcome or open the next stage."
                : "Copie o Markdown acima, execute na sua IA e depois registre o retorno em Resultados ou abra a próxima etapa."}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {onGoToOutcomes && (
              <button
                type="button"
                onClick={onGoToOutcomes}
                className="flex items-center gap-1.5 rounded-lg bg-brand-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500"
              >
                <ClipboardList className="h-3.5 w-3.5" />
                {locale === "en" ? "Log in Outcomes" : "Registrar em Resultados"}
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            )}
            {onGoToNextStage && (
              <button
                type="button"
                onClick={onGoToNextStage}
                className="flex items-center gap-1.5 rounded-lg border border-borderSubtle bg-canvas px-3.5 py-2 text-xs font-semibold text-ink-primary transition hover:border-brand-500 focus:outline-none focus:ring-2 focus:ring-brand-500"
              >
                <ListPlus className="h-3.5 w-3.5 text-brand-600 dark:text-brand-400" />
                {locale === "en" ? "Create Next Stage" : "Criar próxima etapa"}
              </button>
            )}
          </div>
        </div>
      )}

      {diff && (
        <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs shadow-card">
          <p className="mb-2 font-semibold text-ink-primary">{t.packageExport.diffTitle}</p>
          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <div>
              <span className="font-medium text-emerald-600 dark:text-emerald-400">
                {t.packageExport.diffAdded} ({diff.added.length}):
              </span>{" "}
              <span className="text-ink-secondary">{diff.added.join(", ") || "—"}</span>
            </div>
            <div>
              <span className="font-medium text-rose-600 dark:text-rose-400">
                {t.packageExport.diffRemoved} ({diff.removed.length}):
              </span>{" "}
              <span className="text-ink-secondary">{diff.removed.join(", ") || "—"}</span>
            </div>
            <div>
              <span className="font-medium text-amber-600 dark:text-amber-400">
                {t.packageExport.diffChanged} ({diff.level_changed.length}):
              </span>{" "}
              <span className="text-ink-secondary">
                {diff.level_changed
                  .map((x) => `${x.entity_id} (${x.from_level}->${x.to_level})`)
                  .join(", ") || "—"}
              </span>
            </div>
          </div>
        </div>
      )}

      <div className="rounded-xl border border-borderSubtle bg-panel p-4 shadow-card">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-lg font-semibold text-slate-100">
              {t.packageExport.versionPrefix} {pkg.version} ({pkg.route})
            </h2>
            <p className="mt-0.5 text-xs text-ink-muted">
              {t.packageExport.contentHashLabel}:
            </p>
          </div>
          <div className="flex items-center gap-1.5">
            <span className="font-mono text-xs text-cyan-300 dark:text-accent-cyan">
              {pkg.content_hash}
            </span>
            <button
              type="button"
              onClick={handleCopyHash}
              className="flex items-center gap-1 rounded-lg border border-borderSubtle bg-canvas px-2.5 py-1 text-xs text-ink-primary focus:border-brand-500 focus:outline-none hover:border-brand-500"
            >
              {hashCopied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            </button>
          </div>
        </div>
      </div>

      <pre className="max-h-[65vh] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-borderSubtle bg-panel p-5 font-mono text-xs leading-relaxed text-ink-primary shadow-card">
        {content}
      </pre>

      {(includedN3.length > 0 || excludedN3.length > 0) && (
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
          <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs shadow-card">
            <p className="mb-2 font-semibold text-emerald-400">
              {t.n3Resources.packageIncludedTitle} ({includedN3.length})
            </p>
            <ul className="space-y-1.5">
              {includedN3.map((item) => (
                <li
                  key={`${item.skillName}-${item.resource_path}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded bg-canvas px-2.5 py-1.5"
                >
                  <span className="font-mono text-ink-primary">{item.resource_path}</span>
                  <span className="font-mono text-[11px] text-ink-muted">
                    {item.estimated_tokens ?? 0} tokens ·{" "}
                    {(item.observed_skill_commit_sha ?? item.authorized_skill_commit_sha ?? "").slice(0, 7)}
                  </span>
                </li>
              ))}
            </ul>
          </div>

          <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs shadow-card">
            <p className="mb-2 font-semibold text-amber-400">
              {t.n3Resources.packageExcludedTitle} ({excludedN3.length})
            </p>
            <ul className="space-y-1.5">
              {excludedN3.map((item) => (
                <li
                  key={`${item.skillName}-${item.resource_path}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded bg-canvas px-2.5 py-1.5"
                >
                  <span className="font-mono text-ink-primary">{item.resource_path}</span>
                  <span className="text-[11px] text-amber-300">
                    {humanReason(item.reason_code)}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </div>
  );
}