import { useCallback, useState } from "react";

export type Theme = "light" | "dark";

/** Same storage key ("rmTheme") as the legacy app, so the choice carries over. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(
    () => (document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark"),
  );
  const toggle = useCallback(() => {
    const next: Theme = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("rmTheme", next); } catch { /* private mode */ }
    setTheme(next);
  }, []);
  return [theme, toggle];
}
