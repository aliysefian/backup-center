import type { UseQueryResult } from "@tanstack/react-query";
import { Skeleton } from "./ui/skeleton";
import { ErrorPanel } from "./error-panel";

/** Renders skeleton / error / content for a query. */
export function QueryState<T>({ q, children, skeleton }: { q: UseQueryResult<T>; children: (data: T) => React.ReactNode; skeleton?: React.ReactNode }) {
  if (q.isPending) return <>{skeleton ?? <DefaultSkeleton />}</>;
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />;
  return <>{children(q.data)}</>;
}

export function DefaultSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <div className="space-y-2" aria-busy="true" aria-label="Loading">
      {Array.from({ length: rows }).map((_, i) => (
        <Skeleton key={i} className="h-8 w-full" />
      ))}
    </div>
  );
}
