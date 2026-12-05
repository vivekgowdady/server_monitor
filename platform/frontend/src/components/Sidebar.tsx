/** Side navigation (Settings → Appearance → Navigation: Side bar), and the ☰ drawer on phones in either layout. */
import { useState, type ReactNode } from "react";
import { NavLink, useLocation } from "react-router-dom";
import { setAppearance, useAppearance } from "../lib/appearance";
import { useAuth } from "../lib/auth";
import { moreFor, tabsFor, type NavItem } from "../lib/nav";
import Icon from "./Icon";

const KEY = "ipSidebarClosed";

function Item({ item, badge }: { item: NavItem; badge?: number }) {
  const letters = item.label.replace(/[^A-Za-z0-9 ]/g, "").split(" ").filter(Boolean).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  return (
    <NavLink to={item.path} end={item.path === "/"} title={item.hint ? `${item.label}: ${item.hint}` : item.label}
             className={({ isActive }) => `sb-item${isActive ? " active" : ""}`}>
      {item.icon === "dot" ? <span className="sb-dot">{letters}</span> : <Icon name={item.icon} />}
      <span className="sb-label">{item.label}</span>
      {!!badge && <span className="nav-count">{badge}</span>}
    </NavLink>
  );
}

const Chevron = () => (
  <svg className="chev" viewBox="0 0 16 16" width="12" height="12" aria-hidden="true"><path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
);

/** A section of the side bar that opens and closes; the choice is remembered in this browser. */
function Section({ label, count, closed, hasActive, onToggle, children, current }: { label: string; count: number; closed: boolean; hasActive: boolean;
  onToggle: () => void; children: ReactNode; current: ReactNode[] }) {
  return (
    <div className={`sb-section${closed ? " closed" : ""}`}>
      <button type="button" className={`sb-group${closed ? " closed" : ""}`} onClick={onToggle} aria-expanded={!closed}
              title={closed ? `Show ${label}` : `Hide ${label}`}>
        <span className="sb-group-label">{label}</span>
        {closed && <span className={`sb-group-count${hasActive ? " on" : ""}`}>{count}</span>}
        <Chevron />
      </button>
      {/* A closed section still shows the page you're on, so you never lose your place. */}
      {closed ? current.length > 0 && <div className="sb-section-items">{current}</div> : <div className="sb-section-items">{children}</div>}
    </div>
  );
}

export default function Sidebar({ open, onClose, urgent }: { open: boolean; onClose: () => void; urgent: number }) {
  const { user } = useAuth();
  const a = useAppearance();
  const { pathname } = useLocation();
  const [closed, setClosed] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch { return []; } });
  if (!user) return null;
  const save = (next: string[]) => {
    setClosed(next);
    try { localStorage.setItem(KEY, JSON.stringify(next)); } catch { /* private mode */ }
  };
  const main = tabsFor(user, "main", a.topTabs);
  const admin = tabsFor(user, "admin", a.topTabs);
  const sections: { label: string; items: NavItem[] }[] = [
    { label: "Main", items: main }, ...moreFor(user, a.topTabs), { label: "Admin", items: admin },
  ].filter((s) => s.items.length > 0);
  const isActive = (i: NavItem) => (i.path === "/" ? pathname === "/" : pathname === i.path || pathname.startsWith(i.path + "/"));
  // Icons-only mode shows every icon; otherwise honour the open / closed choice.
  const isClosed = (label: string) => !a.sideCollapsed && closed.includes(label);
  const allClosed = sections.every((s) => closed.includes(s.label));
  return (
    <>
      <div className={`sb-backdrop${open ? " open" : ""}`} onClick={onClose} />
      <aside className={`sidebar${open ? " mobile-open" : ""}`} aria-label="Main navigation">
        <div className="sb-head"><span>Menu</span>
          <button type="button" className="icon-btn" aria-label="Close menu" onClick={onClose}>✕</button></div>
        {!a.sideCollapsed && sections.length > 1 && (
          <div className="sb-tools">
            <button type="button" onClick={() => save(allClosed ? [] : sections.map((s) => s.label))}>
              {allClosed ? "Expand all" : "Collapse all"}
            </button>
          </div>)}
        {sections.map((s) => (
          <Section key={s.label} label={s.label} count={s.items.length} closed={isClosed(s.label)} hasActive={s.items.some(isActive)}
                   onToggle={() => save(closed.includes(s.label) ? closed.filter((x) => x !== s.label) : [...closed, s.label])}
                   current={s.items.filter(isActive).map((i) => <Item key={i.path} item={i} badge={i.path === "/incidents" ? urgent : 0} />)}>
            {s.items.map((i) => <Item key={i.path} item={i} badge={i.path === "/incidents" ? urgent : 0} />)}
          </Section>))}
        {a.nav === "side" && (
          <div className="sb-foot">
            <button type="button" className="sb-item" style={{ width: "100%", background: "none", border: "none", cursor: "pointer", font: "inherit", textAlign: "left" }}
                    title={a.sideCollapsed ? "Expand the side bar" : "Collapse to icons"} onClick={() => setAppearance({ sideCollapsed: !a.sideCollapsed })}>
              <span className="sb-dot">{a.sideCollapsed ? "»" : "«"}</span><span className="sb-label">{a.sideCollapsed ? "Expand" : "Icons only"}</span>
            </button>
          </div>)}
      </aside>
    </>
  );
}
