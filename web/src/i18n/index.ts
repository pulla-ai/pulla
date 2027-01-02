import { computed, ref } from "vue";
import { zh, type MessageKey } from "./zh";
import { en } from "./en";

export type Locale = "zh" | "en";
export type { MessageKey };

export const LOCALE_STORAGE_KEY = "pulla_locale";

const CATALOGS: Record<Locale, Record<MessageKey, string>> = { zh, en };

function detectInitialLocale(): Locale {
  try {
    if (typeof localStorage !== "undefined") {
      const saved = localStorage.getItem(LOCALE_STORAGE_KEY);
      if (saved === "zh" || saved === "en") return saved;
    }
  } catch {
    // Storage may be restricted in private browsing.
  }
  try {
    if (typeof navigator !== "undefined" && typeof navigator.language === "string" && navigator.language) {
      return navigator.language.toLowerCase().startsWith("zh") ? "zh" : "en";
    }
  } catch {
    // Ignore non-browser environments.
  }
  return "zh";
}

export const locale = ref<Locale>(detectInitialLocale());
export const isEn = computed(() => locale.value === "en");

let routeTitleKey: MessageKey | null = null;
let storageBound = false;

export function syncDocumentLocale(next: Locale = locale.value): void {
  if (typeof document === "undefined") return;
  document.documentElement.lang = next === "en" ? "en" : "zh-CN";
  const brand = next === "en" ? "Pulla" : "Pulla 普拉";
  document.title = routeTitleKey ? `${t(routeTitleKey)} · ${brand}` : brand;
}

export function setPageTitleKey(key: MessageKey | null): void {
  routeTitleKey = key;
  syncDocumentLocale(locale.value);
}

export function setLocale(next: Locale): void {
  const normalized: Locale = next === "en" ? "en" : "zh";
  locale.value = normalized;
  try {
    if (typeof localStorage !== "undefined") {
      localStorage.setItem(LOCALE_STORAGE_KEY, normalized);
    }
  } catch {
    // Ignore storage quota errors.
  }
  syncDocumentLocale(normalized);
}

export function toggleLocale(): Locale {
  const next: Locale = locale.value === "zh" ? "en" : "zh";
  setLocale(next);
  return next;
}

export function initI18n(): void {
  syncDocumentLocale(locale.value);
  if (storageBound || typeof window === "undefined") return;
  storageBound = true;
  window.addEventListener("storage", (event) => {
    if (event.key !== LOCALE_STORAGE_KEY) return;
    if (event.newValue === "zh" || event.newValue === "en") {
      locale.value = event.newValue;
      syncDocumentLocale(event.newValue);
    }
  });
}

export function t(key: MessageKey, params?: Record<string, string | number>): string {
  const template = CATALOGS[locale.value][key] ?? zh[key] ?? String(key);
  if (!params) return template;
  return template.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, name) =>
    Object.prototype.hasOwnProperty.call(params, name) ? String(params[name]) : match,
  );
}

export function requestErrorMessage(error: unknown, fallback: string): string {
  if (!(error instanceof Error)) return fallback;
  if (!("code" in error)) return error.message;
  switch (error.code) {
    case "skill_name_exists": return t("skill.nameExists");
    case "invalid_template_json": return locale.value === "zh" ? error.message : t("studio.list.importJsonInvalid");
    case "invalid_template_yaml": return t("studio.list.importYamlInvalid");
    default: return error.message;
  }
}

export function localeTag(): string {
  return locale.value === "en" ? "en-US" : "zh-CN";
}

export function formatDateTime(value?: string | null, opts?: Intl.DateTimeFormatOptions): string {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString(
    localeTag(),
    { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZoneName: "shortOffset", ...opts },
  );
}
