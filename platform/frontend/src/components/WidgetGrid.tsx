/**
 * A 12-column widget grid (8 / 6 / 2 columns on narrower screens). In edit mode widgets can be dragged onto each
 * other to reorder, resized from their corner (snapping to whole columns / rows, within the kind's limits), and
 * changed from their ⋯ menu: edit, duplicate, move, hide / show, export data, reset, delete.
 */
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { clean, columnsFor, duplicate, KINDS, move, resetWidget, type Widget } from "../lib/widgets";

export const ROW_PX = 56;
export const GAP_PX = 14;
/** Pixel height of a widget's body for `rows` grid rows (header and padding taken off). */
export const bodyHeight = (rows: number) => rows * ROW_PX + (rows - 1) * GAP_PX - 52;

type Props = {
  widgets: Widget[];
  editing: boolean;
  onChange: (list: Widget[]) => void;
  render: (w: Widget, cols: number) => ReactNode;
  onEdit: (id: string) => void;
  onExport: (w: Widget) => void;
};

export default function WidgetGrid({ widgets, editing, onChange, render, onEdit, onExport }: Props) {
  const grid = useRef<HTMLDivElement>(null);
  const [cols, setCols] = useState(12);
  const [menu, setMenu] = useState<string | null>(null);
  const [dragging, setDragging] = useState<string | null>(null);
  const [preview, setPreview] = useState<{ id: string; w: number; h: number } | null>(null);

  useLayoutEffect(() => {
    if (!grid.current) return;
    const el = grid.current;
    const ro = new ResizeObserver(() => setCols(columnsFor(el.clientWidth)));
    ro.observe(el);
    setCols(columnsFor(el.clientWidth));
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    if (!menu) return;
    const close = (e: Event) => { if (!(e.target as Element).closest?.(".wmenu, .wcard-menu-btn")) setMenu(null); };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") setMenu(null); };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [menu]);

  const update = (id: string, f: (w: Widget) => Widget) => onChange(widgets.map((w) => (w.id === id ? clean(f(w)) : w)));

  /** Corner drag: whole columns / rows from the pointer's travel, kept inside the kind's limits. */
  const startResize = (e: React.PointerEvent, w: Widget) => {
    e.preventDefault();
    e.stopPropagation();
    const el = grid.current;
    if (!el) return;
    const colPx = (el.clientWidth - GAP_PX * (cols - 1)) / cols;
    const k = KINDS[w.kind];
    const x0 = e.clientX, y0 = e.clientY, w0 = Math.min(w.w, cols), h0 = w.h;
    const handle = e.currentTarget as HTMLElement;
    handle.setPointerCapture(e.pointerId);
    let last = { id: w.id, w: w0, h: h0 };
    const onMove = (ev: PointerEvent) => {
      const nw = Math.min(k.max[0], cols, Math.max(k.min[0], w0 + Math.round((ev.clientX - x0) / (colPx + GAP_PX))));
      const nh = Math.min(k.max[1], Math.max(k.min[1], h0 + Math.round((ev.clientY - y0) / (ROW_PX + GAP_PX))));
      last = { id: w.id, w: nw, h: nh };
      setPreview(last);
    };
    const onUp = () => {
      handle.removeEventListener("pointermove", onMove);
      handle.removeEventListener("pointerup", onUp);
      handle.removeEventListener("pointercancel", onUp);
      setPreview(null);
      // On a narrow screen only the height changes: the saved width is for the full 12 columns.
      update(w.id, (x) => ({ ...x, w: cols === 12 ? last.w : x.w, h: last.h }));
    };
    handle.addEventListener("pointermove", onMove);
    handle.addEventListener("pointerup", onUp);
    handle.addEventListener("pointercancel", onUp);
  };

  const shown = editing ? widgets : widgets.filter((w) => !w.hidden);
  return (
    <div ref={grid} className="wgrid" style={{ gridTemplateColumns: `repeat(${cols}, minmax(0, 1fr))`, gridAutoRows: ROW_PX, gap: GAP_PX }}>
      {shown.map((w, i) => {
        const size = preview?.id === w.id ? preview : w;
        const span = cols <= 2 ? cols : Math.min(size.w, cols);
        return (
          <section key={w.id} className={`panel wcard${w.hidden ? " is-hidden" : ""}${dragging === w.id ? " is-dragging" : ""}${editing ? " is-editing" : ""}`}
                   style={{ gridColumn: `span ${span}`, gridRow: `span ${size.h}` }} aria-label={w.title}
                   draggable={editing}
                   onDragStart={(e) => { setDragging(w.id); e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", w.id); }}
                   onDragEnd={() => setDragging(null)}
                   onDragOver={(e) => { if (dragging && dragging !== w.id) e.preventDefault(); }}
                   onDrop={(e) => { e.preventDefault(); if (dragging) onChange(move(widgets, dragging, w.id)); setDragging(null); }}>
            <header className="wcard-head">
              <span className="wcard-title" title={w.title}>{w.title}</span>
              {w.hidden && <span className="badge badge-info">Hidden</span>}
              {editing && preview?.id === w.id && <span className="text-muted" style={{ fontSize: 11 }}>{size.w} × {size.h}</span>}
              <button type="button" className="icon-btn wcard-menu-btn" aria-label={`${w.title} options`} aria-haspopup="menu" aria-expanded={menu === w.id}
                      onClick={() => setMenu(menu === w.id ? null : w.id)}>⋯</button>
              {menu === w.id && (
                <div className="wmenu" role="menu" onClick={() => setMenu(null)}>
                  <button role="menuitem" type="button" onClick={() => onEdit(w.id)}>Edit widget…</button>
                  <button role="menuitem" type="button" onClick={() => onChange(duplicate(widgets, w.id))}>Duplicate</button>
                  <button role="menuitem" type="button" disabled={i === 0} onClick={() => onChange(move(widgets, w.id, -1))}>Move earlier</button>
                  <button role="menuitem" type="button" disabled={i === shown.length - 1} onClick={() => onChange(move(widgets, w.id, 1))}>Move later</button>
                  <button role="menuitem" type="button" onClick={() => update(w.id, (x) => ({ ...x, hidden: !x.hidden }))}>{w.hidden ? "Show" : "Hide"}</button>
                  <button role="menuitem" type="button" onClick={() => onExport(w)}>Export data (CSV)</button>
                  <button role="menuitem" type="button" onClick={() => onChange(widgets.map((x) => (x.id === w.id ? resetWidget(x) : x)))}>Reset to default</button>
                  <button role="menuitem" type="button" className="danger" onClick={() => onChange(widgets.filter((x) => x.id !== w.id))}>Delete</button>
                </div>)}
            </header>
            <div className="wcard-body">{render(size === w ? w : { ...w, ...size }, cols)}</div>
            {editing && <span className="wcard-resize" role="separator" aria-label={`Resize ${w.title}`} title="Drag to resize"
                              onPointerDown={(e) => startResize(e, w)} />}
          </section>
        );
      })}
    </div>
  );
}
