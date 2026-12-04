import { lazy, Suspense } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router-dom";
import Layout from "./components/Layout";
import { useAuth } from "./lib/auth";
import { allNavItems, hasPage } from "./lib/nav";
import Alerts from "./pages/Alerts";
import DbMonitor from "./pages/DbMonitor";
import Dvr from "./pages/Dvr";
import DvrHospital from "./pages/DvrHospital";
import IncidentDetail from "./pages/IncidentDetail";
import Incidents from "./pages/Incidents";
import Login from "./pages/Login";
import Profile from "./pages/Profile";
import Placeholder from "./pages/Placeholder";
import Servers from "./pages/Servers";
import Settings from "./pages/Settings";
import TwoFactorSetup from "./pages/TwoFactorSetup";
import Users from "./pages/Users";

// Charts (ECharts) load only when a server is opened.
const ServerDetail = lazy(() => import("./pages/ServerDetail"));
const Reports = lazy(() => import("./pages/Reports"));
const Endpoints = lazy(() => import("./pages/Endpoints"));
const Overview = lazy(() => import("./pages/Overview"));
const Agents = lazy(() => import("./pages/Agents"));
const Capacity = lazy(() => import("./pages/Capacity"));
const Logs = lazy(() => import("./pages/Logs"));
const Apps = lazy(() => import("./pages/Apps"));
const Terminal = lazy(() => import("./pages/Terminal"));
const Review = lazy(() => import("./pages/Review"));
const Cloud = lazy(() => import("./pages/Cloud"));
const Inventory = lazy(() => import("./pages/Inventory"));
const Vms = lazy(() => import("./pages/Vms"));
const Security = lazy(() => import("./pages/Security"));
const Backups = lazy(() => import("./pages/Backups"));
const Topology = lazy(() => import("./pages/Topology"));
const Analytics = lazy(() => import("./pages/Analytics"));
const Automation = lazy(() => import("./pages/Automation"));
const Docs = lazy(() => import("./pages/Docs"));
const Privacy = lazy(() => import("./pages/Privacy"));
const Audit = lazy(() => import("./pages/Audit"));
const DbHealth = lazy(() => import("./pages/DbHealth"));
const OnCall = lazy(() => import("./pages/OnCall"));
const NetworkTools = lazy(() => import("./pages/NetworkTools"));
const AppearanceSettings = lazy(() => import("./components/AppearanceSettings"));
const ScheduledReports = lazy(() => import("./pages/ScheduledReports"));

function RequireAuth({ children }: { children: JSX.Element }) {
  const { user, loading } = useAuth();
  const location = useLocation();
  if (loading) return <div className="auth-page"><span className="text-muted">Loading…</span></div>;
  if (!user) return <Navigate to="/login" replace state={{ from: location }} />;
  // Admin requires 2FA on this account and it isn't set up yet.
  if (user.totp_required && !user.totp_enabled) return <TwoFactorSetup />;
  return children;
}

/** Hide a page from users without the matching permission (the API enforces it too). */
function Gate({ allow, children }: { allow: boolean; children: JSX.Element }) {
  return allow ? children : <Navigate to="/" replace />;
}

/** Unknown address inside the app: say so (instead of silently showing Home) and offer a way on. */
function NotFound() {
  const loc = useLocation();
  return (
    <div className="panel" style={{ maxWidth: 560, margin: "48px auto" }}>
      <div className="empty-chart" style={{ minHeight: 180 }}>
        <b>Page not found</b>
        <span>There is no page at <code>{loc.pathname}</code>. It may have moved, or the link has a typo.</span>
        <div style={{ display: "flex", gap: 8, justifyContent: "center", marginTop: 14 }}>
          <Link to="/" className="btn btn-primary btn-sm">Go to Home</Link>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => window.history.back()}>Back</button>
        </div>
        <span className="text-muted" style={{ fontSize: 12, marginTop: 10 }}>Tip: press Ctrl K to search for any page.</span>
      </div>
    </div>
  );
}

export default function App() {
  const { user } = useAuth();
  const pending = allNavItems().filter((i) => i.milestone !== "live");
  const isAdmin = !!user?.is_admin;
  const can = (page: string) => !!user && hasPage(user, page);
  // Where to land when Home isn't one of this account's pages.
  const landing = user ? (allNavItems().find((i) => i.milestone === "live" && i.path !== "/" && (!i.page || can(i.page))
    && (!i.visible || i.visible(user)))?.path ?? "/profile") : "/login";
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route path="/privacy" element={<Suspense fallback={<div className="text-muted">Loading…</div>}><Privacy /></Suspense>} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route index element={can("home") ? <Suspense fallback={<div className="text-muted">Loading…</div>}><Overview /></Suspense> : <Navigate to={landing} replace />} />
        <Route path="/profile" element={<Profile />} />
        <Route path="/appearance" element={<Suspense fallback={<div className="text-muted">Loading…</div>}>
          <div className="page-header"><div><h1>Appearance</h1><p>Theme, colours, density, text size and navigation, for this browser</p></div></div>
          <AppearanceSettings /></Suspense>} />
        <Route path="/agents" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><Agents /></Suspense></Gate>} />
        <Route path="/servers" element={<Gate allow={can("servers")}><Servers /></Gate>} />
        <Route path="/servers/:table" element={<Gate allow={can("servers")}><Suspense fallback={<div className="text-muted">Loading…</div>}><ServerDetail /></Suspense></Gate>} />
        <Route path="/network/endpoints" element={<Gate allow={can("network")}><Suspense fallback={<div className="text-muted">Loading…</div>}><Endpoints /></Suspense></Gate>} />
        <Route path="/capacity" element={<Gate allow={can("capacity")}><Suspense fallback={<div className="text-muted">Loading…</div>}><Capacity /></Suspense></Gate>} />
        <Route path="/logs" element={<Gate allow={can("logs")}><Suspense fallback={<div className="text-muted">Loading…</div>}><Logs /></Suspense></Gate>} />
        {(["pm2", "docker", "systemd", "processes"] as const).map((k) => (
          <Route key={k} path={`/apps/${k}`} element={<Gate allow={can("apps")}><Suspense fallback={<div className="text-muted">Loading…</div>}><Apps kind={k} /></Suspense></Gate>} />))}
        {([["/inventory", <Inventory />, "inventory"], ["/vms", <Vms />, "inventory"], ["/security", <Security />, "security"],
           ["/backups", <Backups />, "backups"], ["/network/topology", <Topology />, "network"], ["/analytics", <Analytics />, "analytics"],
           ["/automation", <Automation />, "automation"], ["/network/devices", <Endpoints mode="device" />, "network"],
           ["/network/vpn", <Endpoints mode="vpn" />, "network"]] as [string, JSX.Element, string][]).map(([p, el, page]) => (
          <Route key={p} path={p} element={<Gate allow={can(page)}><Suspense fallback={<div className="text-muted">Loading…</div>}>{el}</Suspense></Gate>} />))}
        <Route path="/docs" element={<Suspense fallback={<div className="text-muted">Loading…</div>}><Docs /></Suspense>} />
        <Route path="/cloud" element={<Gate allow={can("cloud")}><Suspense fallback={<div className="text-muted">Loading…</div>}><Cloud /></Suspense></Gate>} />
        <Route path="/audit" element={<Gate allow={!!user?.can_audit}><Suspense fallback={<div className="text-muted">Loading…</div>}><Audit /></Suspense></Gate>} />
        <Route path="/terminal" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><Terminal /></Suspense></Gate>} />
        <Route path="/review" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><Review /></Suspense></Gate>} />
        <Route path="/databases" element={<Gate allow={can("dbmon")}><DbMonitor /></Gate>} />
        <Route path="/databases/health" element={<Gate allow={can("dbmon")}><Suspense fallback={<div className="text-muted">Loading…</div>}><DbHealth /></Suspense></Gate>} />
        <Route path="/dvr" element={<Gate allow={can("dvr")}><Dvr /></Gate>} />
        <Route path="/dvr/:hid" element={<Gate allow={can("dvr")}><DvrHospital /></Gate>} />
        <Route path="/reports" element={<Gate allow={can("reports")}><Suspense fallback={<div className="text-muted">Loading…</div>}><Reports /></Suspense></Gate>} />
        <Route path="/reports/scheduled" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><ScheduledReports /></Suspense></Gate>} />
        <Route path="/network/snmp" element={<Gate allow={can("network")}><Suspense fallback={<div className="text-muted">Loading…</div>}><NetworkTools /></Suspense></Gate>} />
        <Route path="/oncall" element={<Gate allow={can("incidents")}><Suspense fallback={<div className="text-muted">Loading…</div>}><OnCall /></Suspense></Gate>} />
        <Route path="/incidents" element={<Gate allow={can("incidents")}><Incidents /></Gate>} />
        <Route path="/incidents/:id" element={<IncidentDetail />} />
        <Route path="/alerts" element={<Gate allow={isAdmin}><Alerts /></Gate>} />
        <Route path="/alerts/:tab" element={<Gate allow={isAdmin}><Alerts /></Gate>} />
        <Route path="/users" element={<Gate allow={isAdmin}><Users /></Gate>} />
        <Route path="/settings" element={<Gate allow={isAdmin}><Settings /></Gate>} />
        {pending.map((item) => (
          <Route
            key={item.path}
            path={item.path}
            element={<Gate allow={!item.visible || (!!user && item.visible(user))}><Placeholder item={item} /></Gate>}
          />
        ))}
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
