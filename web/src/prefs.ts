export const THEME_KEY = "pulla.theme";
export const FONT_KEY = "pulla.font";
export const TOOLS_OPEN_KEY = "pulla.toolsOpen";

export type ThemePref = "light" | "dark" | "system";
export type FontPref = "small" | "medium" | "large";

export function getTheme(): ThemePref {
  const value = localStorage.getItem(THEME_KEY);
  return value === "dark" || value === "system" ? value : "light";
}

export function getFont(): FontPref {
  const value = localStorage.getItem(FONT_KEY);
  return value === "small" || value === "large" ? value : "medium";
}

export function toolsOpenDefault(): boolean {
  return localStorage.getItem(TOOLS_OPEN_KEY) === "1";
}

export function applyPrefs(root: HTMLElement | null = document.documentElement) {
  if (!root) return;
  const theme = getTheme();
  const systemDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  const dark = theme === "dark" || (theme === "system" && systemDark);
  root.classList.toggle("theme-dark", dark);
  root.dataset.font = getFont();
}

export function setTheme(value: ThemePref) {
  localStorage.setItem(THEME_KEY, value);
  applyPrefs();
}

export function setFont(value: FontPref) {
  localStorage.setItem(FONT_KEY, value);
  applyPrefs();
}

export function setToolsOpenDefault(open: boolean) {
  localStorage.setItem(TOOLS_OPEN_KEY, open ? "1" : "0");
}
