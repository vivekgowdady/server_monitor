/** Settings → Appearance (also at /appearance for everyone): saved in this browser, applied at once. */
import { ACCENTS, DEFAULTS, resetAppearance, setAppearance, useAppearance, type Appearance } from "../lib/appearance";
import Icon from "./Icon";

function Seg<K extends keyof Appearance>({ k, options }: { k: K; options: [Appearance[K], string][] }) {
  const a = useAppearance();
  return (
    <div className="seg" role="radiogroup">
      {options.map(([v, l]) => (
        <button key={String(v)} type="button" role="radio" aria-checked={a[k] === v} className={a[k] === v ? "on" : ""}
                onClick={() => setAppearance({ [k]: v } as Partial<Appearance>)}>{l}</button>))}
    </div>
  );
}

function Row({ title, hint, children }: { title: string; hint: string; children: React.ReactNode }) {
  return <div className="ap-row"><div><b>{title}</b><small>{hint}</small></div>{children}</div>;
}

export default function AppearanceSettings() {
  const a = useAppearance();
  const changed = (Object.keys(DEFAULTS) as (keyof Appearance)[]).some((k) => a[k] !== DEFAULTS[k]);
  return (
    <div className="ap-grid">
      <div className="panel">
        <div className="panel-head">
          <div><div className="panel-title">Look</div><div className="panel-sub">Saved in this browser and applied straight away.</div></div>
          <button type="button" className="btn btn-ghost btn-sm" disabled={!changed} onClick={resetAppearance}>Reset to defaults</button>
        </div>
        <Row title="Theme" hint="System follows your computer's light / dark setting.">
          <Seg k="theme" options={[["light", "Light"], ["dark", "Dark"], ["system", "System"]]} /></Row>
        <Row title="Accent colour" hint="Links, active tabs, buttons and highlights.">
          <div className="swatches" role="radiogroup">
            {Object.entries(ACCENTS).map(([k, [label, dark]]) => (
              <button key={k} type="button" role="radio" aria-checked={a.accent === k} aria-label={label} title={label}
                      className={`swatch${a.accent === k ? " on" : ""}`} style={{ background: dark }} onClick={() => setAppearance({ accent: k })} />))}
          </div></Row>
        <Row title="Density" hint="How much fits on screen: cards, tables, buttons and spacing.">
          <Seg k="density" options={[["compact", "Compact"], ["comfortable", "Comfortable"], ["spacious", "Spacious"]]} /></Row>
        <Row title="Text size" hint="Body text, tables, labels and headings.">
          <Seg k="text" options={[["small", "Small"], ["medium", "Medium"], ["large", "Large"]]} /></Row>
        <Row title="Corners" hint="Rounded cards and pill buttons, or squarer edges.">
          <Seg k="corners" options={[["rounded", "Rounded"], ["square", "Square"]]} /></Row>
        <Row title="Page width" hint="Centred keeps lines readable on very wide screens.">
          <Seg k="width" options={[["full", "Full width"], ["centered", "Centred"]]} /></Row>
        <Row title="Animations" hint="Turn off hover lifts, transitions and pulsing dots.">
          <Seg k="motion" options={[["full", "On"], ["reduced", "Off"]]} /></Row>
      </div>

      <div style={{ display: "grid", gap: 14 }}>
        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Navigation</div><div className="panel-sub">Where the menu lives. On phones it's always behind the ☰ button.</div></div></div>
          <div className="ap-layout" role="radiogroup">
            <button type="button" role="radio" aria-checked={a.nav === "top"} className={a.nav === "top" ? "on" : ""} onClick={() => setAppearance({ nav: "top" })}>
              <div className="mini"><i style={{ left: 0, right: 0, top: 0, height: 10 }} /><i style={{ left: 6, top: 14, width: 30, height: 4, opacity: 0.6 }} /></div>Top tabs</button>
            <button type="button" role="radio" aria-checked={a.nav === "side"} className={a.nav === "side" ? "on" : ""} onClick={() => setAppearance({ nav: "side" })}>
              <div className="mini"><i style={{ left: 0, right: 0, top: 0, height: 8, opacity: 0.5 }} /><i style={{ left: 0, top: 8, bottom: 0, width: 18 }} /></div>Side bar</button>
          </div>
          {a.nav === "side" && <Row title="Side bar" hint="Icons only leaves more room for the page.">
            <Seg k="sideCollapsed" options={[[false, "Full"], [true, "Icons only"]]} /></Row>}
          <p className="field-hint" style={{ marginTop: 10, marginBottom: 0 }}>Press <b>Ctrl K</b> (or <b>/</b>) anywhere to search servers, incidents, devices and pages.</p>
        </div>

        <div className="panel">
          <div className="panel-head"><div><div className="panel-title">Preview</div><div className="panel-sub">How cards, buttons and tables look with these choices.</div></div></div>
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
            <div style={{ display: "flex", gap: 8, marginTop: 10, flexWrap: "wrap", alignItems: "center" }}>
              <button type="button" className="btn btn-primary btn-sm">Primary</button>
              <button type="button" className="btn btn-ghost btn-sm">Secondary</button>
              <span className="fchip active" style={{ display: "inline-flex", alignItems: "center" }}>Filter</span>
              <a href="#preview" onClick={(e) => e.preventDefault()}>A link</a>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
