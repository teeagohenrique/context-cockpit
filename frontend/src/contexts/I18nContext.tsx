import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { ptBR } from "../i18n/pt-BR";
import { en } from "../i18n/en";

export type Locale = "pt-BR" | "en";

type TranslationTree = typeof ptBR | typeof en;

interface I18nContextValue {
  locale: Locale;
  setLocale: (loc: Locale) => void;
  t: TranslationTree;
  formatNumber: (value: number) => string;
}

const STORAGE_KEY = "cockpit_locale";

const I18nContext = createContext<I18nContextValue>({
  locale: "pt-BR",
  setLocale: () => undefined,
  t: ptBR,
  formatNumber: (v) => String(v),
});

function readInitialLocale(): Locale {
  try {
    const saved = window.localStorage.getItem(STORAGE_KEY);
    if (saved === "pt-BR" || saved === "en") {
      return saved;
    }
  } catch {
    // Fallback seguro
  }
  return "pt-BR";
}

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(readInitialLocale);

  useEffect(() => {
    document.documentElement.lang = locale;
    try {
      window.localStorage.setItem(STORAGE_KEY, locale);
    } catch {
      // Ignora indisponibilidade de localStorage
    }
  }, [locale]);

  const value = useMemo<I18nContextValue>(() => {
    const dict = locale === "en" ? en : ptBR;
    const nf = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
    return {
      locale,
      setLocale: (loc: Locale) => setLocaleState(loc),
      t: dict,
      formatNumber: (v: number) => nf.format(v),
    };
  }, [locale]);

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
}

export function useI18n(): I18nContextValue {
  return useContext(I18nContext);
}
