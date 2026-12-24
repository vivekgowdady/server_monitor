// The homelab-diagram editor that this server hosts at /diagram-editor/ (platform/frontend/get_diagram_editor.py puts it
// there). It keeps the open diagram in this browser's IndexedDB; these helpers read and write that same entry.
import { addNew, offered, type Diagram } from "./diagram";

export const EDITOR_URL = "/diagram-editor/";
const DB = "homelab-diagram", STORE = "kv", OPEN = "autosave", OWNER = "infrapulse-owner";
const kept = (user: number) => `infrapulse-autosave-${user}`;
const knownKey = (user: number) => `infrapulse-known-${user}`;

export type EditorInfo = { version: string };

/** The hosted editor's version, or null when it isn't installed (the web server then answers with the app's own page). */
export async function editorInfo(get: typeof fetch = fetch): Promise<EditorInfo | null> {
  try {
    const r = await get(`${EDITOR_URL}infrapulse.json`, { cache: "no-store" });
    const d = r.ok ? await r.json() : null;
    return typeof d?.version === "string" ? { version: d.version } : null;
  } catch {
    return null;
  }
}

/** The editor's own autosave record (its field names). */
export const autosaveRecord = (d: Diagram, fileName: string) => JSON.stringify({ Project: JSON.stringify(d), FileName: fileName, Dirty: true });

/** What to do with the open diagram when `user` arrives: each account of a shared browser gets its own back. */
export function switchOwner(owner: number | null, user: number, open: string | null, mine: string | null) {
  if (owner === user || owner === null) return { keep: null, open };
  return { keep: open === null ? null : { key: kept(owner), value: open }, open: mine };
}

function store(): Promise<IDBDatabase> {
  return new Promise((ok, fail) => {
    const r = indexedDB.open(DB, 1);
    r.onupgradeneeded = () => r.result.createObjectStore(STORE);
    r.onsuccess = () => ok(r.result);
    r.onerror = () => fail(r.error);
  });
}

async function withStore<T>(mode: IDBTransactionMode, run: (s: IDBObjectStore) => IDBRequest<T> | void): Promise<T | undefined> {
  const db = await store();
  try {
    return await new Promise((ok, fail) => {
      const tx = db.transaction(STORE, mode);
      const r = run(tx.objectStore(STORE));
      tx.oncomplete = () => ok(r ? r.result : undefined);
      tx.onerror = () => fail(tx.error);
      tx.onabort = () => fail(tx.error);
    });
  } finally {
    db.close();
  }
}
const read = async <T,>(key: string) => ((await withStore<T>("readonly", (s) => s.get(key))) ?? null) as T | null;

/** Before the editor opens: hand this account its own diagram. Returns whether it has one. */
export async function prepareEditor(user: number): Promise<boolean> {
  const [owner, open, mine] = [await read<number>(OWNER), await read<string>(OPEN), await read<string>(kept(user))];
  const next = switchOwner(owner, user, open, mine);
  await withStore("readwrite", (s) => {
    if (next.keep) s.put(next.keep.value, next.keep.key);
    if (next.open === null) s.delete(OPEN); else s.put(next.open, OPEN);
    s.put(user, OWNER);
  });
  return next.open !== null;
}

/** Replace the open diagram. The editor must not be running: it would save its own over this one. */
export async function writeDiagram(user: number, d: Diagram, fileName: string): Promise<void> {
  await withStore("readwrite", (s) => { s.put(autosaveRecord(d, fileName), OPEN); s.put(user, OWNER); s.put(offered(d), knownKey(user)); });
}

/** Add newly monitored devices to the saved diagram (the editor must not be running). Returns their names. */
export async function updateDiagram(user: number, now: Diagram): Promise<string[]> {
  const [raw, known] = [await read<string>(OPEN), await read<string[]>(knownKey(user))];
  if (!raw || !known) return [];
  const rec = JSON.parse(raw) as { Project: string; FileName: string | null; Dirty: boolean };
  const r = addNew(JSON.parse(rec.Project), now, known);
  if (!r.changed) return [];
  await withStore("readwrite", (s) => {
    s.put(JSON.stringify({ ...rec, Project: JSON.stringify(r.diagram), Dirty: true }), OPEN);
    s.put(r.known, knownKey(user));
  });
  return r.added;
}

/** InfraPulse's dark colours for the editor (it has no light theme), without its own name and logo:
 *  the page around it says what this is, and credits the project. */
const LOOK = `:root{--bg:#0a1020;--surface:#101a2e;--surface-2:#17233b;--surface-3:#1f2c45;--border:#34446a;--border-subtle:#1f2c45;
--text:#e7eef8;--text-muted:#93a4bf;--accent:#38b0f8;--accent-strong:#0a74c2;--accent-text:#7cc8fb;--ok:#34d399}
.toolbar .brand>svg,.toolbar .brand-name{display:none}`;

export function applyLook(frame: HTMLIFrameElement) {
  const doc = frame.contentDocument;
  if (!doc?.head || doc.getElementById("infrapulse-look")) return;
  const style = doc.createElement("style");
  style.id = "infrapulse-look";
  style.textContent = LOOK;
  doc.head.append(style);
}
