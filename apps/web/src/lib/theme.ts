export const THEMES = ["system", "dark", "light"] as const;
export type Theme = (typeof THEMES)[number];
const KEY = "agentrail-theme";

/** Runs in <head> before the first paint, so a stored choice never flashes. Keep in step with `applyTheme`. */
export const THEME_SCRIPT = `try{var t=localStorage.getItem("${KEY}");if(t==="dark"||t==="light")document.documentElement.dataset.theme=t}catch{}`;

export function readTheme(): Theme {
  const t = document.documentElement.dataset.theme;
  return t === "dark" || t === "light" ? t : "system";
}

export function applyTheme(t: Theme): void {
  if (t === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = t;
  try {
    if (t === "system") localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, t);
  } catch {
    // storage blocked: the choice lasts until the page is closed
  }
}
