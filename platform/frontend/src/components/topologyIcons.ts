/**
 * Topology map node pictures: a tile in the node's colour with a white icon for its type (server, router,
 * switch, firewall …) and a ring in its status colour. Drawn as small SVG images (ECharts "image://"),
 * cached per look, so a map of thousands of nodes only builds a handful.
 */

/** 24×24 line icons (stroke only), one per node type. */
const GLYPH: Record<string, string> = {
  hub: '<polyline points="22 12 18 12 15 21 9 3 6 12 2 12"/>',
  site: '<path d="M3 21h18M5 21V5a2 2 0 012-2h10a2 2 0 012 2v16M9 7h2M13 7h2M9 11h2M13 11h2M10 21v-5h4v5"/>',
  cloud: '<path d="M18 10h-1.26A8 8 0 109 20h9a5 5 0 000-10z"/>',
  server: '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6.5h.01M7 17.5h.01M11 6.5h6M11 17.5h6"/>',
  subnet: '<rect x="9" y="2" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="16" y="16" width="6" height="6" rx="1"/><path d="M12 8v4M5 16v-4h14v4"/>',
  globe: '<circle cx="12" cy="12" r="10"/><path d="M2 12h20M12 2a15.3 15.3 0 014 10 15.3 15.3 0 01-4 10 15.3 15.3 0 01-4-10 15.3 15.3 0 014-10z"/>',
  database: '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M21 12c0 1.66-4 3-9 3s-9-1.34-9-3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/>',
  vm: '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 1v3M15 1v3M9 20v3M15 20v3M1 9h3M1 15h3M20 9h3M20 15h3"/>',
  bucket: '<path d="M4 6h16l-1.6 14a2 2 0 01-2 1.8H7.6a2 2 0 01-2-1.8z"/><ellipse cx="12" cy="6" rx="8" ry="2.5"/>',
  router: '<rect x="2" y="14" width="20" height="7" rx="2"/><path d="M6 17.5h.01M10 17.5h.01M15 14V9M11.5 6.5a5 5 0 017 0M9 4a8.5 8.5 0 0112 0"/>',
  switch: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10h.01M9.5 10h.01M13 10h.01M16.5 10h.01M6 14h12"/>',
  firewall: '<rect x="3" y="4" width="18" height="16" rx="1.5"/><path d="M3 9.3h18M3 14.7h18M9 4v5.3M15 9.3v5.4M9 14.7V20"/>',
  wifi: '<path d="M5 12.55a11 11 0 0114 0M8.5 16.1a6 6 0 017 0M2 8.82a15 15 0 0120 0M12 20h.01"/>',
  dvr: '<rect x="2" y="6" width="20" height="12" rx="2"/><circle cx="8" cy="12" r="2.5"/><path d="M14 10h4M14 14h4"/>',
  camera: '<polygon points="23 7 16 12 23 17 23 7"/><rect x="1" y="5" width="15" height="14" rx="2"/>',
  printer: '<path d="M6 9V2h12v7"/><rect x="2" y="9" width="20" height="9" rx="2"/><path d="M6 14h12v8H6z"/>',
  ups: '<rect x="2" y="7" width="18" height="10" rx="2"/><path d="M22 11v2M12 9l-2.5 3h4L11 15"/>',
  machine: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
};

/** Which icon each node type uses; anything unknown is a generic machine. */
const TYPE_GLYPH: Record<string, string> = {
  hub: "hub", site: "site", "cloud-region": "cloud", server: "server", subnet: "subnet", "public-ip": "globe",
  database: "database", rds: "database", azure_sql: "database", cloudsql: "database",
  ec2: "vm", azure_vm: "vm", gce: "vm", s3: "bucket", azure_storage: "bucket", gcs: "bucket",
  router: "router", switch: "switch", firewall: "firewall", access_point: "wifi", dvr: "dvr", nvr: "dvr",
  camera: "camera", printer: "printer", ups: "ups", device: "machine", other: "machine",
};

export const glyphOf = (type: string) => TYPE_GLYPH[type] ?? "machine";

/** Round tiles for the address-like nodes, rounded squares for everything else. */
const ROUND = new Set(["subnet", "globe"]);

const cache = new Map<string, string>();

/**
 * The ECharts symbol for a node: its type's icon on a `fill` tile with a `ring` (status) border.
 * `ringWidth` is in the tile's own 32-unit box, so it stays in proportion at every node size.
 */
export function nodeSymbol(type: string, fill: string, ring: string, ringWidth: number): string {
  const g = glyphOf(type);
  const key = `${g}|${fill}|${ring}|${ringWidth}`;
  let s = cache.get(key);
  if (!s) {
    const rw = Math.max(0, ringWidth);
    const inset = 1 + rw / 2, side = 32 - 2 * inset;
    const shape = ROUND.has(g)
      ? `<circle cx="16" cy="16" r="${side / 2}"`
      : `<rect x="${inset}" y="${inset}" width="${side}" height="${side}" rx="${g === "hub" || g === "site" || g === "cloud" ? 9 : 7}"`;
    const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">`
      + `${shape} fill="${fill}" stroke="${ring}" stroke-width="${rw}"/>`
      + `<g transform="translate(7 7) scale(0.75)" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">${GLYPH[g]}</g></svg>`;
    s = `image://data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
    if (cache.size > 500) cache.clear();   // colours change with the theme; don't grow forever
    cache.set(key, s);
  }
  return s;
}
