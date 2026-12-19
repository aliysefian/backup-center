import { Link } from "react-router-dom";
import { ShieldAlert } from "lucide-react";

/** Shown wherever an unrestricted SSH command channel is configured: the safer alternative is the Read-only Backup Export mode. */
export function StandardSshWarning({ compact = false }: { compact?: boolean }) {
  return (
    <div role="note" className={`flex items-start gap-2 rounded-md border border-warning/40 bg-warning-soft p-2 text-xs ${compact ? "" : "p-3"}`} data-testid="standard-ssh-warning">
      <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-warning" />
      <p>
        <strong>Standard SSH gives Backup Center an unrestricted command channel to this server.</strong> If Backup Center were compromised, its SSH key could run commands there. For security-sensitive production servers use the{" "}
        <Link className="text-primary underline" to="/export">Read-only Backup Export</Link> mode: the server makes its own backups and Backup Center can only download finished ones.
      </p>
    </div>
  );
}
