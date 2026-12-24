// The network as an editable diagram, in the homelab-diagram editor this server hosts (see lib/diagramEditor.ts).
// The Topology map shows what is happening now; this is for documenting how it is wired.
import { useCallback, useEffect, useState } from "react";
import { api } from "../lib/api";
import { useAuth } from "../lib/auth";
import { diagramFileName, downloadDiagram, toDiagram, type DiagramTopo } from "../lib/diagram";
import { applyLook, EDITOR_URL, editorInfo, prepareEditor, updateDiagram, writeDiagram, type EditorInfo } from "../lib/diagramEditor";

const message = (e: unknown) => (e instanceof Error && e.message) || "unknown error";

export default function NetworkDiagram() {
  const uid = useAuth().user?.id;
  const [editor, setEditor] = useState<EditorInfo | null | undefined>(undefined);   // undefined = still checking
  const [run, setRun] = useState(0);          // the editor is open while > 0; a new number starts it afresh
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [added, setAdded] = useState<string[]>([]);

  /** Put the current network into the editor, in place of what is open there. */
  const loadNetwork = useCallback(async () => {
    if (uid === undefined) return;
    setAsking(false); setBusy(true); setErr(""); setAdded([]);
    try {
      const d = toDiagram(await api<DiagramTopo>("/topology"));
      setRun(0);                                           // close the editor first: it would save its own over this
      await new Promise((r) => setTimeout(r, 100));
      await writeDiagram(uid, d, diagramFileName());
    } catch (e) {
      setErr(`Couldn't load your network into the editor: ${message(e)}`);
    } finally {
      setBusy(false);
      setRun(Date.now());
    }
  }, [uid]);

  useEffect(() => {
    if (uid === undefined) return;
    let on = true;
    (async () => {
      let info = await editorInfo();
      while (on && !info) {                 // InfraPulse installs it when it starts: open it as soon as it's there
        setEditor(null);
        await new Promise((r) => setTimeout(r, 5000));
        if (on) info = await editorInfo();
      }
      if (!on) return;
      setEditor(info);
      try {
        const has = await prepareEditor(uid);
        if (!on) return;
        if (!has) return void await loadNetwork();
        try {
          const names = await updateDiagram(uid, toDiagram(await api<DiagramTopo>("/topology")));
          if (on) setAdded(names);
        } catch { /* the saved diagram still opens; new devices are added next time */ }
        if (on) setRun(Date.now());
      } catch (e) {
        if (on) setErr(`This browser doesn't let the editor save diagrams: ${message(e)}`);
      }
    })();
    return () => { on = false; };
  }, [uid, loadNetwork]);

  const download = async () => {
    setErr("");
    try { downloadDiagram(await api<DiagramTopo>("/topology")); } catch (e) { setErr(`Couldn't make the file: ${message(e)}`); }
  };

  return (
    <>
      <div className="page-header" style={{ display: "flex", flexWrap: "wrap", gap: 10, alignItems: "flex-end", justifyContent: "space-between" }}>
        <div><h1>Network diagram</h1>
          <p>Document how your network is wired. New devices are added when you open this page; your own changes stay.</p></div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {editor && <button type="button" className="btn btn-primary btn-sm" disabled={busy || asking} onClick={() => setAsking(true)}>Start over</button>}
          <button type="button" className="btn btn-sm btn-ghost" title="A .homelab.json file with your servers' names and addresses: keep it private" onClick={download}>Download file</button>
        </div>
      </div>
      {err && <div className="panel" role="alert" style={{ marginBottom: 14, color: "var(--red)" }}>{err}</div>}
      {asking && (
        <div className="panel" role="alertdialog" aria-label="Draw the network again?" style={{ marginBottom: 14, display: "flex", flexWrap: "wrap", gap: 10, alignItems: "center" }}>
          <span style={{ flex: "1 1 320px" }}><b>Draw the network again from scratch?</b> Your edits will be lost. To keep a copy, choose Save file first.</span>
          <button type="button" className="btn btn-primary btn-sm" onClick={loadNetwork}>Start over</button>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAsking(false)}>Cancel</button>
        </div>)}
      {added.length > 0 && (
        <div className="panel" role="status" style={{ marginBottom: 14, display: "flex", gap: 10, alignItems: "center" }}>
          <span style={{ flex: 1 }}><b>Added {added.length} new {added.length === 1 ? "device" : "devices"}:</b> {added.slice(0, 8).join(", ")}{added.length > 8 ? ` and ${added.length - 8} more` : ""}</span>
          <button type="button" className="icon-btn" aria-label="Dismiss" onClick={() => setAdded([])}>✕</button>
        </div>)}
      {editor === null ? (
        <div className="panel"><div className="empty-chart" style={{ minHeight: 180 }}><b>Setting up the diagram editor…</b>
          <span>InfraPulse downloads it once, when it starts. This page opens by itself when it's ready.</span>
          <span>Still here after a few minutes? The server may have no internet access: its log says why.</span></div></div>
      ) : run > 0 ? (
        <iframe key={run} src={EDITOR_URL} onLoad={(e) => applyLook(e.currentTarget)} title="Network diagram editor" allow="clipboard-read; clipboard-write; fullscreen"
                style={{ display: "block", width: "100%", height: "max(560px, calc(100vh - 230px))", border: "1px solid var(--border)", borderRadius: 12 }} />
      ) : !err && <div className="panel"><div className="empty-chart" style={{ minHeight: 180 }} role="status"><b>Opening the editor…</b></div></div>}
      <p className="text-muted" style={{ fontSize: 12, marginTop: 8 }}>
        Diagrams are saved in this browser only; use Save file to back one up or share it. Cables are drawn only where LLDP reports them.
        Editor: <a href="https://github.com/Goblinmine/homelab-diagram" target="_blank" rel="noreferrer">homelab-diagram</a>{editor ? ` ${editor.version}` : ""} (MIT).</p>
    </>
  );
}
