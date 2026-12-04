/** Side navigation (Settings → Appearance → Navigation: Side bar), and the ☰ drawer on phones in either layout. */
import { useState } from "react";
import { NavLink } from "react-router-dom";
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

export default function Sidebar({ open, onClose, urgent }: { open: boolean; onClose: () => void; urgent: number }) {
  const { user } = useAuth();
  const a = useAppearance();
  const [closed, setClosed] = useState<string[]>(() => { try { return JSON.parse(localStorage.getItem(KEY) || "[]"); } catch { return []; } });
  if (!user) return null;
  const toggleGroup = (g: string) => {
    const next = closed.includes(g) ? closed.filter((x) => x !== g) : [...closed, g];
    setClosed(next);
    try { localStorage.setItem(KEY, JSON.stringify(next)); } catch { /* private mode */ }
  };
  const admin = tabsFor(user, "admin");
  return (
    <>
      <div className={`sb-backdrop${open ? " open" : ""}`} onClick={onClose} />
      <aside className={`sidebar${open ? " mobile-open" : ""}`} aria-label="Main navigation">
        <div className="sb-head"><span>Menu</span>
          <button type="button" className="icon-btn" aria-label="Close menu" onClick={onClose}>✕</button></div>
        {tabsFor(user, "main").map((i) => <Item key={i.path} item={i} badge={i.path === "/incidents" ? urgent : 0} />)}
        {moreFor(user).map((g) => {
          const isClosed = closed.includes(g.label) && a.sideCollapsed === false;
          return (
            <div key={g.label}>
              <button type="button" className={`sb-group${isClosed ? " closed" : ""}`} onClick={() => toggleGroup(g.label)} aria-expanded={!isClosed}>
                <span>{g.label}</span><span className="chev">▾</span></button>
              {!isClosed && g.items.map((i) => <Item key={i.path} item={i} />)}
            </div>
          );
        })}
        {admin.length > 0 && <><div className="sb-sep" />{admin.map((i) => <Item key={i.path} item={i} />)}</>}
        {a.nav === "side" && (
          <div className="sb-foot">
            <button type="button" className="sb-item" style={{ width: "100%", background: "none", border: "none", cursor: "pointer", font: "inherit" }}
                    title={a.sideCollapsed ? "Expand the side bar" : "Collapse to icons"} onClick={() => setAppearance({ sideCollapsed: !a.sideCollapsed })}>
              <span className="sb-dot">{a.sideCollapsed ? "»" : "«"}</span><span className="sb-label">Collapse</span>
            </button>
          </div>)}
      </aside>
    </>
  );
}
