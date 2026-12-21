import * as React from "react";
import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronRight,
  Clipboard,
  Database,
  Github,
  HardDrive,
  Menu,
  Moon,
  PlayCircle,
  Search,
  Server,
  ShieldCheck,
  Sun,
  Terminal,
  X,
} from "lucide-react";
import { docs, groups } from "./content";
import { AppLink, docHref, useRoute } from "./navigation";
import { ProductTour } from "./ProductTour";
import { SetupGuide } from "./SetupGuide";
import { DocArticle } from "./DocView";

function Brand() {
  return (
    <AppLink className="brand" href="#/" aria-label="Backup Center documentation home">
      <span className="brand-mark"><Database aria-hidden /></span>
      <span><strong>Backup Center</strong><small>Documentation</small></span>
    </AppLink>
  );
}

function Sidebar({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <>
      <button className={`scrim ${open ? "visible" : ""}`} aria-label="Close navigation" onClick={onClose} />
      <aside className={`sidebar ${open ? "open" : ""}`}>
        <div className="sidebar-head"><Brand /><button className="icon-button sidebar-close" onClick={onClose} aria-label="Close navigation"><X /></button></div>
        <nav aria-label="Documentation">
          <AppLink className="overview-link" href="#/" onClick={onClose}><BookOpen /> Overview</AppLink>
          <AppLink className="tour-link" href="#/tour" onClick={onClose}><PlayCircle /> Product tour</AppLink>
          <AppLink className="tour-link" href="#/guide" onClick={onClose}><PlayCircle /> Interactive setup guide</AppLink>
          {groups.map((group) => (
            <section className="nav-group" key={group}>
              <h2>{group}</h2>
              {docs.filter((doc) => doc.group === group).map((doc) => (
                <AppLink key={doc.slug} href={docHref(doc.slug)} onClick={onClose}>{doc.title}</AppLink>
              ))}
            </section>
          ))}
        </nav>
        <a className="github-link" href="https://github.com/aliysefian/backup-center" target="_blank" rel="noreferrer"><Github /> View on GitHub</a>
      </aside>
    </>
  );
}

function SearchBox({ onNavigate }: { onNavigate: () => void }) {
  const [query, setQuery] = React.useState("");
  const [focused, setFocused] = React.useState(false);
  const results = query.trim().length > 1
    ? docs.filter((doc) => `${doc.title} ${doc.summary} ${doc.content}`.toLowerCase().includes(query.toLowerCase())).slice(0, 7)
    : [];

  return (
    <div className="search-wrap">
      <Search aria-hidden />
      <input value={query} onChange={(event) => setQuery(event.target.value)} onFocus={() => setFocused(true)} onBlur={() => window.setTimeout(() => setFocused(false), 120)} placeholder="Search documentation" aria-label="Search documentation" />
      {focused && query.length > 1 && (
        <div className="search-results">
          {results.length ? results.map((doc) => (
            <AppLink key={doc.slug} href={docHref(doc.slug)} onClick={() => { setQuery(""); onNavigate(); }}>
              <span><strong>{doc.title}</strong><small>{doc.summary}</small></span><ChevronRight />
            </AppLink>
          )) : <p>No matching documents</p>}
        </div>
      )}
    </div>
  );
}

function ThemeButton() {
  const [theme, setTheme] = React.useState(() => document.documentElement.dataset.theme || "light");
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("bc-docs-theme", next);
    setTheme(next);
  };
  return <button className="icon-button" onClick={toggle} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`} title="Toggle theme">{theme === "dark" ? <Sun /> : <Moon />}</button>;
}

function CopyButton({ value }: { value: string }) {
  const [copied, setCopied] = React.useState(false);
  const copy = async () => {
    await navigator.clipboard.writeText(value);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1600);
  };
  return <button className="copy-button" onClick={copy} aria-label="Copy command">{copied ? <Check /> : <Clipboard />}{copied ? "Copied" : "Copy"}</button>;
}

const quickStart = `cp .env.example .env
./infrastructure/scripts/init-storage.sh
docker compose up -d --build`;

function SystemMap() {
  const items = [
    { name: "Web UI + API", icon: Server, detail: "Operators manage sources, jobs, snapshots, integrity, and recovery through one authenticated control plane.", tone: "blue" },
    { name: "Durable worker", icon: Terminal, detail: "Leased jobs survive restarts while SSH, pg_dump, rsync, and restic run outside the request path.", tone: "amber" },
    { name: "Verified storage", icon: HardDrive, detail: "Signed manifests, checksums, quarantine, and atomic publication keep incomplete data out of verified snapshots.", tone: "green" },
    { name: "Restore proof", icon: ShieldCheck, detail: "Isolated PostgreSQL restore tests and application checks show whether a backup can actually be used.", tone: "red" },
  ];
  const [active, setActive] = React.useState(0);
  return (
    <div className="system-map">
      <div className="map-controls" role="tablist" aria-label="System components">
        {items.map((item, index) => <button key={item.name} role="tab" aria-selected={active === index} onClick={() => setActive(index)} className={active === index ? "active" : ""}><span className={`map-icon ${item.tone}`}><item.icon /></span><span>{item.name}</span><ChevronRight /></button>)}
      </div>
      <div className="map-detail" role="tabpanel">
        <span className={`map-detail-icon ${items[active].tone}`}>{React.createElement(items[active].icon)}</span>
        <p className="eyebrow">How it fits together</p>
        <h3>{items[active].name}</h3>
        <p>{items[active].detail}</p>
        <AppLink href={docHref(active < 2 ? "architecture" : active === 2 ? "integrity-verification" : "restore-guide")}>Read the details <ArrowRight /></AppLink>
      </div>
    </div>
  );
}

function Home() {
  return (
    <main id="content" className="home">
      <section className="intro-band">
        <div className="intro-copy">
          <p className="eyebrow">Self-hosted backup and disaster recovery</p>
          <h1>Know your backups can be restored.</h1>
          <p>Backup Center pulls PostgreSQL databases and file trees over SSH, verifies each snapshot at multiple levels, and keeps recovery understandable under pressure.</p>
          <div className="intro-actions"><AppLink className="primary-button" href="#/tour">Explore the interface <ArrowRight /></AppLink><AppLink className="text-button" href="#/guide">Interactive setup guide</AppLink><AppLink className="text-button" href={docHref("installation")}>Installation guide</AppLink></div>
        </div>
        <div className="terminal-window" aria-label="Quick start commands">
          <div className="terminal-bar"><span /><span /><span /><strong>Quick start</strong><CopyButton value={quickStart} /></div>
          <pre><code><i>$</i> cp .env.example .env{"\n"}<i>$</i> ./infrastructure/scripts/init-storage.sh{"\n"}<i>$</i> docker compose up -d --build</code></pre>
          <div className="terminal-status"><span><Check /> Storage initialized</span><span><Check /> Services healthy</span><span><Check /> Admin ready</span></div>
        </div>
      </section>

      <section className="signal-row" aria-label="Core guarantees">
        <div><strong>Pull based</strong><span>No agent or backup credentials on production hosts</span></div>
        <div><strong>Verified</strong><span>Checksums, archive inspection, and real restore tests</span></div>
        <div><strong>Recoverable</strong><span>Standard tools and signed manifests work without the app</span></div>
      </section>

      <section className="content-section">
        <div className="section-heading"><div><p className="eyebrow">System map</p><h2>One path from source to proof</h2></div><p>Select a component to see the responsibility it owns.</p></div>
        <SystemMap />
      </section>

      <section className="content-section">
        <div className="section-heading"><div><p className="eyebrow">Documentation</p><h2>Start with the job in front of you</h2></div></div>
        <div className="doc-grid">
          {[
            ["start-choose-architecture", "Choose", "Standard SSH or Read-only Backup Export: which one fits."],
            ["tutorial-gitlab-read-only", "GitLab", "Two servers to a verified, scheduled GitLab backup."],
            ["tutorial-postgresql-read-only", "PostgreSQL", "Role, dumps, schedule, import and restore verification."],
            ["troubleshooting-export", "Troubleshoot", "Every error by stage: meaning, diagnosis, safe fix."],
          ].map(([slug, title, summary], index) => <AppLink href={docHref(slug)} key={slug}><span>0{index + 1}</span><h3>{title}</h3><p>{summary}</p><strong>Open guide <ArrowRight /></strong></AppLink>)}
        </div>
      </section>
    </main>
  );
}

export function App() {
  const route = useRoute();
  const [navOpen, setNavOpen] = React.useState(false);
  const doc = route.kind === "doc" ? docs.find((item) => item.slug === route.slug) : undefined;
  React.useEffect(() => {
    document.title = route.kind === "tour" ? "Product Tour | Backup Center" : route.kind === "guide" ? "Interactive setup guide | Backup Center" : doc ? `${doc.title} | Backup Center` : "Backup Center Documentation";
  }, [doc, route.kind]);

  return (
    <div className="app-shell">
      <a className="skip-link" href="#content">Skip to content</a>
      <Sidebar open={navOpen} onClose={() => setNavOpen(false)} />
      <div className="page-shell">
        <header className="topbar">
          <button className="icon-button menu-button" onClick={() => setNavOpen(true)} aria-label="Open navigation"><Menu /></button>
          <div className="mobile-brand"><Brand /></div>
          <SearchBox onNavigate={() => setNavOpen(false)} />
          <ThemeButton />
          <a className="github-button" href="https://github.com/aliysefian/backup-center" target="_blank" rel="noreferrer"><Github /><span>GitHub</span></a>
        </header>
        {route.kind === "home" ? <Home /> : route.kind === "tour" ? <ProductTour /> : route.kind === "guide" ? <SetupGuide /> : doc ? <DocArticle doc={doc} /> : <main id="content" className="not-found"><h1>Document not found</h1><AppLink href="#/">Return to documentation</AppLink></main>}
      </div>
    </div>
  );
}
