import * as React from "react";
import { Check, ChevronLeft, ChevronRight, Download, RotateCcw } from "lucide-react";
import { AppLink, docHref } from "./navigation";
import { CodeBlock, CopyButton } from "./markdown";
import { allCommands, configYaml, errors, missing, parseDockerLabels, PROVIDERS, SCHEDULES, stages, units, withProvider, type Block, type Inputs, type Stage } from "./guideModel";
import { get, reset, set, setInput, useGuide } from "./guideState";

const FIELD_KEYS: Record<string, (keyof Inputs)[]> = {
  provider: [],
  servers: ["server_id", "prod_host", "bc_ip", "ssh_port"],
  deployment: ["source_id", "compose_project", "compose_service", "container", "pg_role", "pg_databases", "files_path"],
  ssh: [],
  config: ["calendar", "custom_calendar", "keep_last", "min_age_hours", "max_minutes"],
};

function Field({ id, label, value, onChange, error, hint, placeholder, type = "text" }: { id: string; label: string; value: string | number; onChange: (v: string) => void; error?: string; hint?: string; placeholder?: string; type?: string }) {
  return (
    <label className="guide-field" htmlFor={id}>
      <span>{label}</span>
      <input id={id} type={type} value={value} placeholder={placeholder} aria-invalid={!!error} aria-describedby={`${id}-m`} onChange={(e) => onChange(e.target.value)} />
      <small id={`${id}-m`} className={error ? "guide-error" : ""} role={error ? "alert" : undefined}>{error ?? hint ?? ""}</small>
    </label>
  );
}

function Fields({ stage, i, errs }: { stage: Stage; i: Inputs; errs: Record<string, string> }) {
  const e = (k: keyof Inputs) => errs[k];
  const pg = i.provider === "postgresql" || i.provider === "postgresql-standalone";
  return (
    <div className="guide-fields">
      {stage.fields.includes("provider") && (
        <fieldset className="provider-choice">
          <legend>What should the production server back up?</legend>
          {PROVIDERS.map((p) => (
            <label key={p.id} className={i.provider === p.id ? "on" : ""}>
              <input type="radio" name="provider" checked={i.provider === p.id} onChange={() => set((s) => ({ ...s, inputs: withProvider(s.inputs, p.id), touched: s.touched }))} />
              <span><strong>{p.label}</strong><small>{p.blurb}</small></span>
            </label>
          ))}
        </fieldset>
      )}
      {stage.fields.includes("servers") && (
        <div className="guide-grid">
          <Field id="g-server" label="Server id in Backup Center" value={i.server_id} onChange={(v) => setInput({ server_id: v })} error={e("server_id")} hint="your choice, e.g. prod-gitlab" />
          <Field id="g-host" label="PRODUCTION SERVER address" value={i.prod_host} onChange={(v) => setInput({ prod_host: v })} error={e("prod_host")} placeholder="203.0.113.50" />
          <Field id="g-port" label="SSH port" value={i.ssh_port} onChange={(v) => setInput({ ssh_port: v })} error={e("ssh_port")} />
          <Field id="g-bc" label="BACKUP CENTER SERVER address" value={i.bc_ip} onChange={(v) => setInput({ bc_ip: v })} error={e("bc_ip")} hint="as the production server sees it (host/NAT address, not a container's)" placeholder="203.0.113.10" />
          <label className="guide-check"><input type="checkbox" checked={i.pin_key} onChange={(ev) => setInput({ pin_key: ev.target.checked })} /> Pin the key to Backup Center's address (recommended)</label>
        </div>
      )}
      {stage.fields.includes("deployment") && (
        <>
          {i.provider !== "files" && <DockerParser />}
          <div className="guide-grid">
            <Field id="g-source" label="Source id" value={i.source_id} onChange={(v) => setInput({ source_id: v })} error={e("source_id")} hint={`names the export folder and the units: backup-export-${i.source_id}.timer`} />
            {(i.provider === "gitlab" || i.provider === "postgresql") && <>
              <Field id="g-project" label="Compose project" value={i.compose_project} onChange={(v) => setInput({ compose_project: v })} error={e("compose_project")} hint="docker compose ls" />
              <Field id="g-service" label="Compose service" value={i.compose_service} onChange={(v) => setInput({ compose_service: v })} error={e("compose_service")} />
            </>}
            {i.provider !== "files" && <Field id="g-container" label={i.provider === "postgresql-standalone" ? "Container name (required)" : "Container name (for the commands)"} value={i.container} onChange={(v) => setInput({ container: v })} error={e("container")} />}
            {pg && <>
              <Field id="g-role" label="Backup role" value={i.pg_role} onChange={(v) => setInput({ pg_role: v })} error={e("pg_role")} hint="dedicated, not a superuser" />
              <Field id="g-dbs" label="Databases (explicit)" value={i.pg_databases} onChange={(v) => setInput({ pg_databases: v })} error={e("pg_databases")} hint="comma separated; none are added automatically" />
            </>}
            {i.provider === "files" && <Field id="g-path" label="Path to back up" value={i.files_path} onChange={(v) => setInput({ files_path: v })} error={e("files_path")} hint="the application's own directory or file" />}
          </div>
        </>
      )}
      {stage.fields.includes("config") && (
        <>
          <div className="guide-grid">
            <label className="guide-field"><span>Schedule</span>
              <select value={i.calendar} onChange={(ev) => setInput({ calendar: ev.target.value as Inputs["calendar"] })}>{Object.entries(SCHEDULES).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}</select>
              <small>Backup Center expects an export about every {SCHEDULES[i.calendar].interval} h</small></label>
            {i.calendar === "custom" && <Field id="g-cal" label="OnCalendar" value={i.custom_calendar} onChange={(v) => setInput({ custom_calendar: v })} error={e("custom_calendar")} />}
            <Field id="g-keep" label="Keep at least N exports" type="number" value={i.keep_last} onChange={(v) => setInput({ keep_last: Number(v) })} error={e("keep_last")} hint="keep_last_successful" />
            <Field id="g-age" label="Never delete younger than (hours)" type="number" value={i.min_age_hours} onChange={(v) => setInput({ min_age_hours: Number(v) })} error={e("min_age_hours")} hint="minimum_age_hours" />
            <Field id="g-max" label="Longest run (minutes)" type="number" value={i.max_minutes} onChange={(v) => setInput({ max_minutes: Number(v) })} error={e("max_minutes")} hint="max_execution_minutes; a large GitLab can take hours" />
          </div>
          <label className="guide-check"><input type="checkbox" checked={i.enabled} onChange={(ev) => setInput({ enabled: ev.target.checked })} /> <strong>Enabled</strong>: the source runs and gets a timer (`enabled: {String(i.enabled)}` is written explicitly)</label>
          {i.provider === "gitlab" && (
            <fieldset className="guide-what">
              <legend>GitLab configuration to include (paths inside the container)</legend>
              <label className="guide-check"><input type="checkbox" checked={i.include_secrets} onChange={(ev) => setInput({ include_secrets: ev.target.checked })} /> Include gitlab-secrets.json: needed to restore stored secrets; makes the configuration archive <strong>sensitive</strong> (anyone who can download exports can read it)</label>
              <label className="guide-check"><input type="checkbox" checked={i.extra_gitlab.includes("/etc/gitlab/trusted-certs")} onChange={(ev) => setInput({ extra_gitlab: toggle(i.extra_gitlab, "/etc/gitlab/trusted-certs", ev.target.checked) })} /> /etc/gitlab/trusted-certs (public CA certificates)</label>
              <label className="guide-check"><input type="checkbox" checked={i.extra_gitlab.includes("/etc/gitlab/ssl")} onChange={(ev) => setInput({ extra_gitlab: toggle(i.extra_gitlab, "/etc/gitlab/ssl", ev.target.checked) })} /> /etc/gitlab/ssl (TLS <strong>private keys</strong>: marks the archive sensitive)</label>
              <small>Compose files, .env and Runner configuration are not in GitLab's archive: back them up with a separate files source.</small>
            </fieldset>
          )}
        </>
      )}
    </div>
  );
}
const toggle = (l: string[], v: string, on: boolean) => (on ? [...new Set([...l, v])] : l.filter((x) => x !== v));

function DockerParser() {
  const [text, setText] = React.useState("");
  const rows = React.useMemo(() => parseDockerLabels(text), [text]);
  return (
    <details className="parser">
      <summary>Paste the output of the docker ps command to fill the names</summary>
      <p className="guide-note">Parsed locally in your browser. This is <strong>not</strong> a check of your server: it only copies the names you paste.</p>
      <textarea aria-label="docker ps output" rows={4} value={text} onChange={(e) => setText(e.target.value)} placeholder={"gitlab-gitlab-1\tgitlab\tgitlab\tgitlab/gitlab-ee:17.5.2-ee.0"} />
      {rows.length > 0 && <ul>{rows.map((r) => <li key={r.container}><button className="text-button" onClick={() => setInput({ container: r.container, compose_project: r.project, compose_service: r.service })}>Use {r.container}</button> <small>{r.project || "no Compose labels"} / {r.service} {r.image}</small></li>)}</ul>}
    </details>
  );
}

function BlockView({ b }: { b: Block }) {
  if (b.kind === "commands") return <div><CodeBlock lang="bash" meta={`[${b.ctx}]`} code={b.lines.join("\n")} />{b.note && <p className="guide-note">{b.note}</p>}</div>;
  if (b.kind === "yaml") return <CodeBlock lang="yaml" meta={`[${b.ctx}: ${b.file}]`} code={b.body} />;
  if (b.kind === "output") return <CodeBlock lang="text" meta="output" code={b.body} />;
  if (b.kind === "note") return <p className={`guide-callout ${b.tone}`} role="note">{b.text}</p>;
  return (
    <div className="ui-steps"><span className="ctx ctx-ui">{b.ctx}</span><ol>{b.steps.map((s) => <li key={s}>{s}</li>)}</ol></div>
  );
}

export function SetupGuide() {
  const g = useGuide();
  const i = g.inputs;
  const list = React.useMemo(() => stages(i), [i]);
  const errs = errors(i);
  const idx = Math.min(g.stage, list.length - 1);
  const cur = list[idx];
  const relevant = cur.fields.flatMap((f) => FIELD_KEYS[f] ?? []);
  const stageErrors = relevant.filter((k) => errs[k]);
  const done = list.filter((s) => g.done[s.id]).length;
  const go = (n: number) => set((s) => ({ ...s, stage: Math.max(0, Math.min(list.length - 1, n)) }));
  const yaml = React.useMemo(() => configYaml(i), [i]);
  const u = units(i);
  const todo = missing(i);
  const sequence = list.flatMap((s) => [`# ===== ${s.title} =====`, ...allCommands(s)]).join("\n");
  const download = () => {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([yaml], { type: "text/yaml" }));
    a.download = "config.yaml";
    a.click();
    URL.revokeObjectURL(a.href);
  };
  return (
    <main id="content" className="guide">
      <header className="guide-head">
        <p className="eyebrow">Interactive setup guide</p>
        <h1>Deploy Read-only Backup Export</h1>
        <p>Two Ubuntu servers, one set of values. Every command, unit name and configuration file below (and the examples in the tutorials) is generated from what you enter here.</p>
        <p className="guide-callout info" role="note">This page runs in your browser and cannot run commands on, or check, any server. Your answers stay in this browser. It never asks for a password, token or private key: <strong>do not type one into any field</strong>.</p>
      </header>
      <div className="guide-layout">
        <nav className="guide-stages" aria-label="Setup stages">
          <div className="guide-progress" role="progressbar" aria-valuemin={0} aria-valuemax={list.length} aria-valuenow={done} aria-label="Progress"><i style={{ width: `${(done / list.length) * 100}%` }} /><span>{done} of {list.length} stages done</span></div>
          <ol>{list.map((s, n) => <li key={s.id}><button className={`${n === idx ? "active" : ""} ${g.done[s.id] ? "done" : ""}`} onClick={() => go(n)} aria-current={n === idx ? "step" : undefined}>{g.done[s.id] ? <Check /> : <b>{n + 1}</b>} <span>{s.title}</span></button></li>)}</ol>
          <button className="text-button guide-reset" onClick={() => { if (window.confirm("Clear your values and progress in this browser?")) reset(); }}><RotateCcw /> Start over</button>
        </nav>
        <article className="guide-card" data-testid="guide-step">
          <p className="eyebrow">Stage {idx + 1} of {list.length}</p>
          <h2>{cur.title}</h2>
          <p>{cur.objective}</p>
          <Fields stage={cur} i={i} errs={errs} />
          {todo.length > 0 && idx >= 1 && <p className="guide-note">Not filled in yet: {todo.join("; ")}. Commands show a visible placeholder until you do.</p>}
          {cur.blocks.map((b, n) => <BlockView key={n} b={b} />)}
          {cur.id === "config" && <div className="guide-actions"><button className="primary-button" onClick={download}><Download /> Download config.yaml</button><CopyButton value={yaml} label="Copy YAML" /></div>}
          {allCommands(cur).length > 1 && <div className="guide-actions"><CopyButton value={allCommands(cur).join("\n")} label="Copy all commands of this stage" /></div>}
          {cur.verify && <label className="guide-confirm"><input type="checkbox" checked={!!g.done[cur.id]} onChange={(e) => set((s) => ({ ...s, done: { ...s.done, [cur.id]: e.target.checked } }))} /> {cur.verify}</label>}
          {cur.fails.length > 0 && <details><summary>If it does not work</summary><ul>{cur.fails.map((f) => <li key={f.code}>{f.text}: <AppLink href={docHref("troubleshooting-export", f.code)}><code>{f.code}</code></AppLink></li>)}</ul></details>}
          {cur.docs.length > 0 && <p className="guide-links">Read more: {cur.docs.map((d, n) => <React.Fragment key={d.slug}>{n > 0 && " · "}<AppLink href={docHref(d.slug, d.section)}>{d.label}</AppLink></React.Fragment>)}</p>}
          {stageErrors.length > 0 && <p className="guide-error" role="alert">Fix the highlighted value{stageErrors.length > 1 ? "s" : ""} first: {stageErrors.map((k) => errs[k]).join("; ")}</p>}
          <div className="guide-nav">
            <button className="text-button" disabled={idx === 0} onClick={() => go(idx - 1)}><ChevronLeft /> Back</button>
            <button className="primary-button" disabled={idx >= list.length - 1 || stageErrors.length > 0 || (!!cur.verify && !g.done[cur.id])} title={stageErrors.length ? "Fix the highlighted values first" : !g.done[cur.id] ? "Confirm the stage first" : undefined} onClick={() => go(idx + 1)}>Next <ChevronRight /></button>
          </div>
          {done === list.length && <p className="guide-callout info" role="status"><strong>Done.</strong> Add the operating routine: <AppLink href={docHref("ops-monitoring")}>monitoring</AppLink>, <AppLink href={docHref("ops-storage-retention")}>storage and retention</AppLink>, and the <AppLink href={docHref("start-production-checklist")}>production checklist</AppLink>.</p>}
        </article>
        <aside className="guide-review" aria-label="Review">
          <section className="context-card">
            <h2>Your deployment</h2>
            <dl>
              <dt>Provider</dt><dd>{PROVIDERS.find((p) => p.id === i.provider)?.label}</dd>
              <dt>Server id</dt><dd>{i.server_id}</dd>
              <dt>Production</dt><dd>{i.prod_host ? `${i.prod_host} (SSH ${i.ssh_port})` : <em>not set</em>}</dd>
              <dt>Backup Center</dt><dd>{i.bc_ip || <em>not set</em>}</dd>
              <dt>Source id</dt><dd>{i.source_id}</dd>
              <dt>Service unit</dt><dd><code>{u.service}</code></dd>
              <dt>Timer unit</dt><dd><code>{u.timer}</code></dd>
            </dl>
          </section>
          <section className="context-card">
            <h2>Everything at once</h2>
            <CopyButton value={sequence} label="Copy every command" />
            <button className="text-button" onClick={download}><Download /> config.yaml</button>
            <p className="guide-note">Commands are grouped by where they run. Do not paste the whole sequence blindly: steps depend on each other and some run on different machines.</p>
          </section>
        </aside>
      </div>
    </main>
  );
}
export { get };
