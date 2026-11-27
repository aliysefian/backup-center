import * as React from "react";
import { useMutation } from "@tanstack/react-query";
import { Fingerprint, Loader2 } from "lucide-react";
import { discoverHostKey } from "@/api/queries";
import type { HostKey } from "@/api/types";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ErrorPanel } from "@/components/error-panel";

/** Discovers host keys; a key can only be adopted after the admin ticks the out-of-band verification box. */
export function HostKeyDiscovery({ host, port, onUse }: { host: string; port: number; onUse: (knownHostsLine: string) => void }) {
  const [verified, setVerified] = React.useState<Record<number, boolean>>({});
  const [used, setUsed] = React.useState<number | null>(null);
  const m = useMutation({ mutationFn: () => discoverHostKey(host, port), onSuccess: () => { setVerified({}); setUsed(null); } });
  const keys: HostKey[] = m.data?.keys ?? [];
  return (
    <div className="space-y-2 rounded-md border bg-muted/30 p-2.5">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" disabled={!host || m.isPending} onClick={() => m.mutate()}>
          {m.isPending ? <Loader2 className="animate-spin" /> : <Fingerprint />} Discover host key
        </Button>
        <span className="text-[11px] text-muted-foreground">Nothing is trusted automatically. Compare the fingerprint with the server console or your records.</span>
      </div>
      {m.isError && <ErrorPanel error={m.error} compact />}
      {keys.map((k, i) => (
        <div key={k.known_hosts_line} className="space-y-1.5 rounded border bg-card p-2" data-testid="host-key">
          <p className="text-xs">
            <span className="font-medium">{k.type}</span>
            {k.bits ? ` · ${k.bits} bits` : ""}
          </p>
          <code className="block break-all font-mono text-xs">{k.fingerprint}</code>
          <div className="flex flex-wrap items-center gap-3">
            <label className="flex items-center gap-2 text-xs">
              <Checkbox checked={!!verified[i]} onCheckedChange={(c) => setVerified((x) => ({ ...x, [i]: c === true }))} aria-label={`I verified this fingerprint out-of-band (${k.type})`} />
              I verified this fingerprint out-of-band
            </label>
            <Button size="sm" disabled={!verified[i]} onClick={() => { onUse(k.known_hosts_line); setUsed(i); }}>
              Use this key
            </Button>
            {used === i && <span className="text-xs text-success">Key added to known_hosts</span>}
          </div>
        </div>
      ))}
    </div>
  );
}
