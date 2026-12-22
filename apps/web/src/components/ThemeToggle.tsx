"use client";
import { useEffect, useState } from "react";
import { messages } from "../lib/messages";
import { applyTheme, readTheme, THEMES, type Theme } from "../lib/theme";

const t = messages.theme;

export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>("system");
  useEffect(() => {
    setTheme(readTheme());
  }, []);
  return (
    <label className="flex items-center gap-2 text-sm text-text-secondary">
      {t.label}
      <select
        data-testid="theme"
        className="min-h-8 rounded-sm border border-border-strong bg-bg-surface-1 px-2 text-sm text-text-primary pointer-coarse:min-h-11"
        value={theme}
        onChange={(e) => {
          const next = THEMES.find((x) => x === e.target.value) ?? "system";
          setTheme(next);
          applyTheme(next);
        }}
      >
        {THEMES.map((x) => (
          <option key={x} value={x}>
            {t[x]}
          </option>
        ))}
      </select>
    </label>
  );
}
