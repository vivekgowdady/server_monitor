import { useState } from "react";

export async function copyText(text: string) {
  try { await navigator.clipboard.writeText(text); }
  catch {
    const t = document.createElement("textarea"); t.value = text; document.body.appendChild(t);
    t.select(); document.execCommand("copy"); t.remove();
  }
}

function CopyButton({ text, className = "btn btn-ghost btn-sm" }: { text: string; className?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className={className} style={{ height: "auto" }}
            onClick={async () => { await copyText(text); setDone(true); setTimeout(() => setDone(false), 1500); }}>
      {done ? "Copied" : "Copy"}
    </button>
  );
}

/** A command or value in a box with a Copy button. */
export function CopyBox({ text, label }: { text: string; label?: string }) {
  return (
    <div style={{ marginBottom: 12 }}>
      {label && <label>{label}</label>}
      <div style={{ display: "flex", gap: 8, alignItems: "stretch" }}>
        <pre className="mono" style={{ flex: 1, margin: 0, padding: "10px 12px", background: "var(--bg3)", border: "1px solid var(--border)",
          borderRadius: 10, fontSize: 12, whiteSpace: "pre-wrap", wordBreak: "break-all" }}>{text}</pre>
        <CopyButton text={text} />
      </div>
    </div>
  );
}

/** A key with Copy, and Show/Hide when it is secret. */
export function KeyField({ id, label, value, secret = false, hint }: { id: string; label: string; value: string; secret?: boolean; hint?: React.ReactNode }) {
  const [show, setShow] = useState(!secret);
  return (
    <div className="form-group">
      <label htmlFor={id}>{label}</label>
      <div style={{ display: "flex", gap: 8 }}>
        <input id={id} type={show ? "text" : "password"} readOnly value={value} style={{ flex: 1, fontFamily: "var(--mono)" }}
               onFocus={(e) => e.currentTarget.select()} />
        {secret && <button type="button" className="btn btn-ghost" onClick={() => setShow(!show)}>{show ? "Hide" : "Show"}</button>}
        <CopyButton text={value} className="btn btn-primary" />
      </div>
      {hint && <div className="field-hint">{hint}</div>}
    </div>
  );
}

/** Minimal Markdown (headings, bullets, **bold**, `code`) for the privacy policy. */
export function MiniMarkdown({ text }: { text: string }) {
  const inline = (s: string) => s.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).map((part, i) =>
    part.startsWith("**") ? <b key={i}>{part.slice(2, -2)}</b> : part.startsWith("`") ? <code key={i}>{part.slice(1, -1)}</code> : part);
  const blocks: React.ReactNode[] = [];
  let list: string[] = [];
  let para: string[] = [];
  const flush = () => {
    if (para.length) { blocks.push(<p key={blocks.length}>{inline(para.join(" "))}</p>); para = []; }
    if (list.length) { blocks.push(<ul key={blocks.length}>{list.map((li, i) => <li key={i}>{inline(li)}</li>)}</ul>); list = []; }
  };
  for (const raw of text.split("\n")) {
    const line = raw.trimEnd();
    if (line.startsWith("# ")) { flush(); blocks.push(<h3 key={blocks.length}>{line.slice(2)}</h3>); }
    else if (line.startsWith("## ")) { flush(); blocks.push(<h4 key={blocks.length}>{line.slice(3)}</h4>); }
    else if (line.startsWith("- ")) { if (para.length) flush(); list.push(line.slice(2)); }
    else if (/^\s+\S/.test(line) && list.length) list[list.length - 1] += " " + line.trim();
    else if (!line.trim()) flush();
    else { if (list.length) flush(); para.push(line); }
  }
  flush();
  return <div className="md">{blocks}</div>;
}
