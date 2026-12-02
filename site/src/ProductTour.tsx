import * as React from "react";
import {
  Activity,
  ArrowLeft,
  ArrowRight,
  Camera,
  Check,
  CircleAlert,
  Database,
  HardDrive,
  LayoutDashboard,
  LifeBuoy,
  ListChecks,
  Play,
  Server,
  ShieldCheck,
} from "lucide-react";
import { AppLink, docHref } from "./navigation";

const steps = [
  { id: "overview", label: "Overview", icon: LayoutDashboard, title: "Start with protection status", detail: "The overview condenses freshness, restore proof, storage health, and active failures into the decisions an operator needs first.", doc: "operations-runbook" },
  { id: "sources", label: "Sources", icon: Server, title: "Define what must be protected", detail: "A source combines SSH trust, databases, directories, schedule, verification rules, and retention in one versioned configuration.", doc: "backup-configuration" },
  { id: "jobs", label: "Backup jobs", icon: ListChecks, title: "Follow every stage of a run", detail: "Live stages and logs distinguish transfer progress from verification, publication, and restore testing instead of hiding them behind one progress bar.", doc: "architecture" },
  { id: "integrity", label: "Integrity", icon: ShieldCheck, title: "See exactly what was proven", detail: "The matrix keeps passed, failed, warning, and not-tested states separate for every protected resource.", doc: "integrity-verification" },
  { id: "recovery", label: "Recovery", icon: LifeBuoy, title: "Recover through a deliberate workflow", detail: "Choose a source and snapshot, scope the data, validate space and integrity, then export or run an isolated restore test.", doc: "restore-guide" },
] as const;

type StepId = (typeof steps)[number]["id"];

function Status({ tone, children }: { tone: "good" | "warn" | "info"; children: React.ReactNode }) {
  return <span className={`demo-status ${tone}`}>{children}</span>;
}

function OverviewDemo() {
  return (
    <div className="demo-page">
      <div className="demo-page-head"><div><span className="demo-kicker">Operations</span><h3>Overview</h3></div><button className="demo-primary"><Play /> Run backup</button></div>
      <div className="demo-metrics">
        <div><span>Protection</span><strong>1 source</strong><Status tone="warn">Unproven</Status></div>
        <div><span>Latest snapshot</span><strong>42 min ago</strong><Status tone="good">Verified</Status></div>
        <div><span>Storage</span><strong>400 GB free</strong><Status tone="good">Healthy</Status></div>
      </div>
      <div className="demo-split">
        <section className="demo-panel tour-focus"><div className="demo-panel-head"><h4>Source protection</h4><span>Next run 03:00</span></div><div className="demo-source-row"><span className="demo-server-icon"><Server /></span><div><strong>Production 01</strong><small>1 database · 2 directories</small></div><Status tone="warn">Restore test due</Status></div></section>
        <section className="demo-panel"><div className="demo-panel-head"><h4>Recent activity</h4><span>Last 24 hours</span></div><div className="demo-activity"><Check /><span><strong>Snapshot verified</strong><small>Today, 02:18 · 1.5 GB</small></span></div><div className="demo-activity warning"><CircleAlert /><span><strong>Restore proof missing</strong><small>Run an isolated restore test</small></span></div></section>
      </div>
    </div>
  );
}

function SourcesDemo() {
  return (
    <div className="demo-page">
      <div className="demo-page-head"><div><span className="demo-kicker">Configuration</span><h3>Sources</h3></div><button className="demo-primary">Add source</button></div>
      <section className="demo-panel tour-focus">
        <div className="demo-table-head"><span>Source</span><span>Connection</span><span>Schedule</span><span>Protection</span></div>
        <div className="demo-table-row"><div><strong>Production 01</strong><small>prod.example.com</small></div><Status tone="good">SSH trusted</Status><span>Daily · 03:00</span><Status tone="warn">Unproven</Status></div>
        <div className="demo-table-row"><div><strong>Media archive</strong><small>media.example.com</small></div><Status tone="good">SSH trusted</Status><span>Daily · 01:30</span><Status tone="good">Protected</Status></div>
      </section>
      <div className="demo-config-strip"><span><Database /> PostgreSQL</span><span><HardDrive /> Directories</span><span><Activity /> Schedule</span><span><ShieldCheck /> Verification</span></div>
    </div>
  );
}

function JobsDemo() {
  const stages = ["Preflight", "Database backup", "File transfer", "Checksums", "Restore test", "Publish"];
  return (
    <div className="demo-page">
      <div className="demo-page-head"><div><span className="demo-kicker">Live execution</span><h3>Backup job</h3></div><Status tone="info">Running</Status></div>
      <div className="demo-job-progress"><span style={{ width: "68%" }} /></div>
      <div className="demo-stages tour-focus">{stages.map((stage, index) => <div className={index < 4 ? "done" : index === 4 ? "active" : ""} key={stage}><span>{index < 4 ? <Check /> : index + 1}</span><small>{stage}</small></div>)}</div>
      <section className="demo-console"><div><span>02:15:08</span> checksum verified for databases/appdb.dump</div><div><span>02:15:11</span> starting isolated PostgreSQL restore test</div><div className="live"><span>02:15:13</span> restoring schema and application checks...</div></section>
    </div>
  );
}

function IntegrityDemo() {
  const rows = [
    ["PostgreSQL · appdb", "Passed", "Passed", "Passed", "Passed"],
    ["Directory · media", "Passed", "Passed", "Passed", "N/A"],
    ["Directory · exports", "Passed", "Passed", "Warning", "N/A"],
  ];
  return (
    <div className="demo-page">
      <div className="demo-page-head"><div><span className="demo-kicker">Evidence</span><h3>Integrity matrix</h3></div><button className="demo-secondary">Verify again</button></div>
      <section className="demo-matrix tour-focus"><div className="demo-matrix-row header"><span>Resource</span><span>Transfer</span><span>Checksum</span><span>Archive</span><span>Restore</span></div>{rows.map((row) => <div className="demo-matrix-row" key={row[0]}>{row.map((cell, index) => <span key={cell + index} className={index && cell === "Passed" ? "matrix-pass" : index && cell === "Warning" ? "matrix-warn" : ""}>{index > 0 && cell === "Passed" && <Check />}{cell}</span>)}</div>)}</section>
    </div>
  );
}

function RecoveryDemo() {
  return (
    <div className="demo-page">
      <div className="demo-page-head"><div><span className="demo-kicker">Guided workflow</span><h3>Recovery center</h3></div><Status tone="good">Validation ready</Status></div>
      <div className="demo-recovery-steps">{["Source", "Snapshot", "Scope", "Mode", "Validate", "Execute"].map((label, index) => <span className={index < 4 ? "done" : index === 4 ? "active" : ""} key={label}><i>{index < 4 ? <Check /> : index + 1}</i>{label}</span>)}</div>
      <div className="demo-split recovery">
        <section className="demo-panel tour-focus"><span className="demo-kicker">Validation</span><h4>Ready to export</h4><ul><li><Check /> Manifest signature is valid</li><li><Check /> Selected files match checksums</li><li><Check /> 38 GB free space available</li></ul></section>
        <section className="demo-panel"><div className="demo-summary-row"><span>Snapshot</span><strong>Dec 2, 02:18</strong></div><div className="demo-summary-row"><span>Scope</span><strong>appdb + media</strong></div><div className="demo-summary-row"><span>Mode</span><strong>Verified export</strong></div><button className="demo-primary wide">Create recovery export</button></section>
      </div>
    </div>
  );
}

function DemoContent({ step }: { step: StepId }) {
  if (step === "sources") return <SourcesDemo />;
  if (step === "jobs") return <JobsDemo />;
  if (step === "integrity") return <IntegrityDemo />;
  if (step === "recovery") return <RecoveryDemo />;
  return <OverviewDemo />;
}

export function ProductTour() {
  const [active, setActive] = React.useState(0);
  const step = steps[active];
  return (
    <main id="content" className="tour-page">
      <header className="tour-heading"><div><p className="eyebrow">Interactive product tour</p><h1>See how Backup Center works</h1><p>Move through the operator workflow. The highlighted area is the part of the interface covered by each step.</p></div><div className="tour-progress" aria-label={`Step ${active + 1} of ${steps.length}`}><strong>{String(active + 1).padStart(2, "0")}</strong><span>/ {String(steps.length).padStart(2, "0")}</span></div></header>
      <div className="tour-workspace">
        <section className="product-demo" aria-label="Backup Center interface preview">
          <aside className="demo-sidebar"><div className="demo-brand"><Database /><span>Backup Center</span></div><nav>{steps.map((item, index) => <button className={index === active ? "active" : ""} onClick={() => setActive(index)} key={item.id}><item.icon />{item.label}</button>)}<button><Camera />Snapshots</button><button><HardDrive />Storage</button></nav><small>Demo interface</small></aside>
          <div className="demo-main"><div className="demo-topbar"><span>Production environment</span><div className="demo-avatar">AD</div></div><DemoContent step={step.id} /></div>
        </section>
        <aside className="tour-guide">
          <span className="tour-step-label">Step {active + 1}</span>
          <div className="tour-guide-icon"><step.icon /></div>
          <h2>{step.title}</h2>
          <p>{step.detail}</p>
          <AppLink href={docHref(step.doc)}>Open related guide <ArrowRight /></AppLink>
          <div className="tour-guide-actions"><button onClick={() => setActive(Math.max(0, active - 1))} disabled={active === 0} aria-label="Previous tour step"><ArrowLeft /></button><button className="next" onClick={() => setActive(Math.min(steps.length - 1, active + 1))} disabled={active === steps.length - 1}>Next part <ArrowRight /></button></div>
        </aside>
      </div>
    </main>
  );
}
