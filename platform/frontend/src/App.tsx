import { lazy, Suspense } from "react";
import { Link, Navigate, Route, Routes, useLocation } from "react-router-dom";
import Layout from "./components/Layout";
import { useAuth } from "./lib/auth";
import { allNavItems, hasPage } from "./lib/nav";
import Login from "./pages/Login";
import Placeholder from "./pages/Placeholder";
import TwoFactorSetup from "./pages/TwoFactorSetup";

// Charts (ECharts) load only when a server is opened.
const Alerts = lazy(() => import("./pages/Alerts"));
const DbMonitor = lazy(() => import("./pages/DbMonitor"));
const Dvr = lazy(() => import("./pages/Dvr"));
const DvrHospital = lazy(() => import("./pages/DvrHospital"));
const IncidentDetail = lazy(() => import("./pages/IncidentDetail"));
const Incidents = lazy(() => import("./pages/Incidents"));
const Profile = lazy(() => import("./pages/Profile"));
const Servers = lazy(() => import("./pages/Servers"));
const Settings = lazy(() => import("./pages/Settings"));
const Users = lazy(() => import("./pages/Users"));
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
const Slo = lazy(() => import("./pages/Slo"));
const Traces = lazy(() => import("./pages/Traces"));
const Topology = lazy(() => import("./pages/Topology"));
const NetworkDiagram = lazy(() => import("./pages/NetworkDiagram"));
const Analytics = lazy(() => import("./pages/Analytics"));
const Automation = lazy(() => import("./pages/Automation"));
const Docs = lazy(() => import("./pages/Docs"));
const Privacy = lazy(() => import("./pages/Privacy"));
const Csat = lazy(() => import("./pages/Csat"));
const TicketReports = lazy(() => import("./pages/TicketReports"));
const TicketSettings = lazy(() => import("./pages/TicketSettings"));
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
  return allow ? children : <NoAccess />;
}

/** Signed in but this page needs a permission the account lacks: say so (instead of silently showing Home). */
function NoAccess() {
  const loc = useLocation();
  const { user } = useAuth();
  return (
    <div className="panel" style={{ maxWidth: 560, margin: "48px auto" }}>
      <div className="empty-chart" style={{ minHeight: 180 }}>
        <b>You don't have access to this page</b>
        <span><code>{loc.pathname}</code> needs a permission your account ({user?.username}, role {user?.role}) doesn't have. Ask an administrator.</span>
        <div style={{ display: "flex", gap: 8, justifyContent: "center", marginTop: 14 }}>
          <Link to="/" className="btn btn-primary btn-sm">Go to Home</Link>
          <button type="button" className="btn btn-ghost btn-sm" onClick={() => window.history.back()}>Back</button>
        </div>
      </div>
    </div>
  );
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
      <Route path="/csat/:token" element={<Suspense fallback={<div className="text-muted">Loading…</div>}><Csat /></Suspense>} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route index element={can("home") ? <Overview /> : <Navigate to={landing} replace />} />
        <Route path="/profile" element={<Profile />} />
        <Route path="/appearance" element={<>
          <div className="page-header"><div><h1>Appearance</h1><p>Theme, colours, density, text size and navigation, for this browser</p></div></div>
          <AppearanceSettings /></>} />
        <Route path="/agents" element={<Gate allow={isAdmin}><Agents /></Gate>} />
        <Route path="/servers" element={<Gate allow={can("servers")}><Servers /></Gate>} />
        <Route path="/servers/:table" element={<Gate allow={can("servers")}><ServerDetail /></Gate>} />
        <Route path="/network/endpoints" element={<Gate allow={can("network")}><Endpoints /></Gate>} />
        <Route path="/capacity" element={<Gate allow={can("capacity")}><Capacity /></Gate>} />
        <Route path="/logs" element={<Gate allow={can("logs")}><Logs /></Gate>} />
        {(["pm2", "docker", "systemd", "processes"] as const).map((k) => (
          <Route key={k} path={`/apps/${k}`} element={<Gate allow={can("apps")}><Apps kind={k} /></Gate>} />))}
        {([["/inventory", <Inventory />, "inventory"], ["/vms", <Vms />, "inventory"], ["/security", <Security />, "security"],
           ["/backups", <Backups />, "backups"], ["/network/topology", <Topology />, "network"], ["/network/diagram", <NetworkDiagram />, "network"], ["/analytics", <Analytics />, "analytics"], ["/slo", <Slo />, "analytics"], ["/apps/traces", <Traces />, "apps"],
           ["/automation", <Automation />, "automation"], ["/network/devices", <Endpoints mode="device" />, "network"],
           ["/network/vpn", <Endpoints mode="vpn" />, "network"]] as [string, JSX.Element, string][]).map(([p, el, page]) => (
          <Route key={p} path={p} element={<Gate allow={can(page)}>{el}</Gate>} />))}
        <Route path="/docs" element={<Docs />} />
        <Route path="/cloud" element={<Gate allow={can("cloud")}><Cloud /></Gate>} />
        <Route path="/audit" element={<Gate allow={!!user?.can_audit}><Audit /></Gate>} />
        <Route path="/terminal" element={<Gate allow={isAdmin}><Terminal /></Gate>} />
        <Route path="/review" element={<Gate allow={isAdmin}><Review /></Gate>} />
        <Route path="/databases" element={<Gate allow={can("dbmon")}><DbMonitor /></Gate>} />
        <Route path="/databases/health" element={<Gate allow={can("dbmon")}><DbHealth /></Gate>} />
        <Route path="/dvr" element={<Gate allow={can("dvr")}><Dvr /></Gate>} />
        <Route path="/dvr/:hid" element={<Gate allow={can("dvr")}><DvrHospital /></Gate>} />
        <Route path="/reports" element={<Gate allow={can("reports")}><Reports /></Gate>} />
        <Route path="/reports/scheduled" element={<Gate allow={isAdmin}><ScheduledReports /></Gate>} />
        <Route path="/network/snmp" element={<Gate allow={can("network")}><NetworkTools /></Gate>} />
        <Route path="/oncall" element={<Gate allow={can("incidents")}><OnCall /></Gate>} />
        <Route path="/incidents" element={<Gate allow={can("incidents")}><Incidents /></Gate>} />
        <Route path="/incidents/reports" element={<Gate allow={can("incidents")}><TicketReports /></Gate>} />
        <Route path="/incidents/settings" element={<Gate allow={isAdmin}><TicketSettings /></Gate>} />
        <Route path="/incidents/:id" element={<Gate allow={can("incidents")}><IncidentDetail /></Gate>} />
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
