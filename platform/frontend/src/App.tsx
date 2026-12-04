import { lazy, Suspense } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import Layout from "./components/Layout";
import { useAuth } from "./lib/auth";
import { allNavItems } from "./lib/nav";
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

export default function App() {
  const { user } = useAuth();
  const pending = allNavItems().filter((i) => i.milestone !== "live");
  const canServers = !!user?.permissions.servers;
  const isAdmin = !!user?.is_admin;
  return (
    <Routes>
      <Route path="/login" element={<Login />} />
      <Route element={<RequireAuth><Layout /></RequireAuth>}>
        <Route index element={<Suspense fallback={<div className="text-muted">Loading…</div>}><Overview /></Suspense>} />
        <Route path="/profile" element={<Profile />} />
        <Route path="/agents" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><Agents /></Suspense></Gate>} />
        <Route path="/servers" element={<Gate allow={canServers}><Servers /></Gate>} />
        <Route path="/servers/:table" element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><ServerDetail /></Suspense></Gate>} />
        <Route path="/network/endpoints" element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><Endpoints /></Suspense></Gate>} />
        <Route path="/capacity" element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><Capacity /></Suspense></Gate>} />
        <Route path="/logs" element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><Logs /></Suspense></Gate>} />
        {(["pm2", "docker", "systemd", "processes"] as const).map((k) => (
          <Route key={k} path={`/apps/${k}`} element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><Apps kind={k} /></Suspense></Gate>} />))}
        {([["/inventory", <Inventory />], ["/vms", <Vms />], ["/security", <Security />], ["/backups", <Backups />],
           ["/network/topology", <Topology />], ["/analytics", <Analytics />], ["/automation", <Automation />],
           ["/network/devices", <Endpoints mode="device" />], ["/network/vpn", <Endpoints mode="vpn" />]] as [string, JSX.Element][]).map(([p, el]) => (
          <Route key={p} path={p} element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}>{el}</Suspense></Gate>} />))}
        <Route path="/cloud" element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><Cloud /></Suspense></Gate>} />
        <Route path="/terminal" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><Terminal /></Suspense></Gate>} />
        <Route path="/review" element={<Gate allow={isAdmin}><Suspense fallback={<div className="text-muted">Loading…</div>}><Review /></Suspense></Gate>} />
        <Route path="/databases" element={<Gate allow={!!user?.permissions.dbmon}><DbMonitor /></Gate>} />
        <Route path="/dvr" element={<Gate allow={!!user?.permissions.dvr}><Dvr /></Gate>} />
        <Route path="/dvr/:hid" element={<Gate allow={!!user?.permissions.dvr}><DvrHospital /></Gate>} />
        <Route path="/reports" element={<Gate allow={canServers}><Suspense fallback={<div className="text-muted">Loading…</div>}><Reports /></Suspense></Gate>} />
        <Route path="/incidents" element={<Incidents />} />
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
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
