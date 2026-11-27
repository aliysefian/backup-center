import * as React from "react";
import { API_BASE } from "@/api/client";
import type { JobLog } from "@/api/types";

export type StreamStatus = "idle" | "connecting" | "open" | "reconnecting" | "ended" | "closed";

export interface JobSnapshot {
  state?: string;
  bytes_done?: number;
  bytes_total?: number | null;
  speed_bps?: number | null;
}

export interface StreamEvent {
  name: string;
  id: number | null;
  data: Record<string, unknown>;
}

const MAX_LOGS = 20000;

export function filterLogs(logs: JobLog[], levels: ReadonlySet<string> | string[], q: string): JobLog[] {
  const set = levels instanceof Set ? levels : new Set(levels);
  const needle = q.trim().toLowerCase();
  return logs.filter((l) => (set.size === 0 || set.has(l.level.toUpperCase())) && (!needle || l.message.toLowerCase().includes(needle)));
}

/** Insert a log by id keeping order, ignoring duplicates (replay after reconnect). */
export function mergeLog(logs: JobLog[], entry: JobLog): JobLog[] {
  const last = logs[logs.length - 1];
  if (!last || entry.id > last.id) {
    const next = logs.length >= MAX_LOGS ? logs.slice(logs.length - MAX_LOGS + 1) : logs.slice();
    next.push(entry);
    return next;
  }
  if (logs.some((l) => l.id === entry.id)) return logs;
  return [...logs, entry].sort((a, b) => a.id - b.id);
}

/**
 * Subscribes to GET /jobs/{id}/events. EventSource reconnects automatically and resends Last-Event-ID, so missed events
 * are replayed by the server; duplicates are dropped by id.
 */
export function useJobStream(jobId: string | undefined, onEvent?: (e: StreamEvent) => void) {
  const [logs, setLogs] = React.useState<JobLog[]>([]);
  const [status, setStatus] = React.useState<StreamStatus>("idle");
  const [snapshot, setSnapshot] = React.useState<JobSnapshot | null>(null);
  const [reconnects, setReconnects] = React.useState(0);
  const cb = React.useRef(onEvent);
  React.useEffect(() => {
    cb.current = onEvent;
  }, [onEvent]);

  React.useEffect(() => {
    if (!jobId || typeof EventSource === "undefined") return;
    setLogs([]);
    setSnapshot(null);
    setStatus("connecting");
    setReconnects(0);
    const es = new EventSource(`${API_BASE}/jobs/${encodeURIComponent(jobId)}/events`, { withCredentials: true });

    const parse = (ev: MessageEvent): Record<string, unknown> => {
      try {
        return JSON.parse(ev.data as string) as Record<string, unknown>;
      } catch {
        return {};
      }
    };
    const emit = (name: string, ev: MessageEvent, data: Record<string, unknown>) => {
      const id = ev.lastEventId ? Number(ev.lastEventId) : null;
      cb.current?.({ name, id: Number.isFinite(id) ? id : null, data });
    };

    es.onopen = () => setStatus("open");
    es.onerror = () => {
      if (es.readyState === EventSource.CLOSED) setStatus((s) => (s === "ended" ? s : "closed"));
      else {
        setStatus((s) => (s === "ended" ? s : "reconnecting"));
        setReconnects((n) => n + 1);
      }
    };
    es.addEventListener("log", (ev) => {
      const m = ev as MessageEvent;
      const d = parse(m);
      setStatus("open");
      const entry: JobLog = { id: Number(d.id ?? m.lastEventId), ts: String(d.ts ?? ""), level: String(d.level ?? "INFO").toUpperCase(), message: String(d.message ?? "") };
      setLogs((cur) => mergeLog(cur, entry));
      emit("log", m, d);
    });
    for (const name of ["state", "progress"]) {
      es.addEventListener(name, (ev) => {
        const m = ev as MessageEvent;
        setStatus("open");
        emit(name, m, parse(m));
      });
    }
    es.addEventListener("job", (ev) => {
      const m = ev as MessageEvent;
      const d = parse(m) as JobSnapshot;
      setSnapshot(d);
      emit("job", m, d as Record<string, unknown>);
    });
    es.addEventListener("end", (ev) => {
      const m = ev as MessageEvent;
      const d = parse(m) as JobSnapshot;
      setSnapshot(d);
      setStatus("ended");
      emit("end", m, d as Record<string, unknown>);
      es.close();
    });
    return () => es.close();
  }, [jobId]);

  return { logs, status, snapshot, reconnects };
}
