import { Suspense, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { api } from "../lib/api";
import { every } from "../lib/poll";
import { useAppearance } from "../lib/appearance";
import { avatarUrl, useAuth } from "../lib/auth";
import { subscribe } from "../lib/live";
import type { Summary } from "../lib/incidents";
import { findNavItem, moreFor, tabsFor, type NavItem } from "../lib/nav";
import { useTheme } from "../lib/theme";
import GlobalSearch from "./GlobalSearch";
import Icon from "./Icon";
import Sidebar from "./Sidebar";

function useClickOutside(ref: React.RefObject<HTMLElement>, onOutside: () => void, active: boolean) {
  useEffect(() => {
    if (!active) return;
    const click = (e: MouseEvent) => { if (ref.current && !ref.current.contains(e.target as Node)) onOutside(); };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") onOutside(); };
    document.addEventListener("mousedown", click);
    document.addEventListener("keydown", key);
    return () => { document.removeEventListener("mousedown", click); document.removeEventListener("keydown", key); };
  }, [ref, onOutside, active]);
}

function Clock() {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => { const t = setInterval(() => setNow(new Date()), 1000); return () => clearInterval(t); }, []);
  return <div className="live-badge" title="Local time"><span className="pulse" /><span>{now.toLocaleTimeString()}</span></div>;
}

function Avatar({ name, size, photo }: { name: string; size: number; photo?: string | null }) {
  if (photo) return <img className="avatar" src={photo} alt="" width={size} height={size} style={{ width: size, height: size }} />;
  return (
    <span className="avatar avatar-initial" style={{ width: size, height: size, fontSize: Math.round(size * 0.42) }}>
      {name.slice(0, 1).toUpperCase()}
    </span>
  );
}

function useUrgentIncidents(): number {
  const [n, setN] = useState(0);
  useEffect(() => {
    let alive = true;
    const load = () => api<Summary>("/incidents/summary")
      .then((s) => { if (alive) setN(s.by_severity.critical + s.by_severity.high); }).catch(() => undefined);
    load();
    const stop = every(load, 30000);
    const off = subscribe("incidents", load);
    return () => { alive = false; stop(); off(); };
  }, []);
  return n;
}

/** Pages without their own icon get their initials, as in the side bar. */
export const initials = (label: string) => label.replace(/[^A-Za-z0-9 ]/g, "").split(" ").filter(Boolean).map((w) => w[0]).join("").slice(0, 2).toUpperCase();

function Tab({ item, badge }: { item: NavItem; badge?: number }) {
  return (
    <NavLink to={item.path} end={item.path === "/"} className={({ isActive }) => `navtab${isActive ? " active" : ""}`}>
      {item.icon === "dot" ? <span className="navtab-letters" aria-hidden="true">{initials(item.label)}</span> : <Icon name={item.icon} />}
      {item.label}
      {item.milestone !== "live" && <span className="ms-tag">{item.milestone}</span>}
      {!!badge && <span className="nav-count" title={`${badge} active critical/high incident${badge === 1 ? "" : "s"}`}>{badge}</span>}
    </NavLink>
  );
}

function MoreTab() {
  const { user } = useAuth();
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState({ top: 0, left: 0 });
  const ref = useRef<HTMLDivElement>(null);
  const location = useLocation();
  useClickOutside(ref, () => setOpen(false), open);
  useEffect(() => setOpen(false), [location.pathname]);
  const { topTabs } = useAppearance();
  if (!user) return null;
  const groups = moreFor(user, topTabs);
  if (groups.length === 0) return null;                 // every page is a tab: nothing left for "More"
  const active = groups.some((g) => g.items.some((i) => i.path === location.pathname));

  function toggle(e: React.MouseEvent<HTMLButtonElement>) {
    // The tab strip scrolls horizontally, so place the menu with fixed
    // coordinates instead of letting the strip clip it.
    const r = e.currentTarget.getBoundingClientRect();
    setPos({ top: r.bottom + 4, left: Math.max(12, Math.min(r.left, window.innerWidth - 312)) });
    setOpen((o) => !o);
  }

  return (
    <div className="navtab-more" ref={ref}>
      <button type="button" className={`navtab${active ? " active" : ""}`} aria-haspopup="true" aria-expanded={open} onClick={toggle}>
        <Icon name="grid" />More
      </button>
      {open && (
        <div className="more-menu" role="menu" style={{ top: pos.top, left: pos.left }}>
          {groups.map((g) => (
            <div key={g.label}>
              <div className="gs-group">{g.label}</div>
              {g.items.map((i) => (
                <Link key={i.path} to={i.path} role="menuitem" className="gs-item">
                  <span className="gs-txt"><b>{i.label}</b>{i.hint && <small>{i.hint}</small>}</span>
                  {i.milestone !== "live" && <span className="ms-tag">{i.milestone}</span>}
                </Link>
              ))}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function AccountMenu() {
  const { user, logout } = useAuth();
  const [theme, toggleTheme] = useTheme();
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useClickOutside(ref, () => setOpen(false), open);
  if (!user) return null;
  return (
    <>
      <button className="icon-btn" type="button" onClick={toggleTheme} title="Switch light / dark theme"
              aria-label="Switch light or dark theme">
        <Icon name={theme === "dark" ? "sun" : "moon"} />
      </button>
      <div className="account" ref={ref}>
        <button className="avatar-btn" type="button" aria-haspopup="true" aria-expanded={open}
                title={user.username} onClick={() => setOpen((o) => !o)}>
          <Avatar name={user.username} size={36} photo={avatarUrl(user)} />
        </button>
        <div className={`account-menu${open ? " open" : ""}`} role="menu">
          <div className="acc-hero">
            <div className="acc-hero-bg" />
            <div className="acc-hero-row">
              <span className="acc-avatar"><Avatar name={user.username} size={56} photo={avatarUrl(user)} /></span>
              <div className="acc-id">
                <div className="acc-name">{user.username}</div>
                <div className="acc-email">{user.email}</div>
              </div>
            </div>
            <div className="acc-badges">
              <span className={`badge ${user.is_admin ? "badge-admin" : "badge-info"}`}>{user.is_admin ? "Administrator" : "User"}</span>
              {user.totp_enabled ? <span className="badge badge-online">2FA on</span> : <span className="badge badge-warning">2FA off</span>}
            </div>
          </div>
          <div className="acc-list">
            <Link to="/profile" className="menu-item" role="menuitem" onClick={() => setOpen(false)}>
              <span className="mi-ico"><Icon name="user" /></span>
              <span className="mi-txt"><b>My profile</b><small>Photo, email, password, 2FA</small></span>
            </Link>
            {user.is_admin && (
              <Link to="/agents" className="menu-item" role="menuitem" onClick={() => setOpen(false)}>
                <span className="mi-ico"><Icon name="servers" /></span>
                <span className="mi-txt"><b>Agents</b><small>Install on Linux or Windows</small></span>
              </Link>
            )}
            <button type="button" className="menu-item" role="menuitem" onClick={toggleTheme}>
              <span className="mi-ico"><Icon name={theme === "dark" ? "sun" : "moon"} /></span>
              <span className="mi-txt"><b>{theme === "dark" ? "Light mode" : "Dark mode"}</b><small>Switch the colour theme</small></span>
            </button>
            <Link to="/appearance" className="menu-item" role="menuitem" onClick={() => setOpen(false)}>
              <span className="mi-ico"><Icon name="grid" /></span>
              <span className="mi-txt"><b>Appearance</b><small>Colours, size, side or top navigation</small></span>
            </Link>
          </div>
          <div className="acc-foot">
            <button type="button" className="btn btn-ghost acc-signout" onClick={logout}>
              <Icon name="signout" size={16} />Sign out
            </button>
          </div>
        </div>
      </div>
    </>
  );
}

const OTHER_TITLES: Record<string, string> = { "/profile": "My profile", "/appearance": "Appearance", "/agents": "Agents" };

/** Keeps --appbar-h in step with the header (its height changes with density and layout), for the side bar. */
/** Marks <html data-app> while the signed-in app is on screen, so the Appearance zoom applies here and not on sign-in. */
function useAppZoom() {
  useLayoutEffect(() => {
    const r = document.documentElement;
    r.setAttribute("data-app", "");
    return () => r.removeAttribute("data-app");
  }, []);
}

function useAppbarHeight(ref: React.RefObject<HTMLElement>) {
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => document.documentElement.style.setProperty("--appbar-h", `${el.getBoundingClientRect().height}px`));
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);
}

export default function Layout() {
  const { user } = useAuth();
  const location = useLocation();
  const [drawer, setDrawer] = useState(false);
  const header = useRef<HTMLElement>(null);
  useAppbarHeight(header);
  useAppZoom();
  useEffect(() => setDrawer(false), [location.pathname]);
  const urgent = useUrgentIncidents();
  const { topTabs } = useAppearance();
  if (!user) return null;
  const pageTitle = OTHER_TITLES[location.pathname] ?? findNavItem(location.pathname)?.label ?? (location.pathname === "/" ? "Dashboard" : "Page not found");
  const adminTabs = tabsFor(user, "admin", topTabs);

  return (
    <>
      <header id="appbar" ref={header}>
        <div className="appbar-row">
          <button type="button" className="icon-btn nav-burger" aria-label="Open menu" aria-expanded={drawer} onClick={() => setDrawer(true)}>
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round"><path d="M4 6h16M4 12h16M4 18h16" /></svg>
          </button>
          <Link className="logo-brand" to="/">
            <img className="logo-icon" src="/logo.png" alt="InfraPulse logo" />
            <span className="brand">
              <span><b>Infra</b><span className="brand-accent">Pulse</span></span>
              <small>Infrastructure observability</small>
            </span>
            <span className="brand-page">{pageTitle === "Home" ? "Dashboard" : pageTitle}</span>
          </Link>
          <div className="appbar-spacer" />
          <div className="appbar-actions">
            <GlobalSearch />
            <Clock />
            <AccountMenu />
          </div>
        </div>
        <nav className="navtabs" aria-label="Main">
          {tabsFor(user, "main", topTabs).map((i) => <Tab key={i.path} item={i} badge={i.path === "/incidents" ? urgent : 0} />)}
          <MoreTab />
          {adminTabs.length > 0 && <span className="navtab-sep" aria-hidden="true" />}
          {adminTabs.map((i) => <Tab key={i.path} item={i} />)}
        </nav>
      </header>
      <Sidebar open={drawer} onClose={() => setDrawer(false)} urgent={urgent} />
      <main id="main">
        <div id="content">
          <Suspense fallback={<div className="text-muted">Loading…</div>}><Outlet /></Suspense>
        </div>
      </main>
    </>
  );
}
