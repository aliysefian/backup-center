import * as React from "react";
import { Copy, Download, Search } from "lucide-react";
import type { JobLog } from "@/api/types";
import { filterLogs, type StreamStatus } from "@/hooks/useJobStream";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Label } from "@/components/ui/label";
import { Pill, type Tone } from "@/components/status";
import { formatTime } from "@/lib/format";
import { cn } from "@/lib/utils";

const MAX_RENDER = 2000;
const BASE_LEVELS = ["INFO", "WARNING", "ERROR"];
const LEVEL_CLASS: Record<string, string> = { ERROR: "text-danger", CRITICAL: "text-danger", WARNING: "text-warning", DEBUG: "text-muted-foreground", INFO: "text-foreground" };

const STATUS_VIEW: Record<StreamStatus, { label: string; tone: Tone }> = {
  idle: { label: "Idle", tone: "neutral" },
  connecting: { label: "Connecting…", tone: "neutral" },
  open: { label: "Live", tone: "info" },
  reconnecting: { label: "Reconnecting…", tone: "warning" },
  ended: { label: "Stream ended", tone: "neutral" },
  closed: { label: "Disconnected", tone: "danger" },
};

export function LogViewer({ logs, status }: { logs: JobLog[]; status: StreamStatus }) {
  const [hidden, setHidden] = React.useState<Set<string>>(new Set());
  const [q, setQ] = React.useState("");
  const [auto, setAuto] = React.useState(true);
  const box = React.useRef<HTMLDivElement>(null);

  const levels = React.useMemo(() => {
    const extra = [...new Set(logs.map((l) => l.level))].filter((l) => !BASE_LEVELS.includes(l));
    return [...BASE_LEVELS, ...extra.sort()];
  }, [logs]);
  const include = React.useMemo(() => new Set(levels.filter((l) => !hidden.has(l))), [levels, hidden]);
  const filtered = React.useMemo(() => (include.size === 0 ? [] : filterLogs(logs, include, q)), [logs, include, q]);
  const shown = filtered.length > MAX_RENDER ? filtered.slice(filtered.length - MAX_RENDER) : filtered;

  React.useEffect(() => {
    if (auto && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [shown.length, auto]);

  const text = () => filtered.map((l) => `${l.ts} ${l.level.padEnd(7)} ${l.message}`).join("\n");
  const sv = STATUS_VIEW[status];

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex gap-1" role="group" aria-label="Log levels">
          {levels.map((l) => (
            <Button key={l} size="sm" variant={hidden.has(l) ? "outline" : "secondary"} aria-pressed={!hidden.has(l)} onClick={() => setHidden((h) => { const n = new Set(h); if (n.has(l)) n.delete(l); else n.add(l); return n; })} className={cn("h-7 px-2 font-mono text-[11px]", hidden.has(l) && "text-muted-foreground line-through")}>
              {l}
            </Button>
          ))}
        </div>
        <div className="relative min-w-[160px] flex-1 sm:max-w-xs">
          <Search className="pointer-events-none absolute left-2 top-2 h-4 w-4 text-muted-foreground" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search logs" aria-label="Search logs" className="pl-7" />
        </div>
        <div className="flex items-center gap-1.5">
          <Switch id="autoscroll" checked={auto} onCheckedChange={setAuto} />
          <Label htmlFor="autoscroll">Auto-scroll</Label>
        </div>
        <div className="ml-auto flex items-center gap-1">
          <span data-testid="stream-status" data-status={status} title="If the connection drops the browser reconnects automatically and the server replays missed events.">
            <Pill tone={sv.tone}>{sv.label}</Pill>
          </span>
          <Button size="icon" variant="ghost" aria-label="Copy logs" title="Copy logs" onClick={() => void navigator.clipboard?.writeText(text())}>
            <Copy />
          </Button>
          <Button
            size="icon"
            variant="ghost"
            aria-label="Download logs"
            title="Download logs"
            onClick={() => {
              const url = URL.createObjectURL(new Blob([text()], { type: "text/plain" }));
              const a = document.createElement("a");
              a.href = url;
              a.download = "job-log.txt";
              a.click();
              URL.revokeObjectURL(url);
            }}
          >
            <Download />
          </Button>
        </div>
      </div>
      <div ref={box} role="log" aria-label="Job log" aria-live="off" tabIndex={0} className="h-80 overflow-auto rounded-md border bg-muted/30 p-2 font-mono text-[12px] leading-5">
        {shown.length === 0 ? (
          <p className="p-2 text-muted-foreground">{logs.length === 0 ? (status === "ended" ? "No log lines were recorded." : "Waiting for log output…") : "No log lines match the current filters."}</p>
        ) : (
          shown.map((l) => (
            <div key={l.id} data-level={l.level} className="flex gap-2 whitespace-pre-wrap break-words">
              <span className="shrink-0 text-muted-foreground">{formatTime(l.ts)}</span>
              <span className={cn("w-[3.5rem] shrink-0 font-semibold", LEVEL_CLASS[l.level] ?? "")}>{l.level.slice(0, 5)}</span>
              <span className="min-w-0">{l.message}</span>
            </div>
          ))
        )}
      </div>
      <p className="text-[11px] text-muted-foreground">
        {filtered.length === logs.length ? `${logs.length} lines` : `${filtered.length} of ${logs.length} lines`}
        {filtered.length > MAX_RENDER && ` · showing the last ${MAX_RENDER}`}
      </p>
    </div>
  );
}
