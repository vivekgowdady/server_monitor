import type { NavItem } from "../lib/nav";

export default function Placeholder({ item }: { item: NavItem }) {
  return (
    <>
      <div className="page-header">
        <div>
          <h1>{item.label}</h1>
          {item.hint && <p>{item.hint}</p>}
        </div>
        <span className="badge badge-info">{item.milestone === "Later" ? "Planned" : `Milestone ${item.milestone}`}</span>
      </div>
      <div className="panel">
        <div className="empty-chart">
          <b>Not built yet</b>
          {item.milestone === "Later"
            ? "Planned for a later phase of the platform."
            : `Coming in milestone ${item.milestone}. Until then, use the current app for this.`}
        </div>
      </div>
    </>
  );
}
