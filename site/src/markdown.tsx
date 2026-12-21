import * as React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import yaml from "highlight.js/lib/languages/yaml";
import json from "highlight.js/lib/languages/json";
import ini from "highlight.js/lib/languages/ini";
import { Check, Clipboard } from "lucide-react";
import { Mermaid } from "./Mermaid";
import { headingId } from "./content";
import { AppLink, docHref } from "./navigation";
import { CapacityCalculator } from "./Capacity";

hljs.registerLanguage("bash", bash);
hljs.registerLanguage("sh", bash);
hljs.registerLanguage("yaml", yaml);
hljs.registerLanguage("json", json);
hljs.registerLanguage("ini", ini);

/** Values the reader can set in the setup guide appear in the docs as {{key}}. In code they are marked so they can be highlighted; in prose they are plain text.
 *  Marker: U+E000 (u|e) key U+E001 value U+E002  (u = the reader's own value, e = the documentation's example). */
const OPEN = "\uE000", MID = "\uE001", CLOSE = "\uE002";
const PH = /\{\{([a-z_]+)\}\}/g;

export interface Vars { values: Record<string, string>; touched: string[] }

export function prepare(content: string, vars: Vars): string {
  const mark = (k: string) => (k in vars.values ? `${OPEN}${vars.touched.includes(k) ? "u" : "e"}${k}${MID}${vars.values[k]}${CLOSE}` : null);
  const plain = (k: string) => (k in vars.values ? vars.values[k] : null);
  let inFence = false;
  return content.split("\n").map((ln) => {
    if (/^```/.test(ln)) { inFence = !inFence; return ln.replace(PH, (m, k) => mark(k) ?? m); }
    if (inFence) return ln.replace(PH, (m, k) => mark(k) ?? m);
    // outside fences: inline code keeps markers (highlighted), prose gets the plain value
    return ln.split(/(`[^`]*`)/).map((part) => (part.startsWith("`") ? part.replace(PH, (m, k) => mark(k) ?? m) : part.replace(PH, (m, k) => plain(k) ?? m))).join("");
  }).join("\n");
}

export const stripMarkers = (s: string) => s.replace(new RegExp(`${OPEN}[ue][a-z_]+${MID}([\\s\\S]*?)${CLOSE}`, "g"), "$1");
const toMarks = (html: string) => html.replace(new RegExp(`${OPEN}([ue])([a-z_]+)${MID}([\\s\\S]*?)${CLOSE}`, "g"), (_m, t, k, v) => `<mark class="ph ph-${t}" title="${k}${t === "u" ? " (your value)" : " (example: set it in the setup guide)"}">${v}</mark>`);

export type Ctx = "PRODUCTION SERVER" | "BACKUP CENTER SERVER" | "BACKUP CENTER UI" | "ADMIN WORKSTATION" | "INSIDE CONTAINER";
const CTX_CLASS: Record<string, string> = { "PRODUCTION SERVER": "prod", "BACKUP CENTER SERVER": "bcs", "BACKUP CENTER UI": "ui", "ADMIN WORKSTATION": "admin", "INSIDE CONTAINER": "box" };

export function parseMeta(meta: string | undefined): { ctx?: string; file?: string; output: boolean } {
  const m = /^\[([A-Z ]+)(?::\s*(.*))?\]/.exec((meta ?? "").trim());
  return { ctx: m?.[1], file: m?.[2]?.trim(), output: /\boutput\b/.test(meta ?? "") };
}

export function CopyButton({ value, label = "Copy" }: { value: string; label?: string }) {
  const [copied, setCopied] = React.useState(false);
  const copy = async () => {
    try { await navigator.clipboard.writeText(value); setCopied(true); window.setTimeout(() => setCopied(false), 1600); } catch { /* clipboard unavailable */ }
  };
  return <button className="copy-button" onClick={copy} aria-label={`${label} to clipboard`}>{copied ? <Check /> : <Clipboard />}{copied ? "Copied" : label}</button>;
}

export function CodeBlock({ lang, meta, code }: { lang: string; meta?: string; code: string }) {
  const { ctx, file, output } = parseMeta(meta);
  const text = code.replace(/\n$/, "");
  const html = React.useMemo(() => {
    if (output || !hljs.getLanguage(lang)) return toMarks(text.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;"));
    return toMarks(hljs.highlight(text, { language: lang, ignoreIllegals: true }).value);
  }, [text, lang, output]);
  const cls = output ? "output" : ctx ? CTX_CLASS[ctx] ?? "" : "";
  return (
    <figure className={`codeblock ${cls}`} data-context={ctx ?? (output ? "output" : "")}>
      <figcaption className="codeblock-bar">
        {output ? <span className="ctx ctx-output">Expected output</span> : ctx ? <span className={`ctx ctx-${CTX_CLASS[ctx] ?? "x"}`}>{ctx}</span> : <span className="ctx ctx-x">{lang || "text"}</span>}
        {file && <code className="codeblock-file">{file}</code>}
        {!output && <CopyButton value={stripMarkers(text)} />}
      </figcaption>
      <pre tabIndex={0}><code className={lang ? `hljs language-${lang}` : "hljs"} dangerouslySetInnerHTML={{ __html: html }} /></pre>
    </figure>
  );
}

function InlineCode({ children }: { children?: React.ReactNode }) {
  const s = String(children ?? "");
  if (!s.includes(OPEN)) return <code>{s}</code>;
  return <code dangerouslySetInnerHTML={{ __html: toMarks(s.replace(/&/g, "&amp;").replace(/</g, "&lt;")) }} />;
}

export function rewriteLink(href: string | undefined, currentSlug: string): string | undefined {
  if (!href) return href;
  if (href.startsWith("http")) return href;
  if (href.startsWith("#")) return docHref(currentSlug, href.slice(1));
  const [filename, anchor] = href.split("#");
  const slug = filename.replace(/^.*\//, "").replace(/\.md$/i, "").toLowerCase().replace(/_/g, "-");
  return docHref(slug || currentSlug, anchor);
}

export function Markdown({ content, slug, vars }: { content: string; slug: string; vars: Vars }) {
  const text = React.useMemo(() => prepare(content.replace(/^<!--[\s\S]*?-->\n?/, ""), vars), [content, vars]);
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{
        h1: ({ children }) => <h1>{children}</h1>,
        h2: ({ children }) => <h2 id={headingId(children)}>{children}</h2>,
        h3: ({ children }) => <h3 id={headingId(children)}>{children}</h3>,
        a: ({ href, children }) => {
          const resolved = rewriteLink(href, slug);
          return resolved?.startsWith("#") ? <AppLink href={resolved}>{children}</AppLink> : <a href={resolved}>{children}</a>;
        },
        code: ({ className, children }) => (className ? <code className={className}>{children}</code> : <InlineCode>{children}</InlineCode>),
        pre: ({ node, children }) => {
          const codeEl = (node?.children?.[0] ?? {}) as { properties?: { className?: string[] }; data?: { meta?: string }; children?: { value?: string }[] };
          const lang = (codeEl.properties?.className ?? []).find((c) => c.startsWith("language-"))?.slice(9) ?? "";
          const body = String(codeEl.children?.[0]?.value ?? "");
          if (lang === "mermaid") return <Mermaid source={body.replace(/\n$/, "")} />;
          if (lang === "component") return <ComponentBlock name={(codeEl.data?.meta ?? "").trim()} />;
          if (!codeEl.children) return <pre>{children}</pre>;
          return <CodeBlock lang={lang} meta={codeEl.data?.meta} code={body} />;
        },
        table: ({ children }) => <div className="table-wrap"><table>{children}</table></div>,
      }}
    >{text}</ReactMarkdown>
  );
}

function ComponentBlock({ name }: { name: string }) {
  if (name === "capacity") return <CapacityCalculator />;
  return <p className="guide-note">Unknown component “{name}”.</p>;
}
