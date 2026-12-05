import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { api, ApiError } from "./api";

export type Permissions = { servers: boolean; alerts: boolean; dvr: boolean; dbmon: boolean };

export type User = {
  id: number;
  username: string;
  email: string;
  role: string;
  is_admin: boolean;
  totp_enabled: boolean;
  totp_required: boolean;
  avatar_ver: number;
  permissions: Permissions;
  role_label?: string;
  /** Pages this account may open (see backend app/core/access.py). */
  pages?: string[];
  /** False for read-only roles (Viewer, Auditor). */
  can_act?: boolean;
  /** Admins, Auditors and Security Analysts may read the audit log. */
  can_audit?: boolean;
  /** Unused 2FA recovery codes left. */
  recovery_codes_left?: number;
  phone?: string;
};

type LoginResult = { two_factor_required: boolean; user: User | null };

type AuthState = {
  user: User | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<LoginResult>;
  verifyTwoFactor: (code: string) => Promise<void>;
  logout: () => Promise<void>;
  setUser: (u: User) => void;
};

const AuthContext = createContext<AuthState | null>(null);

/** Profile photo URL (cache-busted by avatar_ver), or null for the initials avatar. */
export function avatarUrl(u: Pick<User, "id" | "avatar_ver">): string | null {
  return u.avatar_ver ? `/api/users/${u.id}/avatar?v=${u.avatar_ver}` : null;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    api<User>("/auth/me")
      .then(setUser)
      .catch((e) => {
        if (!(e instanceof ApiError && e.status === 401)) console.error(e);
        setUser(null);
      })
      .finally(() => setLoading(false));
  }, []);

  const login = useCallback(async (username: string, password: string) => {
    const r = await api<LoginResult>("/auth/login", { method: "POST", body: { username, password } });
    if (r.user) setUser(r.user);
    return r;
  }, []);

  const verifyTwoFactor = useCallback(async (code: string) => {
    const r = await api<LoginResult>("/auth/2fa", { method: "POST", body: { code } });
    setUser(r.user);
  }, []);

  const logout = useCallback(async () => {
    await api("/auth/logout", { method: "POST" }).catch(() => undefined);
    setUser(null);
  }, []);

  return (
    <AuthContext.Provider value={{ user, loading, login, verifyTwoFactor, logout, setUser }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside <AuthProvider>");
  return ctx;
}
