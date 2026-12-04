/** Settings → Appearance (also at /appearance for everyone): saved in this browser, applied at once. */
import type { ReactNode } from "react";
import { ACCENTS, DEFAULTS, resetAppearance, resolvedTheme, setAppearance, useAppearance, type Appearance } from "../lib/appearance";
import Icon from "./Icon";

const Check = () => (
  <svg className="ap-check" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
    <circle cx="8" cy="8" r="8" fill="currentColor" /><path d="M4.5 8.2l2.2 2.2 4.8-4.8" fill="none" stroke="var(--bg2)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

/** A row of equal option buttons; the chosen one is outlined and filled with the accent colour. */
function Options<K extends keyof Appearance>({ k, options, label }: { k: K; label: string; options: [Appearance[K], string][] }) {
  const a = useAppearance();
  return (
    <div className="ap-opts" role="radiogroup" aria-label={label}>
      {options.map(([v, l]) => (
        <button key={String(v)} type="button" role="radio" aria-checked={a[k] === v} className={`ap-opt${a[k] === v ? " on" : ""}`}
                onClick={() => setAppearance({ [k]: v } as Partial<Appearance>)}>{l}</button>))}
    </div>
  );
}

function Row({ title, hint, children }: { title: string; hint: string; children: ReactNode }) {
  return <div className="ap-row"><div className="ap-row-text"><b>{title}</b><small>{hint}</small></div><div className="ap-row-ctl">{children}</div></div>;
}

function Section({ icon, title, sub, children, action }: { icon: string; title: string; sub: string; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="panel ap-section">
      <div className="ap-section-head">
        <span className="ap-section-ico"><Icon name={icon} /></span>
        <div style={{ flex: 1, minWidth: 0 }}><div className="panel-title">{title}</div><div className="panel-sub">{sub}</div></div>
        {action}
      </div>
      {children}
    </section>
  );
}

const THEMES: [Appearance["theme"], string, string][] = [["light", "Light", "ap-mock-light"], ["dark", "Dark", "ap-mock-dark"], ["system", "System", "ap-mock-system"]];

export default function AppearanceSettings() {
  const a = useAppearance();
  const changed = (Object.keys(DEFAULTS) as (keyof Appearance)[]).some((k) => a[k] !== DEFAULTS[k]);
  const accent = ACCENTS[a.accent] ?? ACCENTS.sky;
  return (
    <div className="ap-grid">
      <div className="ap-col">
        <Section icon="sun" title="Theme and colour" sub="Saved in this browser and applied straight away."
                 action={<button type="button" className="btn btn-ghost btn-sm" disabled={!changed} onClick={resetAppearance}
                                 title={changed ? "Back to the default look" : "You're using the defaults"}>{changed ? "Reset to defaults" : "Defaults in use"}</button>}>
          <div className="ap-themes" role="radiogroup" aria-label="Theme">
            {THEMES.map(([v, l, mock]) => (
              <button key={v} type="button" role="radio" aria-checked={a.theme === v} className={`ap-card${a.theme === v ? " on" : ""}`} onClick={() => setAppearance({ theme: v })}>
                <span className={`ap-mock ${mock}`}><i /><i /><i /></span>
                <span className="ap-card-label">{l}{a.theme === v && <Check />}</span>
                {v === "system" && <small>Follows your computer (now {resolvedTheme({ ...a, theme: "system" })})</small>}
              </button>))}
          </div>
          <Row title="Accent colour" hint={`${accent[0].replace(" (default)", "")}: links, active tabs, buttons and highlights.`}>
            <div className="swatches" role="radiogroup" aria-label="Accent colour">
              {Object.entries(ACCENTS).map(([k, [label, dark, light]]) => (
                <button key={k} type="button" role="radio" aria-checked={a.accent === k} aria-label={label} title={label}
                        className={`swatch${a.accent === k ? " on" : ""}`} style={{ background: resolvedTheme(a) === "dark" ? dark : light }}
                        onClick={() => setAppearance({ accent: k })}>
                  {a.accent === k && <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true"><path d="M3.5 8.4l2.9 2.9 6.1-6.1" fill="none" stroke="#fff" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" /></svg>}
                </button>))}
            </div>
          </Row>
        </Section>

        <Section icon="zoom" title="Size" sub="How big things are and how much fits on the screen.">
          <Row title="Zoom" hint="Every page after sign-in, like the browser's zoom (wide screens; phones stay at 100%). 80% fits more.">
            <Options k="scale" label="Zoom" options={[["70", "70%"], ["80", "80%"], ["90", "90%"], ["100", "100%"], ["110", "110%"]]} /></Row>
          <Row title="Density" hint="Spacing inside cards, tables and buttons.">
            <Options k="density" label="Density" options={[["compact", "Compact"], ["comfortable", "Comfortable"], ["spacious", "Spacious"]]} /></Row>
          <Row title="Text size" hint="Body text, tables, labels and headings.">
            <Options k="text" label="Text size" options={[["small", "Small"], ["medium", "Medium"], ["large", "Large"]]} /></Row>
        </Section>

        <Section icon="settings" title="Details" sub="Finishing touches.">
          <Row title="Corners" hint="Rounded cards and pill buttons, or squarer edges.">
            <Options k="corners" label="Corners" options={[["rounded", "Rounded"], ["square", "Square"]]} /></Row>
          <Row title="Page width" hint="Centred keeps lines readable on very wide screens.">
            <Options k="width" label="Page width" options={[["full", "Full width"], ["centered", "Centred"]]} /></Row>
          <Row title="Animations" hint="Hover lifts, transitions and pulsing dots.">
            <Options k="motion" label="Animations" options={[["full", "On"], ["reduced", "Off"]]} /></Row>
        </Section>
      </div>

      <div className="ap-col">
        <Section icon="menu" title="Navigation" sub="Where the menu lives. On phones it's always behind the ☰ button.">
          <div className="ap-themes ap-two" role="radiogroup" aria-label="Navigation">
            <button type="button" role="radio" aria-checked={a.nav === "top"} className={`ap-card${a.nav === "top" ? " on" : ""}`} onClick={() => setAppearance({ nav: "top" })}>
              <span className="ap-mock ap-mock-top"><i /><i /><i /><i /></span>
              <span className="ap-card-label">Top tabs{a.nav === "top" && <Check />}</span><small>Tabs under the header bar</small></button>
            <button type="button" role="radio" aria-checked={a.nav === "side"} className={`ap-card${a.nav === "side" ? " on" : ""}`} onClick={() => setAppearance({ nav: "side" })}>
              <span className="ap-mock ap-mock-side"><i /><i /><i /><i /></span>
              <span className="ap-card-label">Side bar{a.nav === "side" && <Check />}</span><small>Every page listed on the left</small></button>
          </div>
          {a.nav === "side" && <Row title="Side bar" hint="Icons only leaves more room for the page.">
            <Options k="sideCollapsed" label="Side bar" options={[[false, "Full"], [true, "Icons only"]]} /></Row>}
          <p className="ap-tip"><kbd>Ctrl</kbd> <kbd>K</kbd> or <kbd>/</kbd> searches servers, incidents, devices and pages from anywhere.</p>
        </Section>

        <Section icon="eye" title="Preview" sub="Cards, buttons and tables with these choices.">
          <div className="ap-preview">
            <div className="kpi-grid" style={{ gridTemplateColumns: "repeat(2,minmax(0,1fr))" }}>
              <div className="kpi k-ocean"><div className="kpi-top"><span className="kpi-label">Servers online</span><span className="kpi-icon"><Icon name="servers" /></span></div>
                <div className="kpi-value">42<small>/ 44</small></div><div className="kpi-bar"><i style={{ width: "95%" }} /></div></div>
              <div className="kpi k-red"><div className="kpi-top"><span className="kpi-label">Active incidents</span><span className="kpi-icon"><Icon name="incident" /></span></div>
                <div className="kpi-value">3</div><div className="kpi-sub">1 critical</div></div>
            </div>
            <div className="table-wrap"><table>
              <thead><tr><th>Server</th><th>Status</th><th>CPU</th></tr></thead>
              <tbody><tr><td><b>db-primary</b></td><td><span className="badge badge-online">online</span></td><td>34%</td></tr>
                <tr><td><b>web-02</b></td><td><span className="badge badge-offline">offline</span></td><td>—</td></tr></tbody>
            </table></div>
            <div style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap", alignItems: "center" }}>
              <button type="button" className="btn btn-primary btn-sm">Primary</button>
              <button type="button" className="btn btn-ghost btn-sm">Secondary</button>
              <span className="fchip active" style={{ display: "inline-flex", alignItems: "center" }}>Filter</span>
              <a href="#preview" onClick={(e) => e.preventDefault()}>A link</a>
            </div>
          </div>
        </Section>
      </div>
    </div>
  );
}
