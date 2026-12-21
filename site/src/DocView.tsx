import * as React from "react";
import { ArrowLeft, ArrowRight, Check, Github } from "lucide-react";
import { docs, groups, headingId, type DocPage } from "./content";
import { AppLink, docHref } from "./navigation";
import { Markdown, type Vars } from "./markdown";
import { set, useGuide } from "./guideState";
import { PROVIDERS, docVars, defaultsFor, withProvider, type Provider } from "./guideModel";

/** Which values a document shows: the provider named in its first line (<!-- provider: gitlab -->) decides the examples; the reader's own values replace them. */
export function providerOf(content: string): Provider | null {
  const m = /^<!-- provider: (\w+) -->/.exec(content);
  return (m?.[1] as Provider | undefined) ?? null;
}

export function useVars(doc: DocPage): Vars {
  const guide = useGuide();
  return React.useMemo(() => {
    const p = providerOf(doc.content);
    const base = guide.inputs;
    // the reader's setup is used when it is for this document's provider; otherwise the document's own examples (shared values such as the server address still apply)
    const same = !p || (p === "gitlab" ? base.provider === "gitlab" : p === "postgresql" ? base.provider === "postgresql" || base.provider === "postgresql-standalone" : base.provider === p);
    const inputs = same ? base : { ...withProvider(base, p), source_id: defaultsFor(p).source_id };
    const values = docVars(inputs);
    for (const k of ["prod_host", "bc_ip"]) if (!values[k]) values[k] = k === "prod_host" ? "203.0.113.50" : "203.0.113.10";
    const touched = guide.touched.filter((k) => same || ["server_id", "prod_host", "bc_ip", "ssh_port"].includes(k));
    return { values, touched };
  }, [doc.content, guide]);
}

const STEP = /^## (Step \d+\.?\s*.*)$/;
export function stepsOf(content: string): { title: string; id: string }[] {
  return content.split("\n").map((l) => STEP.exec(l)?.[1]).filter(Boolean).map((t) => ({ title: t as string, id: headingId(t) }));
}
const TS_LINK = /\(TROUBLESHOOTING_EXPORT\.md#([a-z_]+)\)/g;
export function relatedErrors(content: string): string[] {
  return [...new Set([...content.matchAll(TS_LINK)].map((m) => m[1]))];
}
function extractHeadings(content: string) {
  return content.split("\n").filter((line) => /^##\s/.test(line)).map((line) => line.replace(/^##\s+/, "")).slice(0, 14);
}

function useCurrentHeading(ids: string[]): string | null {
  const [cur, setCur] = React.useState<string | null>(ids[0] ?? null);
  React.useEffect(() => {
    if (!ids.length) return;
    const on = () => {
      let active = ids[0];
      for (const id of ids) {
        const el = document.getElementById(id);
        if (el && el.getBoundingClientRect().top < 140) active = id;
      }
      setCur(active);
    };
    on();
    window.addEventListener("scroll", on, { passive: true });
    return () => window.removeEventListener("scroll", on);
  }, [ids.join("|")]); // eslint-disable-line react-hooks/exhaustive-deps
  return cur;
}

function PrevNext({ doc }: { doc: DocPage }) {
  const order = groups.flatMap((g) => docs.filter((d) => d.group === g));
  const i = order.findIndex((d) => d.slug === doc.slug);
  const prev = order[i - 1], next = order[i + 1];
  return (
    <nav className="prev-next" aria-label="Previous and next page">
      {prev ? <AppLink href={docHref(prev.slug)} className="pn pn-prev"><small><ArrowLeft /> Previous</small><strong>{prev.title}</strong></AppLink> : <span />}
      {next ? <AppLink href={docHref(next.slug)} className="pn pn-next"><small>Next <ArrowRight /></small><strong>{next.title}</strong></AppLink> : <span />}
    </nav>
  );
}

function ContextPanel({ doc, steps, current, vars }: { doc: DocPage; steps: { title: string; id: string }[]; current: string | null; vars: Vars }) {
  const guide = useGuide();
  const p = providerOf(doc.content);
  const v = vars.values;
  const related = relatedErrors(doc.content);
  const label = PROVIDERS.find((x) => x.id === (p === "postgresql" && guide.inputs.provider === "postgresql-standalone" ? guide.inputs.provider : p ?? guide.inputs.provider))?.label;
  const doneKey = (id: string) => `doc:${doc.slug}:${id}`;
  return (
    <aside className="context" aria-label="Your deployment">
      {p && (
        <section className="context-card">
          <h2>Your deployment</h2>
          <dl>
            <dt>Provider</dt><dd>{label}</dd>
            <dt>Production host</dt><dd>{guide.inputs.prod_host || <em>not set</em>}</dd>
            <dt>Source id</dt><dd>{v.source_id}{vars.touched.includes("source_id") ? "" : " (example)"}</dd>
            <dt>Units</dt><dd><code>{v.unit_timer}</code></dd>
          </dl>
          <AppLink className="text-button" href="#/guide">Change in the setup guide</AppLink>
        </section>
      )}
      {steps.length > 0 && (
        <section className="context-card" aria-label="Steps">
          <h2>Steps</h2>
          <ol className="step-list">
            {steps.map((s) => (
              <li key={s.id} className={s.id === current ? "current" : ""}>
                <button className={`tick ${guide.done[doneKey(s.id)] ? "on" : ""}`} aria-pressed={!!guide.done[doneKey(s.id)]} aria-label={`Mark done: ${s.title}`} onClick={() => set((g) => ({ ...g, done: { ...g.done, [doneKey(s.id)]: !g.done[doneKey(s.id)] } }))}>{guide.done[doneKey(s.id)] && <Check />}</button>
                <AppLink href={docHref(doc.slug, s.id)} aria-current={s.id === current ? "step" : undefined}>{s.title.replace(/^Step \d+\.?\s*/, "")}</AppLink>
              </li>
            ))}
          </ol>
        </section>
      )}
      {steps.length === 0 && (
        <section className="context-card"><h2>On this page</h2><nav>{extractHeadings(doc.content).map((h) => <AppLink key={h} href={docHref(doc.slug, headingId(h))}>{h}</AppLink>)}</nav></section>
      )}
      {related.length > 0 && (
        <section className="context-card" aria-label="Related troubleshooting">
          <h2>If it fails</h2>
          <ul className="related">{related.map((c) => <li key={c}><AppLink href={docHref("troubleshooting-export", c)}><code>{c}</code></AppLink></li>)}</ul>
        </section>
      )}
    </aside>
  );
}

function TroubleshootingFilter({ content, children }: { content: string; children: (c: string) => React.ReactNode }) {
  const [q, setQ] = React.useState("");
  const shown = React.useMemo(() => {
    const query = q.trim().toLowerCase();
    if (!query) return content;
    const parts = content.split(/\n(?=### )/);
    const head = parts[0].split(/\n(?=## )/)[0];
    const keep = parts.slice(1).filter((s) => s.toLowerCase().includes(query)).map((s) => s.replace(/\n## [^\n]*\n?$/, ""));
    return keep.length ? `${head}\n\n${keep.join("\n")}` : `${head}\n\n**No entry matches “${q}”.** Try the code from the log line, or a word of the message.`;
  }, [content, q]);
  return (
    <>
      <div className="ts-filter"><label>Search errors<input type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="paste an error message or a code, e.g. Invalid cross-device link" /></label></div>
      {children(shown)}
    </>
  );
}

export function DocArticle({ doc }: { doc: DocPage }) {
  const vars = useVars(doc);
  const steps = React.useMemo(() => stepsOf(doc.content), [doc.content]);
  const current = useCurrentHeading(steps.map((s) => s.id));
  const guide = useGuide();
  const doneCount = steps.filter((s) => guide.done[`doc:${doc.slug}:${s.id}`]).length;
  const idx = steps.findIndex((s) => s.id === current);
  const h1 = /^# (.+)$/m.exec(doc.content.replace(/^<!--[\s\S]*?-->\n?/, ""))?.[1] ?? doc.title;
  const rest = doc.content.replace(/^# .+\n/m, "");
  const body = (c: string) => <Markdown content={c} slug={doc.slug} vars={vars} />;
  return (
    <main id="content" className="doc-layout">
      <article className="markdown">
        {steps.length > 0 && (
          <div className="tutorial-progress" role="status" aria-live="polite">
            <span>Step {Math.max(idx, 0) + 1} of {steps.length}: {steps[Math.max(idx, 0)].title.replace(/^Step \d+\.?\s*/, "")}</span>
            <i aria-hidden><b style={{ width: `${(doneCount / steps.length) * 100}%` }} /></i>
            <small>{doneCount} done</small>
          </div>
        )}
        <div className="doc-kicker"><span>{doc.group}</span><span>Maintained with the repository</span></div>
        <h1 className="doc-title">{h1}</h1>
        {providerOf(doc.content) && <p className="values-legend"><mark className="ph ph-e">Highlighted</mark> values are examples until you set yours in the <AppLink href="#/guide">setup guide</AppLink>; <mark className="ph ph-u">yours</mark> appear like this.</p>}
        {doc.slug === "troubleshooting-export" ? <TroubleshootingFilter content={rest}>{body}</TroubleshootingFilter> : body(rest)}
        <PrevNext doc={doc} />
        <div className="doc-footer"><p>Found an issue in this guide?</p><a href={`https://github.com/aliysefian/backup-center/edit/main/docs/${doc.file}`} target="_blank" rel="noreferrer"><Github /> Edit on GitHub</a></div>
      </article>
      <ContextPanel doc={doc} steps={steps} current={current} vars={vars} />
    </main>
  );
}
