/**
 * Connection URL → Database health form fields, in the browser (the password goes into the form like a typed one,
 * and is saved encrypted the same way). Understands:
 *   postgres:// postgresql:// (also jdbc:postgresql://)   ?sslmode=disable|allow|prefer|require|verify-ca|verify-full
 *   mysql:// mariadb://                                    ?ssl-mode=DISABLED|PREFERRED|REQUIRED|VERIFY_CA|VERIFY_IDENTITY, ?ssl=true
 *   mongodb:// mongodb+srv://                              ?authSource= ?tls=true ?ssl=true
 *   redis:// rediss://                                     /<db number>
 *   mssql:// sqlserver:// (also jdbc:sqlserver://h:1433;databaseName=x;encrypt=true)   ?encrypt=true|false|strict ?trustServerCertificate=true
 *   oracle:// (also jdbc:oracle:thin:@//h:1521/svc)       /<service name>   ?ssl=true or ?protocol=tcps
 * SQLAlchemy-style schemes with a driver (postgresql+psycopg2://, mssql+pytds://, oracle+oracledb://) work too.
 */
export type DbEngine = "postgresql" | "mysql" | "mariadb" | "mongodb" | "redis" | "mssql" | "oracle";
export type ParsedUrl = {
  engine: DbEngine; host: string; port: number; username: string; password: string; dbname: string;
  ssl: "disable" | "prefer" | "require" | "verify-full"; srv: boolean; auth_source: string; redis_db: number;
  /** Things worth telling the user (several hosts, unknown options). */
  notes: string[];
};

const SCHEMES: Record<string, [DbEngine, number]> = {
  postgres: ["postgresql", 5432], postgresql: ["postgresql", 5432], mysql: ["mysql", 3306], mariadb: ["mariadb", 3306],
  mongodb: ["mongodb", 27017], "mongodb+srv": ["mongodb", 27017], redis: ["redis", 6379], rediss: ["redis", 6379],
  mssql: ["mssql", 1433], sqlserver: ["mssql", 1433], oracle: ["oracle", 1521],
};

const dec = (s: string) => { try { return decodeURIComponent(s); } catch { return s; } };

function sslFrom(engine: DbEngine, scheme: string, q: URLSearchParams): ParsedUrl["ssl"] {
  if (scheme === "rediss") return "require";
  if (engine === "mssql") {
    const enc = (q.get("encrypt") ?? "").toLowerCase();
    const trust = (q.get("trustServerCertificate") ?? q.get("TrustServerCertificate") ?? "").toLowerCase() === "true";
    if (enc === "false" || enc === "no") return "disable";
    if (enc === "optional") return "prefer";
    if (enc === "true" || enc === "yes" || enc === "mandatory" || enc === "strict") return trust ? "require" : "verify-full";
  }
  if (engine === "oracle" && (q.get("protocol") ?? "").toLowerCase() === "tcps") return "require";
  const mode = (q.get("sslmode") ?? q.get("ssl-mode") ?? q.get("ssl_mode") ?? "").toLowerCase().replace(/_/g, "-");
  if (mode) {
    if (mode === "disable" || mode === "disabled") return "disable";
    if (mode === "verify-full" || mode === "verify-identity" || mode === "verify-ca") return "verify-full";
    if (mode === "require" || mode === "required") return "require";
    return "prefer";                                              // allow / prefer / preferred
  }
  const flag = (q.get("tls") ?? q.get("ssl") ?? "").toLowerCase();
  if (flag === "true" || flag === "1") return (q.get("tlsAllowInvalidCertificates") ?? q.get("tlsInsecure")) === "true" ? "require" : "verify-full";
  if (flag === "false" || flag === "0") return "disable";
  if (scheme === "mongodb+srv") return "verify-full";              // Atlas: TLS is always on
  return engine === "redis" || engine === "oracle" ? "disable" : "prefer";   // Oracle TLS (TCPS) is a separate listener
}

/** Parse a connection URL; throws an Error with a readable message when it isn't one. */
export function parseDbUrl(input: string): ParsedUrl {
  let raw = input.trim().replace(/^jdbc:/i, "");
  // Oracle JDBC thin: oracle:thin:@//host:1521/service or oracle:thin:@host:1521/service (user/password@ also allowed)
  const thin = /^oracle:thin:(?:([^@]*)@)?(?:\/\/)?(.*)$/i.exec(raw);
  if (thin) {
    if (/^[^/?]*:\d+:[^/]+$/.test(thin[2])) throw new Error("For Oracle, use the service name form: host:1521/service (not host:port:SID).");
    raw = `oracle://${thin[1] ? thin[1].replace("/", ":") + "@" : ""}${thin[2]}`;
  }
  const m = /^([a-z][a-z0-9+.-]*):\/\/(.*)$/i.exec(raw);
  if (!m) throw new Error("Start with the type, e.g. postgresql://, mysql://, mongodb://, redis://, mssql:// or oracle://");
  let scheme = m[1].toLowerCase();
  if (!SCHEMES[scheme] && scheme.includes("+")) scheme = scheme.split("+")[0];   // SQLAlchemy driver suffix
  const known = SCHEMES[scheme];
  if (!known) throw new Error(`“${scheme}://” isn't supported. Use postgresql, mysql, mariadb, mongodb, mongodb+srv, redis, rediss, mssql or oracle.`);
  const [engine, defPort] = known;
  let rest = m[2];
  // SQL Server JDBC: sqlserver://host:1433;databaseName=x;user=u;password=p;encrypt=true
  const props = new URLSearchParams();
  if (engine === "mssql" && rest.includes(";")) {
    const [head, ...kv] = rest.split(";");
    rest = head;
    for (const p of kv) {
      const eq = p.indexOf("=");
      if (eq > 0) props.set(p.slice(0, eq).trim(), p.slice(eq + 1).trim());
    }
  }
  // user:password@ — the password may itself contain @ or :, so split on the last @ before the host
  const at = rest.lastIndexOf("@");
  let user = "", pass = "";
  if (at >= 0) {
    const cred = rest.slice(0, at);
    rest = rest.slice(at + 1);
    const colon = cred.indexOf(":");
    user = dec(colon >= 0 ? cred.slice(0, colon) : cred);
    pass = colon >= 0 ? dec(cred.slice(colon + 1)) : "";
  }
  const cut = rest.search(/[/?#]/);
  const hostPart = cut >= 0 ? rest.slice(0, cut) : rest;
  const tail = cut >= 0 ? rest.slice(cut) : "";
  const pathM = /^\/([^?#]*)/.exec(tail);
  const path = pathM ? dec(pathM[1]) : "";
  const qi = tail.indexOf("?");
  const q = new URLSearchParams(qi >= 0 ? tail.slice(qi + 1).split("#")[0] : "");
  // JDBC property names are case-insensitive; give them the spelling used below
  const PROP: Record<string, string> = { databasename: "database", database: "database", user: "user", username: "user", password: "password",
    encrypt: "encrypt", trustservercertificate: "trustServerCertificate" };
  props.forEach((v, k) => { const n = PROP[k.toLowerCase()]; if (n) q.set(n, v); });
  const notes: string[] = [];

  const hosts = hostPart.split(",").filter(Boolean);
  if (!hosts.length) throw new Error("The URL has no host.");
  if (hosts.length > 1) notes.push(`It lists ${hosts.length} hosts; InfraPulse monitors ${hosts[0]}. Add the other members the same way to watch each one.`);
  const first = hosts[0];
  let host = first, port = defPort;
  const v6 = /^\[([^\]]+)\](?::(\d+))?$/.exec(first);
  if (v6) { host = v6[1]; if (v6[2]) port = Number(v6[2]); }
  else {
    const hp = /^(.*?)(?::(\d+))?$/.exec(first)!;
    host = hp[1]; if (hp[2]) port = Number(hp[2]);
  }
  host = dec(host);
  if (engine === "mssql" && host.includes("\\")) {
    notes.push(`Named instance “${host.split("\\")[1]}”: InfraPulse connects by port, so give the instance's TCP port (SQL Server Configuration Manager shows it).`);
    host = host.split("\\")[0];
  }
  if (!host) throw new Error("The URL has no host.");
  if (port < 1 || port > 65535) throw new Error("The port must be between 1 and 65535.");

  const out: ParsedUrl = { engine, host, port, username: user, password: pass, dbname: "", ssl: sslFrom(engine, scheme, q), srv: scheme === "mongodb+srv",
    auth_source: "admin", redis_db: 0, notes };
  if (engine === "redis") {
    const n = path ? Number(path) : Number(q.get("db") ?? 0);
    if (!Number.isInteger(n) || n < 0 || n > 255) throw new Error("For Redis, the path is the database number, e.g. redis://host:6379/0");
    out.redis_db = n;
    if (user === "" && pass === "" && q.get("password")) out.password = q.get("password")!;
  } else if (engine === "mongodb") {
    out.dbname = path;
    out.auth_source = q.get("authSource") || path || "admin";
  } else if (engine === "oracle") {
    out.dbname = path || q.get("service_name") || "";
    if (!out.dbname) throw new Error("For Oracle, the path is the service name, e.g. oracle://host:1521/ORCLPDB1");
    out.username = user || q.get("user") || "";
    out.password = pass || q.get("password") || "";
  } else {
    out.dbname = path || (engine === "mssql" ? q.get("database") || "" : "");
    out.username = user || q.get("user") || "";
    out.password = pass || q.get("password") || "";
  }
  return out;
}

/** A sensible name for the new entry: database @ host (without the domain's long tail). */
export function nameFromUrl(p: ParsedUrl): string {
  const ip = /^\d+(\.\d+){3}$/.test(p.host) || p.host.includes(":");
  const short = ip ? p.host : p.host.split(".")[0] || p.host;
  return p.dbname && p.engine !== "mongodb" ? `${p.dbname}@${short}` : short;
}
