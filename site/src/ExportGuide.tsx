import * as React from "react";
import { Check, ChevronLeft, ChevronRight, Clipboard, RotateCcw } from "lucide-react";
import { Mermaid } from "./Mermaid";
import { AppLink, docHref } from "./navigation";
import { configYaml, defaults, errors, missing, steps, type GuideInputs } from "./guideModel";

const KEY = "bc-export-guide-v1";
const DIAGRAM = `flowchart LR
  subgraph PROD[Production server]
    T[systemd timers] --> P[backup-export, root]
    P --> S[(private staging)]
    S -->|one atomic rename| E[(exports: read-only)]
    SSHD[sshd: chroot + internal-sftp -R] --> E
  end
  BC[Backup Center] -->|SFTP only, pinned host key| SSHD`;

interface Saved { inputs: GuideInputs; done: Record<string, boolean>; step: number }
const load = (): Saved => {
  try {
    const s = JSON.parse(localStorage.getItem(KEY) ?? "null") as Saved | null;
    if (s && s.inputs) return { inputs: { ...defaults, ...s.inputs }, done: s.done ?? {}, step: Math.min(Math.max(s.step ?? 0, 0), 99) };
  } catch { /* corrupt storage: start fresh */ }
  return { inputs: defaults, done: {}, step: 0 };
};

function Copy({ value, label = "Copy" }: { value: string; label?: string }) {
  const [ok, setOk] = React.useState(false);
  return <button className="copy-button" aria-label={label} onClick={async () => { await navigator.clipboard.writeText(value); setOk(true); window.setTimeout(() => setOk(false), 1500); }}>{ok ? <Check /> : <Clipboard />}{ok ? "Copied" : "Copy"}</button>;
}

function Field({ label, id, value, onChange, error, hint, placeholder }: { label: string; id: string; value: string; onChange: (v: string) => void; error?: string; hint?: string; placeholder?: string }) {
  return (
    <label className="guide-field" htmlFor={id}>
      <span>{label}</span>
      <input id={id} value={value} placeholder={placeholder} aria-invalid={!!error} onChange={(e) => onChange(e.target.value)} />
      {error ? <small className="guide-error" role="alert">{error}</small> : hint ? <small>{hint}</small> : null}
    </label>
  );
}

export function ExportGuide() {
  const [saved, setSaved] = React.useState<Saved>(load);
  const { inputs, done, step } = saved;
  React.useEffect(() => { try { localStorage.setItem(KEY, JSON.stringify(saved)); } catch { /* private mode */ } }, [saved]);
  const set = (p: Partial<GuideInputs>) => setSaved((s) => ({ ...s, inputs: { ...s.inputs, ...p } }));
  const errs = errors(inputs);
  const list = steps(inputs);
  const cur = list[Math.min(step, list.length - 1)];
  const doneCount = list.filter((s) => done[s.id]).length;
  const todo = missing(inputs);
  const go = (n: number) => setSaved((s) => ({ ...s, step: Math.max(0, Math.min(list.length - 1, n)) }));
  const yaml = React.useMemo(() => configYaml(inputs), [inputs]);
  const blocked = Object.keys(errs).length > 0;

  return (
    <main id="content" className="guide">
      <header className="guide-head">
        <p className="eyebrow">Interactive guide</p>
        <h1>Set up Read-only Backup Export</h1>
        <p>The production server makes its own backups; Backup Center only downloads the finished ones over read-only SFTP, so a compromised Backup Center cannot run commands or change anything. Fill in your values once: every command and the configuration file below update as you type, and your progress is kept in this browser.</p>
        <p className="guide-links"><AppLink href={docHref("read-only-export")}>Reference</AppLink> · <AppLink href={docHref("tutorial-read-only-export")}>Written tutorial</AppLink> · <AppLink href={docHref("read-only-export-threat-model")}>Threat model</AppLink></p>
      </header>
      <Mermaid source={DIAGRAM} />

      <section className="guide-values" aria-label="Your values">
        <h2>1. Your values</h2>
        <div className="guide-grid">
          <Field id="g-server" label="Server id (in Backup Center)" value={inputs.serverId} onChange={(v) => set({ serverId: v })} error={errs.serverId} hint="e.g. prod1" />
          <Field id="g-host" label="Production server address" value={inputs.host} onChange={(v) => set({ host: v })} error={errs.host} placeholder="203.0.113.50 or prod1.example.com" />
          <Field id="g-center" label="Backup Center's address" value={inputs.centerIp} onChange={(v) => set({ centerIp: v })} error={errs.centerIp} hint="pins the key to this address (recommended)" placeholder="203.0.113.10" />
        </div>
        <fieldset className="guide-what">
          <legend>What should the server back up?</legend>
          <label><input type="checkbox" checked={inputs.wantPostgres} onChange={(e) => set({ wantPostgres: e.target.checked })} /> PostgreSQL in Docker Compose</label>
          <label><input type="checkbox" checked={inputs.wantGitlab} onChange={(e) => set({ wantGitlab: e.target.checked })} /> GitLab in Docker Compose</label>
          <label><input type="checkbox" checked={inputs.wantFiles} onChange={(e) => set({ wantFiles: e.target.checked })} /> Application files</label>
          {errs.what && <small className="guide-error" role="alert">{errs.what}</small>}
        </fieldset>
        {inputs.wantPostgres && (
          <div className="guide-grid">
            <Field id="g-pgid" label="Source id" value={inputs.pgId} onChange={(v) => set({ pgId: v })} error={errs.pgId} />
            <Field id="g-pgproject" label="Compose project" value={inputs.pgProject} onChange={(v) => set({ pgProject: v })} error={errs.pgProject} hint="docker compose ls" />
            <Field id="g-pgservice" label="Compose service" value={inputs.pgService} onChange={(v) => set({ pgService: v })} error={errs.pgService} />
            <Field id="g-pgrole" label="Backup role" value={inputs.pgRole} onChange={(v) => set({ pgRole: v })} error={errs.pgRole} hint="a dedicated role, not a superuser" />
            <Field id="g-pgdbs" label="Databases (explicit)" value={inputs.pgDatabases} onChange={(v) => set({ pgDatabases: v })} error={errs.pgDatabases} hint="comma separated; none are added automatically" />
          </div>
        )}
        {inputs.wantGitlab && (
          <div className="guide-grid">
            <Field id="g-glproject" label="GitLab Compose project" value={inputs.gitlabProject} onChange={(v) => set({ gitlabProject: v })} error={errs.gitlabProject} />
            <Field id="g-glservice" label="GitLab Compose service" value={inputs.gitlabService} onChange={(v) => set({ gitlabService: v })} error={errs.gitlabService} />
          </div>
        )}
        {inputs.wantFiles && (
          <div className="guide-grid">
            <Field id="g-fid" label="Files source id" value={inputs.filesId} onChange={(v) => set({ filesId: v })} error={errs.filesId} />
            <Field id="g-fpath" label="Path" value={inputs.filesPath} onChange={(v) => set({ filesPath: v })} error={errs.filesPath} hint="the application's own directory or file" />
          </div>
        )}
        {todo.length > 0 && <p className="guide-note">Not filled in yet: {todo.join("; ")}. Commands show a visible placeholder until you do.</p>}
      </section>

      <section aria-label="Steps" className="guide-steps">
        <div className="guide-progress" role="progressbar" aria-valuemin={0} aria-valuemax={list.length} aria-valuenow={doneCount} aria-label="Progress"><i style={{ width: `${(doneCount / list.length) * 100}%` }} /><span>{doneCount} of {list.length} steps done</span></div>
        <ol className="guide-tabs">
          {list.map((s, i) => <li key={s.id}><button className={`${i === step ? "active" : ""} ${done[s.id] ? "done" : ""}`} onClick={() => go(i)} aria-current={i === step ? "step" : undefined}>{done[s.id] ? <Check /> : <b>{i + 1}</b>} {s.title}</button></li>)}
        </ol>
        <article className="guide-card" data-testid="guide-step">
          <p className="eyebrow">Step {step + 1} of {list.length} · {cur.where}</p>
          <h2>{cur.title}</h2>
          <p>{cur.intro}</p>
          {cur.config && (
            <div className="guide-code"><div className="guide-code-bar"><strong>/etc/backup-export/config.yaml</strong><Copy value={yaml} label="Copy configuration" /></div><pre><code>{yaml}</code></pre></div>
          )}
          {(cur.commands ?? []).length > 0 && (
            <div className="guide-code"><div className="guide-code-bar"><strong>{cur.where === "Backup Center" ? "In Backup Center" : "On the production server"}</strong><Copy value={(cur.commands ?? []).join("\n")} /></div><pre><code>{(cur.commands ?? []).join("\n")}</code></pre></div>
          )}
          {cur.expect && <p className="guide-expect"><strong>You should see:</strong> {cur.expect}</p>}
          {cur.ifItFails && <details><summary>If it does not work</summary><ul>{cur.ifItFails.map((x) => <li key={x}>{x}</li>)}</ul></details>}
          <label className="guide-confirm"><input type="checkbox" checked={!!done[cur.id]} onChange={(e) => setSaved((s) => ({ ...s, done: { ...s.done, [cur.id]: e.target.checked } }))} /> {cur.check}</label>
          <div className="guide-nav">
            <button className="text-button" disabled={step === 0} onClick={() => go(step - 1)}><ChevronLeft /> Back</button>
            <button className="primary-button" disabled={step >= list.length - 1 || (blocked && step <= 3) || !done[cur.id]} title={blocked && step <= 3 ? "Fix the highlighted values first" : !done[cur.id] ? "Confirm the step first" : undefined} onClick={() => go(step + 1)}>Next <ChevronRight /></button>
          </div>
          {doneCount === list.length && <p className="guide-finish" role="status"><strong>Done.</strong> The server now generates its own backups and Backup Center imports them. Next: <AppLink href={docHref("read-only-export")}>migrate off standard SSH</AppLink> and revoke the old access on the server.</p>}
        </article>
        <button className="text-button guide-reset" onClick={() => { if (window.confirm("Clear your values and progress in this browser?")) setSaved({ inputs: defaults, done: {}, step: 0 }); }}><RotateCcw /> Start over</button>
      </section>
    </main>
  );
}
