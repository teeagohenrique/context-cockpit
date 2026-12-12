import { useId } from "react";

export type BrandLogoVariant = "horizontal" | "compact" | "mark" | "mono";

interface BrandLogoProps {
  variant?: BrandLogoVariant;
  size?: number;
  className?: string;
}

/**
 * Logomarca vetorial original do Cockpit de Contexto.
 * Representa um núcleo geométrico de conhecimento governado conectado a nós estruturados.
 * Suporta 5 usos: horizontal (com subtítulo), compacta (sidebar), símbolo isolado (mark/favicon),
 * monocromática (mono) e adaptação automática aos temas claro e escuro via tokens CSS.
 */
export function BrandLogo({ variant = "horizontal", size = 34, className = "" }: BrandLogoProps) {
  const uid = useId().replace(/:/g, "");
  const gradHex = `cockpit-hex-${uid}`;
  const gradCore = `cockpit-core-${uid}`;
  const isMono = variant === "mono";

  const mark = (
    <svg
      width={size}
      height={size}
      viewBox="0 0 40 40"
      fill="none"
      aria-hidden="true"
      className="shrink-0"
    >
      {!isMono && (
        <defs>
          <linearGradient id={gradHex} x1="5" y1="5" x2="35" y2="35" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#6366F1" />
            <stop offset="55%" stopColor="#4F46E5" />
            <stop offset="100%" stopColor="#3730A3" />
          </linearGradient>
          <linearGradient id={gradCore} x1="15" y1="15" x2="25" y2="25" gradientUnits="userSpaceOnUse">
            <stop offset="0%" stopColor="#818CF8" />
            <stop offset="100%" stopColor="#4F46E5" />
          </linearGradient>
        </defs>
      )}

      {/* Moldura hexagonal de governança */}
      <path
        d="M20 3.5 L34.2 11.75 L34.2 28.25 L20 36.5 L5.8 28.25 L5.8 11.75 Z"
        fill={isMono ? "currentColor" : "#4F46E5"}
        fillOpacity={isMono ? 0.08 : 0.12}
        stroke={isMono ? "currentColor" : `url(#${gradHex})`}
        strokeWidth="1.9"
        strokeLinejoin="round"
      />

      {/* Conexões estruturais do núcleo para os nós governados */}
      <path
        d="M20 20 L12.2 15.4 M20 20 L27.8 15.4 M20 20 L20 29.4"
        stroke={isMono ? "currentColor" : "#6366F1"}
        strokeWidth="1.65"
        strokeLinecap="round"
      />
      <path
        d="M12.2 15.4 L20 10.9 L27.8 15.4"
        stroke={isMono ? "currentColor" : "#6366F1"}
        strokeOpacity={isMono ? 0.45 : 0.4}
        strokeWidth="1.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />

      {/* Nós satélites (conhecimento, decisão e rota ativa em ciano controlado) */}
      <circle cx="12.2" cy="15.4" r="2.45" fill={isMono ? "currentColor" : "#6366F1"} />
      <circle
        cx="27.8"
        cy="15.4"
        r="2.55"
        fill={isMono ? "currentColor" : "rgb(var(--accent-cyan))"}
      />
      <circle
        cx="20"
        cy="29.4"
        r="2.45"
        fill={isMono ? "currentColor" : "rgb(var(--accent-violet))"}
      />

      {/* Núcleo central de contexto */}
      <circle
        cx="20"
        cy="20"
        r="4.7"
        fill={isMono ? "currentColor" : `url(#${gradCore})`}
        stroke={isMono ? "none" : "rgb(var(--bg-sidebar))"}
        strokeWidth="1.4"
      />
      <circle cx="20" cy="20" r="1.55" fill={isMono ? "rgb(var(--bg-canvas))" : "#EEF2FF"} />
    </svg>
  );

  if (variant === "mark") {
    return (
      <span className={`inline-flex items-center ${className}`} aria-label="Cockpit">
        {mark}
      </span>
    );
  }

  return (
    <span className={`inline-flex items-center gap-2.5 select-none ${className}`}>
      {mark}
      <span className="flex flex-col leading-none">
        <span
          className={`font-display font-bold tracking-[0.14em] ${
            variant === "compact" ? "text-sm" : "text-[15px]"
          } ${isMono ? "text-current" : "text-ink-primary"}`}
        >
          COCKPIT
        </span>
        {variant === "horizontal" && (
          <span
            className={`mt-1 font-sans text-[9px] font-semibold uppercase tracking-[0.2em] ${
              isMono ? "text-current opacity-70" : "text-brand-600 dark:text-brand-400"
            }`}
          >
            CONTEXT GOVERNANCE
          </span>
        )}
      </span>
    </span>
  );
}
