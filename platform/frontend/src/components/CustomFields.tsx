/** Inputs for a ticket's custom fields (Settings → Custom fields), and a recipient picker for notification rules. */
import { useState } from "react";
import { recipientLabel, type FieldDef, type TicketMeta } from "../lib/incidents";

export type CustomValues = Record<string, string | number | boolean>;

export function CustomFieldInputs({ fields, values, onChange, idPrefix = "cf" }: {
  fields: FieldDef[]; values: CustomValues; onChange: (v: CustomValues) => void; idPrefix?: string;
}) {
  if (!fields.length) return null;
  const set = (k: string, v: string | number | boolean) => onChange({ ...values, [k]: v });
  return (
    <div className="form-row" style={{ flexWrap: "wrap" }}>
      {fields.map((f) => {
        const id = `${idPrefix}-${f.key}`;
        const v = values[f.key];
        const label = <label htmlFor={id}>{f.label}{f.required ? " *" : ""}</label>;
        if (f.kind === "checkbox") return (
          <div key={f.key} className="form-group" style={{ flex: "1 1 200px" }}>
            <label htmlFor={id} style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input id={id} type="checkbox" checked={!!v} onChange={(e) => set(f.key, e.target.checked)} />{f.label}</label></div>);
        return (
          <div key={f.key} className="form-group" style={{ flex: "1 1 200px" }}>{label}
            {f.kind === "select" ? (
              <select id={id} required={f.required} value={String(v ?? "")} onChange={(e) => set(f.key, e.target.value)}>
                <option value="">—</option>{f.options.map((o) => <option key={o} value={o}>{o}</option>)}</select>
            ) : (
              <input id={id} required={f.required} type={f.kind === "number" ? "number" : f.kind === "date" ? "date" : "text"}
                     step={f.kind === "number" ? "any" : undefined} maxLength={2000} value={String(v ?? "")}
                     onChange={(e) => set(f.key, e.target.value)} />
            )}
          </div>);
      })}
    </div>
  );
}

export function customText(f: FieldDef, v: string | number | boolean | undefined): string {
  if (v === undefined || v === "") return "—";
  if (f.kind === "checkbox") return v ? "Yes" : "No";
  return String(v);
}

/** Chips for the chosen recipients + adders for fixed roles, user roles, teams, people and email addresses. */
export function RecipientPicker({ meta, value, onChange, allowRequester = true }: {
  meta: TicketMeta; value: string[]; onChange: (v: string[]) => void; allowRequester?: boolean;
}) {
  const [email, setEmail] = useState("");
  const add = (t: string) => { if (t && !value.includes(t)) onChange([...value, t]); };
  const fixed = (meta.recipient_tokens ?? []).filter((t) => allowRequester || t.token !== "requester");
  return (
    <div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
        {fixed.map((t) => (
          <button key={t.token} type="button" className={`fchip${value.includes(t.token) ? " active" : ""}`}
                  onClick={() => onChange(value.includes(t.token) ? value.filter((x) => x !== t.token) : [...value, t.token])}>{t.label}</button>))}
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 6 }}>
        {value.filter((t) => t.includes(":")).map((t) => (
          <span key={t} className="tag-chip" style={{ height: 26, fontSize: 12 }}>{recipientLabel(t, meta)}
            <button type="button" aria-label={`Remove ${t}`} style={{ border: 0, background: "none", cursor: "pointer", color: "inherit", padding: "0 0 0 6px" }}
                    onClick={() => onChange(value.filter((x) => x !== t))}>✕</button></span>))}
      </div>
      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
        <select value="" aria-label="Add a role" style={{ width: "auto" }} onChange={(e) => add(e.target.value)}>
          <option value="">+ Everyone with role…</option>{meta.roles?.map((r) => <option key={r.key} value={`role:${r.key}`}>{r.label}</option>)}</select>
        {!!meta.teams?.length && <select value="" aria-label="Add a team" style={{ width: "auto" }} onChange={(e) => add(e.target.value)}>
          <option value="">+ Team…</option>{meta.teams.map((t) => <option key={t.id} value={`team:${t.id}`}>{t.name}</option>)}</select>}
        <select value="" aria-label="Add a person" style={{ width: "auto" }} onChange={(e) => add(e.target.value)}>
          <option value="">+ Person…</option>{meta.users?.map((u) => <option key={u.id} value={`user:${u.id}`}>{u.username}</option>)}</select>
        <input type="email" value={email} placeholder="+ email address" aria-label="Add an email address" style={{ width: 180 }}
               onChange={(e) => setEmail(e.target.value)}
               onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); if (/^\S+@\S+\.\S+$/.test(email)) { add(`email:${email.toLowerCase()}`); setEmail(""); } } }} />
      </div>
    </div>
  );
}
