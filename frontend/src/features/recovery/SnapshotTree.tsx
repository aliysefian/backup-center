import * as React from "react";
import { ChevronRight, File, Folder, Home } from "lucide-react";
import { useSnapshotFiles } from "@/api/queries";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { ErrorPanel } from "@/components/error-panel";
import { DefaultSkeleton } from "@/components/query-state";
import { EmptyState } from "@/components/empty-state";
import { formatBytes } from "@/lib/format";
import { useDebounced } from "@/hooks/useDebounced";
import { breadcrumbs, coveredByAncestor, joinPath, toggleSelection } from "./paths";

export function SnapshotTree({ snapshotId, selected, onChange }: { snapshotId: string; selected: string[]; onChange: (s: string[]) => void }) {
  const [prefix, setPrefix] = React.useState("");
  const [search, setSearch] = React.useState("");
  const q = useDebounced(search, 300);
  const files = useSnapshotFiles(snapshotId, prefix, q, 1);
  return (
    <div className="rounded-md border">
      <div className="flex flex-wrap items-center gap-2 border-b p-2">
        <nav aria-label="Path" className="flex min-w-0 flex-1 flex-wrap items-center gap-0.5 text-xs">
          <button className="flex items-center gap-1 rounded px-1 py-0.5 hover:bg-accent" onClick={() => setPrefix("")}>
            <Home className="h-3.5 w-3.5" /> snapshot
          </button>
          {breadcrumbs(prefix).map((b) => (
            <React.Fragment key={b.path}>
              <ChevronRight className="h-3 w-3 text-muted-foreground" />
              <button className="rounded px-1 py-0.5 hover:bg-accent" onClick={() => setPrefix(b.path)}>
                {b.label}
              </button>
            </React.Fragment>
          ))}
        </nav>
        <Input className="h-7 w-44" placeholder="Search files" aria-label="Search files" value={search} onChange={(e) => setSearch(e.target.value)} />
      </div>
      <div className="max-h-72 overflow-auto">
        {files.isPending ? (
          <div className="p-2"><DefaultSkeleton rows={4} /></div>
        ) : files.isError ? (
          <div className="p-2"><ErrorPanel error={files.error} onRetry={() => void files.refetch()} compact /></div>
        ) : files.data.items.length === 0 ? (
          <EmptyState title="No entries" description={q ? "No files match the search." : "This folder is empty."} className="py-6" />
        ) : (
          <ul>
            {files.data.items.map((it) => {
              // search results return full file paths in `path`; directory rows are built from prefix
              const path = it.type === "file" && it.path ? it.path : joinPath(prefix, it.name);
              const anc = coveredByAncestor(selected, path);
              const checked = anc || selected.includes(path);
              return (
                <li key={path} className="flex items-center gap-2 border-b px-2 py-1 last:border-0 hover:bg-muted/40">
                  <Checkbox checked={checked} disabled={anc} aria-label={`Select ${path}`} onCheckedChange={() => onChange(toggleSelection(selected, path))} />
                  {it.type === "dir" ? <Folder className="h-4 w-4 text-info" /> : <File className="h-4 w-4 text-muted-foreground" />}
                  {it.type === "dir" ? (
                    <button className="min-w-0 flex-1 truncate text-left hover:underline" onClick={() => { setSearch(""); setPrefix(path); }}>
                      {it.name}
                    </button>
                  ) : (
                    <span className="min-w-0 flex-1 truncate" title={path}>{q ? path : it.name}</span>
                  )}
                  <span className="shrink-0 text-xs text-muted-foreground">
                    {it.type === "dir" ? `${it.files ?? 0} files · ` : ""}{formatBytes(it.size)}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </div>
    </div>
  );
}
