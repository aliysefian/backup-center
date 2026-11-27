import * as React from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, request, setCsrfToken, setUnauthorizedHandler } from "@/api/client";
import type { Me, Role, User } from "@/api/types";

const RANK: Record<Role, number> = { viewer: 1, operator: 2, admin: 3 };
export const hasRole = (user: Pick<User, "role"> | null | undefined, min: Role) => !!user && RANK[user.role] >= RANK[min];

interface AuthCtx {
  user: User | null;
  loading: boolean;
  login: (username: string, password: string) => Promise<User>;
  logout: () => Promise<void>;
  refresh: () => Promise<void>;
  can: (min: Role) => boolean;
}
const Ctx = React.createContext<AuthCtx | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [user, setUser] = React.useState<User | null>(null);
  const [loading, setLoading] = React.useState(true);
  const qc = useQueryClient();

  const apply = React.useCallback((me: Me | null) => {
    setCsrfToken(me?.csrf_token ?? null);
    setUser(me?.user ?? null);
  }, []);

  const refresh = React.useCallback(async () => {
    try {
      apply(await api.get<Me>("/auth/me"));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) apply(null);
      else throw e;
    }
  }, [apply]);

  React.useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const me = await request<Me>("/auth/me", { skipAuthRedirect: true });
        if (alive) apply(me);
      } catch {
        if (alive) apply(null);
      } finally {
        if (alive) setLoading(false);
      }
    })();
    return () => {
      alive = false;
    };
  }, [apply]);

  React.useEffect(() => {
    setUnauthorizedHandler(() => {
      apply(null);
      qc.clear();
    });
    return () => setUnauthorizedHandler(null);
  }, [apply, qc]);

  const login = React.useCallback(
    async (username: string, password: string) => {
      const me = await request<Me>("/auth/login", { method: "POST", body: { username, password }, skipAuthRedirect: true });
      qc.clear();
      apply(me);
      return me.user;
    },
    [apply, qc],
  );

  const logout = React.useCallback(async () => {
    try {
      await api.post<void>("/auth/logout");
    } catch {
      /* session may already be gone */
    }
    apply(null);
    qc.clear();
  }, [apply, qc]);

  const value = React.useMemo<AuthCtx>(() => ({ user, loading, login, logout, refresh, can: (min) => hasRole(user, min) }), [user, loading, login, logout, refresh]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useAuth() {
  const c = React.useContext(Ctx);
  if (!c) throw new Error("useAuth outside AuthProvider");
  return c;
}
