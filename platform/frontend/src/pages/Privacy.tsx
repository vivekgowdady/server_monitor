/** Public privacy policy: the InfraPulse web platform, and the agent installed on monitored computers. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";
import { Markdown } from "./Review";
import "../styles/terminal.css";

export default function Privacy() {
  const [agent, setAgent] = useState("");
  const [app, setApp] = useState("InfraPulse");
  useEffect(() => {
    fetch("/api/agent/privacy").then((r) => (r.ok ? r.text() : "")).then(setAgent).catch(() => setAgent(""));
    api<{ app_name: string }>("/auth/options").then((o) => setApp(o.app_name)).catch(() => undefined);
  }, []);
  return (
    <div style={{ minHeight: "calc(100 * var(--vh))", background: "var(--bg)", padding: "32px 16px" }}>
      <div style={{ maxWidth: 860, margin: "0 auto" }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 18, gap: 12, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
            <img src="/logo.png" alt="" style={{ width: 34, height: 34 }} />
            <b style={{ fontFamily: "var(--font-head)", fontSize: 18 }}>{app}</b>
          </div>
          <Link to="/login" className="btn btn-ghost btn-sm">← Sign in</Link>
        </div>
        <div className="panel">
          <div className="md-output" style={{ borderTop: "none", paddingTop: 0 }}>
            <h1>Privacy policy</h1>
            <p>{app} monitors the health of your organisation's IT infrastructure. This page explains what the web platform
              stores and shares. The second part is the policy shown to whoever installs the monitoring agent on a computer.</p>

            <h2>1. The web platform</h2>
            <h3>What it stores</h3>
            <ul>
              <li><strong>Your account:</strong> username, email, role, which pages and servers you can open, a hashed password (never the
                password itself), your two-factor secret if you turned it on, your profile photo if you added one, your mobile number if you or an administrator added one (used only for on-call SMS / WhatsApp), and when you last signed in.</li>
              <li><strong>Monitoring data</strong> sent by the agents (see part 2), results of endpoint, ping and backup checks, cloud
                inventory read with the read-only keys an administrator entered, and incidents with their notes and history.</li>
              <li><strong>Audit trails:</strong> sign-ins (including failed attempts) with IP address and browser, changes made in the app,
                exports, who acknowledged, assigned or resolved incidents and who requested, approved or rejected recovery actions, with times.
                Kept at least 180 days.</li>
              <li><strong>Settings:</strong> secrets such as email passwords, cloud keys, Google sign-in secrets and notification tokens are
                stored encrypted and are never shown again in the browser.</li>
            </ul>
            <h3>Cookies</h3>
            <p>Only the cookies needed to keep you signed in (a session cookie, and short-lived ones during two-step verification and
              Google sign-in). No advertising or analytics cookies, no tracking.</p>
            <h3>Who can see the data</h3>
            <p>People your administrator has given an account, limited to the pages and servers assigned to them. Super Admins see everything.</p>
            <h3>When data leaves the platform</h3>
            <ul>
              <li><strong>Notifications</strong> go to the channels an administrator set up (email, Telegram, Slack, Microsoft Teams, webhooks, SMS and WhatsApp). SMS and WhatsApp go through the provider the administrator chose (Twilio, Meta or their own gateway), which receives the phone number and a short incident summary. Scheduled reports are emailed to the addresses an administrator lists.</li>
              <li><strong>Google sign-in</strong> (if turned on): Google tells the platform your email address when you choose to sign in with Google.</li>
              <li><strong>Password reset:</strong> a one-time code is emailed to your account address through the organisation's mail server.</li>
              <li><strong>AI review</strong> (only when an administrator runs it): server names, metrics and incident titles are sent to
                Google Gemini to write a summary. Log messages, passwords and settings are never sent.</li>
              <li><strong>Cloud monitoring:</strong> the platform calls the cloud provider's read-only APIs with the keys an administrator entered.</li>
              <li><strong>Vulnerability matching</strong> (only if an administrator turns it on): the names and versions of installed
                operating-system packages are sent to OSV.dev, Google's open vulnerability database. No host names, IPs or other data.
                For Windows servers the platform downloads Microsoft's public security update list; nothing is sent to Microsoft.</li>
            </ul>
            <p>Nothing is sold or shared with anyone else.</p>
            <h3>How long it is kept</h3>
            <p>Metrics, logs and check results are deleted automatically after the retention period set by your administrator
              (7 days by default; backup history at least 30 days). Accounts and incident history stay until an administrator deletes them.</p>
            <h3>Your choices</h3>
            <p>You can change your email, password, photo and two-factor sign-in on your profile page. For anything else, including
              deleting your account, contact your administrator.</p>

            <h2 id="agent">2. The monitoring agent</h2>
          </div>
          {agent ? <div className="md-output" style={{ borderTop: "none", paddingTop: 0 }}><Markdown text={agent.replace(/^#\s.*\n/, "")} /></div>
            : <p className="text-muted">The agent policy couldn't be loaded. It is also shown during installation.</p>}
        </div>
      </div>
    </div>
  );
}
