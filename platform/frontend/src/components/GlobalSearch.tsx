/** Universal search in the app bar: pages, servers, incidents, devices, databases, people… Ctrl+K or "/" to focus. */
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { NAV, hasPage } from "../lib/nav";
import Icon from "./Icon";

type Hit = { kind: string; title: string; sub: string; path: string; status?: string };
const GROUP: Record<string, string> = { page: "Pages", server: "Servers", incident: "Incidents", check: "Endpoints & devices", snmp: "SNMP devices",
  database: "Databases", dvr: "CCTV / DVR", oncall: "On-call", user: "Users" };
const ICON: Record<string, string> = { page: "grid", server: "servers", incident: "incident", check: "dot", snmp: "servers", database: "database",
  dvr: "home", oncall: "bell", user: "user" };
const PILL: Record<string, string> = { online: "online", ok: "online", up: "online", offline: "offline", down: "offline", critical: "offline",
  high: "offline", paused: "paused", warning: "paused", medium: "paused", disabled: "paused" };
const EXTRA = [{ label: "My profile", path: "/profile", hint: "Photo, email, password, 2FA, phone" },
  { label: "Appearance", path: "/appearance", hint: "Theme, colours, density, text size, side or top navigation" }];

function Mark({ text, q }: { text: string; q: string }) {
  const i = text.toLowerCase().indexOf(q.toLowerCase());
  if (!q || i < 0) return <>{text}</>;
  return <>{text.slice(0, i)}<mark>{text.slice(i, i + q.length)}</mark>{text.slice(i + q.length)}</>;
}

export default function GlobalSearch() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [q, setQ] = useState("");
  const [open, setOpen] = useState(false);
  const [mobile, setMobile] = useState(false);
  const [remote, setRemote] = useState<Hit[]>([]);
  const [busy, setBusy] = useState(false);
  const [sel, setSel] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);

  // Ctrl+K / ⌘K anywhere, or "/" when not typing in a field.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      const typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
      if ((e.key === "k" && (e.ctrlKey || e.metaKey)) || (e.key === "/" && !typing)) {
        e.preventDefault(); setMobile(true); setOpen(true); input.current?.focus(); input.current?.select();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  useEffect(() => {
    const click = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) { setOpen(false); setMobile(false); } };
    document.addEventListener("mousedown", click);
    return () => document.removeEventListener("mousedown", click);
  }, []);
  useEffect(() => { setOpen(false); setMobile(false); setQ(""); }, [location.pathname]);

  useEffect(() => {
    const term = q.trim();
    if (term.length < 2) { setRemote([]); return; }
    let alive = true;
    setBusy(true);
    const t = setTimeout(() => {
      api<{ results: Hit[] }>(`/search?q=${encodeURIComponent(term)}`)
        .then((d) => { if (alive) setRemote(d.results); })
        .catch(() => { if (alive) setRemote([]); })
        .finally(() => { if (alive) setBusy(false); });
    }, 180);
    return () => { alive = false; clearTimeout(t); };
  }, [q]);

  const pages: Hit[] = useMemo(() => {
    const term = q.trim().toLowerCase();
    if (!user || !term) return [];
    const items = NAV.flatMap((g) => g.items.map((i) => ({ ...i, group: g.label })))
      .filter((i) => (!i.page || hasPage(user, i.page)) && (!i.visible || i.visible(user)));
    return [...items.map((i) => ({ label: i.label, path: i.path, hint: i.hint ?? i.group })), ...EXTRA]
      .map((i) => ({ ...i, rank: i.label.toLowerCase().startsWith(term) ? 0 : i.label.toLowerCase().includes(term) ? 1
        : (i.hint ?? "").toLowerCase().split(/\W+/).some((w) => w.startsWith(term)) ? 2 : 9 }))
      .filter((i) => i.rank < 9).sort((x, y) => x.rank - y.rank)
      .slice(0, 5).map((i) => ({ kind: "page", title: i.label, sub: i.hint, path: i.path }));
  }, [q, user]);

  const hits = useMemo(() => [...pages, ...remote], [pages, remote]);
  useEffect(() => setSel(0), [hits.length]);

  function go(h: Hit | undefined) {
    if (!h) return;
    navigate(h.path); setOpen(false); setMobile(false); setQ(""); input.current?.blur();
  }
  function onKey(e: React.KeyboardEvent) {
    if (e.key === "ArrowDown") { e.preventDefault(); setSel((s) => Math.min(hits.length - 1, s + 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setSel((s) => Math.max(0, s - 1)); }
    else if (e.key === "Enter") { e.preventDefault(); go(hits[sel]); }
    else if (e.key === "Escape") { setOpen(false); setMobile(false); input.current?.blur(); }
  }
  useEffect(() => { box.current?.querySelector(".gs-item.active")?.scrollIntoView({ block: "nearest" }); }, [sel]);

  const term = q.trim();
  let last = "";
  return (
    <>
      <button type="button" className="icon-btn gsearch-btn" aria-label="Search" onClick={() => { setMobile(true); setOpen(true); setTimeout(() => input.current?.focus(), 0); }}>
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></svg>
      </button>
      <div className={`gsearch${mobile ? " mobile-open" : ""}`} ref={box} role="search">
        <svg className="gsearch-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><circle cx="11" cy="11" r="7" /><path d="M20 20l-3.5-3.5" /></svg>
        <input ref={input} type="search" value={q} placeholder="Search servers, incidents, devices, pages…" aria-label="Search everything"
               aria-expanded={open && !!term} aria-controls="gsearch-results" autoComplete="off" spellCheck={false}
               onChange={(e) => { setQ(e.target.value); setOpen(true); }} onFocus={() => setOpen(true)} onKeyDown={onKey} />
        <span className="gsearch-kbd">Ctrl K</span>
        <div id="gsearch-results" className={`gsearch-results${open && term ? " open" : ""}`} role="listbox">
          {hits.map((h, i) => {
            const head = h.kind !== last ? (last = h.kind, <div key={`g-${h.kind}`} className="gs-group">{GROUP[h.kind] ?? h.kind}</div>) : null;
            return [head,
              <a key={`${h.kind}-${h.path}-${h.title}-${i}`} href={h.path} role="option" aria-selected={i === sel} className={`gs-item${i === sel ? " active" : ""}`}
                 onMouseEnter={() => setSel(i)} onClick={(e) => { e.preventDefault(); go(h); }}>
                <span className={`gs-ico k-${h.kind}`}><Icon name={ICON[h.kind] ?? "dot"} /></span>
                <span className="gs-txt"><b><Mark text={h.title} q={term} /></b>{h.sub && <small><Mark text={h.sub} q={term} /></small>}</span>
                {h.status && PILL[h.status] && <span className={`gs-pill ${PILL[h.status]}`}>{h.status}</span>}
              </a>];
          })}
          {term.length >= 2 && !busy && hits.length === 0 && <div className="gs-empty">Nothing matches “{term}”.</div>}
          {term.length < 2 && hits.length === 0 && <div className="gs-empty">Keep typing…</div>}
          {busy && hits.length === 0 && term.length >= 2 && <div className="gs-empty">Searching…</div>}
          {hits.length > 0 && <div className="gs-hint"><span><kbd>↑</kbd><kbd>↓</kbd>move</span><span><kbd>Enter</kbd>open</span><span><kbd>Esc</kbd>close</span></div>}
        </div>
      </div>
    </>
  );
}
