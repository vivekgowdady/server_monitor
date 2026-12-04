import { useCallback } from "react";
import { resolvedTheme, setAppearance, useAppearance } from "./appearance";

export type Theme = "light" | "dark";

/** The light / dark switch in the app bar; the full choice lives in Settings → Appearance. */
export function useTheme(): [Theme, () => void] {
  const a = useAppearance();
  const theme = resolvedTheme(a);
  const toggle = useCallback(() => setAppearance({ theme: theme === "dark" ? "light" : "dark" }), [theme]);
  return [theme, toggle];
}
