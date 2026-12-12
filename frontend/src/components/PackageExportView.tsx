import { useState } from "react";
import { Copy, Check, FileJson, FileText } from "lucide-react";
import type { PackageDiff, PackageRecord } from "../types";

interface Props {
  packages: PackageRecord[];
  activePackage: PackageRecord | null;
  diff: PackageDiff | null;
  onSelectPackage: (pkg: PackageRecord) => void;
}

export function PackageExportView({ packages, activePackage, diff, onSelectPackage }: Props) {
  const [format, setFormat] = useState<"markdown" | "json">("markdown");
  const [copied, setCopied] = useState(false);

  if (packages.length === 0) {
    return (
      <div className="mx-auto max-w-4xl p-8 text-center text-sm text-slate-400">
        Nenhum pacote aprovado ainda para esta etapa. Vá até a <strong>Sala de Decisão</strong> para
        aprovar e congelar o primeiro snapshot.
      </div>
    );
  }

  const pkg = activePackage ?? packages[packages.length - 1];
  const content =
    format === "markdown" ? pkg.markdown_render : JSON.stringify(pkg.snapshot, null, 2);

  const handleCopy = async () => {
    await navigator.clipboard.writeText(content);
    setCopied(true);
    setTimeout(() => setCopied(false), 1800);
  };

  return (
    <div className="mx-auto max-w-6xl space-y-5 p-6">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-borderSubtle bg-panel p-4">
        <div>
          <h2 className="text-lg font-semibold text-slate-100">
            Texto Pronto para a IA — Versão {pkg.version} ({pkg.route === "focus" ? "Foco" : "Cobertura"})
          </h2>
          <p className="mt-1 text-xs text-slate-300">
            Clique em <strong>Copiar texto pronto</strong> e cole no início da conversa no ChatGPT,
            Claude, Cursor ou Gemini.
          </p>
          <p className="mt-1 text-xs text-slate-400">
            Motivo da escolha: <span className="text-slate-200">{pkg.approval_rationale}</span>
          </p>
        </div>
        <div className="flex items-center gap-2">
          <select
            value={pkg.id}
            onChange={(e) => {
              const found = packages.find((p) => p.id === e.target.value);
              if (found) onSelectPackage(found);
            }}
            className="rounded-lg border border-borderSubtle bg-canvas px-3 py-1.5 text-xs text-slate-200"
          >
            {packages.map((p) => (
              <option key={p.id} value={p.id}>
                v{p.version} — {p.route} ({p.estimated_tokens} tok)
              </option>
            ))}
          </select>
          <button
            onClick={() => setFormat("markdown")}
            className={`flex items-center gap-1 rounded-lg px-3 py-1.5 text-xs font-medium ${
              format === "markdown" ? "bg-cyan-500 text-slate-950" : "bg-canvas text-slate-300"
            }`}
          >
            <FileText className="h-3.5 w-3.5" /> Markdown
          </button>
          <button
            onClick={() => setFormat("json")}
            className={`flex items-center gap-1 rounded-lg px-3 py-1.5 text-xs font-medium ${
              format === "json" ? "bg-cyan-500 text-slate-950" : "bg-canvas text-slate-300"
            }`}
          >
            <FileJson className="h-3.5 w-3.5" /> JSON
          </button>
          <button
            onClick={handleCopy}
            className="flex items-center gap-1.5 rounded-lg bg-cyan-500 px-4 py-1.5 text-xs font-semibold text-slate-950 hover:bg-cyan-400"
          >
            {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            {copied ? "Copiado!" : "Copiar texto pronto"}
          </button>
        </div>
      </div>

      {diff && (
        <div className="rounded-xl border border-borderSubtle bg-panel p-4 text-xs">
          <p className="mb-2 font-semibold text-slate-200">
            Diff em relação ao pacote anterior
          </p>
          <div className="grid grid-cols-3 gap-3">
            <div>
              <span className="text-emerald-400">Adicionados ({diff.added.length}):</span>{" "}
              {diff.added.join(", ") || "nenhum"}
            </div>
            <div>
              <span className="text-rose-400">Removidos ({diff.removed.length}):</span>{" "}
              {diff.removed.join(", ") || "nenhum"}
            </div>
            <div>
              <span className="text-amber-400">Nível alterado ({diff.level_changed.length}):</span>{" "}
              {diff.level_changed.map((x) => `${x.entity_id} (${x.from_level}->${x.to_level})`).join(", ") || "nenhum"}
            </div>
          </div>
        </div>
      )}

      <pre className="max-h-[65vh] overflow-auto whitespace-pre-wrap break-words rounded-xl border border-borderSubtle bg-panel p-5 font-mono text-xs leading-relaxed text-slate-200">
        {content}
      </pre>
    </div>
  );
}
