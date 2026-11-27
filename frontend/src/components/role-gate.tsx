import type { Role } from "@/api/types";
import { useAuth } from "@/lib/auth";

export function RoleGate({ min, children, fallback = null }: { min: Role; children: React.ReactNode; fallback?: React.ReactNode }) {
  const { can } = useAuth();
  return <>{can(min) ? children : fallback}</>;
}
