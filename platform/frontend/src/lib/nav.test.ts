import { describe, expect, it } from "vitest";
import type { User } from "./auth";
import { DEFAULT_TABS, allNavItems, findNavItem, hasPage, moreFor, tabsFor } from "./nav";

const user = (over: Partial<User> = {}): User => ({
  id: 2, username: "v", email: "v@x", role: "viewer", is_admin: false, totp_enabled: false, totp_required: false,
  avatar_ver: 0, permissions: { servers: true, dvr: false, dbmon: false } as User["permissions"], ...over,
});

describe("navigation", () => {
  it("has unique paths", () => {
    const paths = allNavItems().map((i) => i.path);
    expect(new Set(paths).size).toBe(paths.length);
  });

  it("finds the item for nested paths", () => {
    expect(findNavItem("/servers/machine_x")?.label).toBe("Servers");
    expect(findNavItem("/network/endpoints")?.label).toBe("Endpoints");
    expect(findNavItem("/nope")).toBeUndefined();
  });

  it("falls back to the legacy flags when an account has no page list", () => {
    const u = user();
    expect(hasPage(u, "servers")).toBe(true);
    expect(hasPage(u, "dvr")).toBe(false);
    expect(hasPage(user({ pages: ["dvr"] }), "dvr")).toBe(true);
  });

  it("hides admin pages from non-admins", () => {
    const u = user({ pages: ["home", "servers", "incidents", "reports"] });
    const visible = [...tabsFor(u, "main"), ...tabsFor(u, "admin"), ...moreFor(u).flatMap((g) => g.items)].map((i) => i.path);
    expect(visible).toContain("/servers");
    expect(visible).not.toContain("/users");
    expect(visible).not.toContain("/settings");
    expect(visible).not.toContain("/terminal");
    expect(visible).not.toContain("/databases");
  });

  it("shows admins every tab, admin ones on their own side", () => {
    const a = user({ is_admin: true });
    expect(tabsFor(a, "admin").map((i) => i.path)).toEqual(["/users", "/settings"]);
    expect(tabsFor(a, "main").length + tabsFor(a, "admin").length).toBe(DEFAULT_TABS.length);
  });
});
