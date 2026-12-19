import { useNavigate } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Play } from "lucide-react";
import { Button } from "./ui/button";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from "./ui/dropdown-menu";
import { useToast } from "./ui/toast";
import { runBackup } from "@/api/queries";
import { ApiError } from "@/api/client";
import { useAuth } from "@/lib/auth";

export interface RunnableSource {
  id: string;
  name: string;
  enabled?: boolean;
  /** a read-only export source never runs a backup on the production server: its job is an import, started from its own page */
  read_only_export?: boolean;
}

/** The single primary action: Run Backup. One source -> plain button; several -> split dropdown source picker. */
export function RunBackupButton({ sources, disabled }: { sources: RunnableSource[]; disabled?: boolean }) {
  const { can } = useAuth();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { toast } = useToast();
  const m = useMutation({
    mutationFn: (id: string) => runBackup(id),
    onSuccess: (job) => {
      void qc.invalidateQueries({ queryKey: ["dashboard"] });
      void qc.invalidateQueries({ queryKey: ["jobs"] });
      navigate(`/jobs/${job.id}`);
    },
    onError: (e) => toast({ variant: "error", title: "Could not start backup", description: e instanceof ApiError ? `${e.message}${e.correlationId ? ` (ref ${e.correlationId})` : ""}` : String(e) }),
  });
  const list = sources.filter((s) => s.enabled !== false && !s.read_only_export);
  const allowed = can("operator");
  const off = disabled || !allowed || list.length === 0 || m.isPending;
  const title = !allowed ? "Requires operator role" : list.length === 0 ? "No enabled sources" : undefined;

  if (list.length <= 1) {
    return (
      <Button disabled={off} title={title} onClick={() => list[0] && m.mutate(list[0].id)}>
        <Play /> Run Backup
      </Button>
    );
  }
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button disabled={off} title={title}>
          <Play /> Run Backup <ChevronDown />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Choose source</DropdownMenuLabel>
        {list.map((s) => (
          <DropdownMenuItem key={s.id} onSelect={() => m.mutate(s.id)}>
            {s.name}
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
