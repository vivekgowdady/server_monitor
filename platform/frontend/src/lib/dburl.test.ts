import { describe, expect, it } from "vitest";
import { nameFromUrl, parseDbUrl } from "./dburl";

describe("parseDbUrl", () => {
  it("reads a PostgreSQL URL with sslmode", () => {
    const p = parseDbUrl("postgresql://app:s3cret@db.example.com:5433/orders?sslmode=require");
    expect(p).toMatchObject({ engine: "postgresql", host: "db.example.com", port: 5433, username: "app",
      password: "s3cret", dbname: "orders", ssl: "require" });
  });

  it("keeps @ and : inside the password", () => {
    const p = parseDbUrl("mysql://root:p@ss:word@10.0.0.4/shop");
    expect(p.password).toBe("p@ss:word");
    expect(p.host).toBe("10.0.0.4");
    expect(p.port).toBe(3306);
  });

  it("decodes percent-encoded credentials and strips jdbc:", () => {
    const p = parseDbUrl("jdbc:postgresql://u%40x:a%2Fb@h/db");
    expect(p.username).toBe("u@x");
    expect(p.password).toBe("a/b");
  });

  it("handles IPv6 hosts", () => {
    const p = parseDbUrl("postgres://[::1]:6000/x");
    expect(p.host).toBe("::1");
    expect(p.port).toBe(6000);
  });

  it("treats mongodb+srv as TLS and notes extra hosts", () => {
    const srv = parseDbUrl("mongodb+srv://u:p@cluster0.abc.mongodb.net/app");
    expect(srv).toMatchObject({ engine: "mongodb", srv: true, ssl: "verify-full", auth_source: "app" });
    const rs = parseDbUrl("mongodb://a:1,b:2,c:3/?authSource=admin");
    expect(rs.host).toBe("a");
    expect(rs.notes[0]).toMatch(/3 hosts/);
  });

  it("reads the Redis database number and rediss TLS", () => {
    expect(parseDbUrl("redis://cache:6380/4")).toMatchObject({ engine: "redis", port: 6380, redis_db: 4, ssl: "disable" });
    expect(parseDbUrl("rediss://cache").ssl).toBe("require");
    expect(() => parseDbUrl("redis://cache/abc")).toThrow(/database number/);
  });

  it("reads SQL Server URLs, including the JDBC form", () => {
    expect(parseDbUrl("mssql://monitor:p%40ss@sql1.example.com/erp")).toMatchObject({ engine: "mssql", host: "sql1.example.com", port: 1433,
      username: "monitor", password: "p@ss", dbname: "erp", ssl: "prefer" });
    expect(parseDbUrl("sqlserver://sql1:1444?encrypt=true&trustServerCertificate=true")).toMatchObject({ engine: "mssql", port: 1444, ssl: "require" });
    expect(parseDbUrl("mssql+pytds://u:p@sql1/db?encrypt=false").ssl).toBe("disable");
    const j = parseDbUrl("jdbc:sqlserver://sql1.corp:1433;databaseName=Sales;user=mon;password=s3cret;encrypt=true");
    expect(j).toMatchObject({ engine: "mssql", host: "sql1.corp", port: 1433, dbname: "Sales", username: "mon", password: "s3cret", ssl: "verify-full" });
    const inst = parseDbUrl("sqlserver://sql1\\REPORTS:50100");
    expect(inst.host).toBe("sql1");
    expect(inst.notes[0]).toMatch(/Named instance/);
  });

  it("reads Oracle URLs: the path is the service name", () => {
    expect(parseDbUrl("oracle://mon:pw@ora1.example.com:1521/ORCLPDB1")).toMatchObject({ engine: "oracle", host: "ora1.example.com", port: 1521,
      username: "mon", password: "pw", dbname: "ORCLPDB1", ssl: "disable" });
    expect(parseDbUrl("oracle://ora1/svc?protocol=tcps").ssl).toBe("require");
    expect(parseDbUrl("jdbc:oracle:thin:@//ora1:1522/sales.example.com")).toMatchObject({ engine: "oracle", host: "ora1", port: 1522, dbname: "sales.example.com" });
    expect(parseDbUrl("oracle+oracledb://u:p@ora1/svc").dbname).toBe("svc");
    expect(() => parseDbUrl("oracle://ora1:1521")).toThrow(/service name/);
    expect(() => parseDbUrl("jdbc:oracle:thin:@ora1:1521:ORCL")).toThrow(/service name/);
    expect(nameFromUrl(parseDbUrl("oracle://ora1.example.com/ORCLPDB1"))).toBe("ORCLPDB1@ora1");
  });

  it("explains what is wrong with a bad URL", () => {
    expect(() => parseDbUrl("localhost:5432")).toThrow(/Start with the type/);
    expect(() => parseDbUrl("db2://h/db")).toThrow(/isn't supported/);
    expect(() => parseDbUrl("postgres://h:70000/db")).toThrow(/port/);
    expect(() => parseDbUrl("postgres:///db")).toThrow(/no host/);
  });
});

describe("nameFromUrl", () => {
  it("uses db@short-host, or the IP as is", () => {
    expect(nameFromUrl(parseDbUrl("postgres://h.internal.example.com/orders"))).toBe("orders@h");
    expect(nameFromUrl(parseDbUrl("postgres://10.1.2.3/orders"))).toBe("orders@10.1.2.3");
    expect(nameFromUrl(parseDbUrl("mongodb://m1.example.com/app"))).toBe("m1");
  });
});
