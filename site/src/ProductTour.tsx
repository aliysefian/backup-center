import * as React from "react";
import { ArrowLeft, ArrowRight, Database, Expand, LayoutDashboard, LifeBuoy, ListChecks, Server, ShieldCheck, X } from "lucide-react";
import { AppLink, docHref } from "./navigation";

type Region = [number, number, number, number];
type Point = { label: string; detail: string; desktop: Region; mobile: Region };
type Screen = { id: string; name: string; title: string; guide: string; icon: typeof Server; points: Point[] };

const screens: Screen[] = [
  { id: "overview", name: "Overview", title: "Check protection", guide: "operations-runbook", icon: LayoutDashboard, points: [
    { label: "Protection summary", detail: "Start with protected sources and the age of the last verified backup. A recent backup alone does not mean a restore has been proven.", desktop: [18, 15, 81, 12], mobile: [3, 20, 94, 23] },
    { label: "Source status", detail: "Each source shows its protection status, restore test result, next run, and connection health. Follow an unproven or at-risk source before the next backup window.", desktop: [18, 28, 81, 13], mobile: [3, 44, 94, 15] },
    { label: "Storage capacity", detail: "Check free space before running jobs or exporting a recovery. A missing mount or low capacity can block publication.", desktop: [59, 43, 39, 18], mobile: [3, 71, 94, 17] },
  ] },
  { id: "sources", name: "Sources", title: "Find a source", guide: "ssh-setup", icon: Server, points: [
    { label: "Add a server", detail: "An admin starts here to define a production server and its backup scope. The next screen walks through the actual setup form.", desktop: [89, 7, 10, 6], mobile: [3, 14, 32, 5] },
    { label: "Review connection", detail: "Connection health, schedule, last backup, and stored credentials are visible per source. Test SSH trust before enabling the first scheduled run.", desktop: [18, 20, 81, 10], mobile: [3, 20, 94, 16] },
  ] },
  { id: "configure", name: "Add source", title: "Configure the backup", guide: "backup-configuration", icon: Database, points: [
    { label: "Six setup stages", detail: "The wizard progresses from server connection to databases, directories, schedule, storage and verification, then a review and connection test.", desktop: [23, 15, 66, 5], mobile: [3, 15, 92, 11] },
    { label: "SSH connection", detail: "Enter a stable source ID, host and user. Use a private key for a dedicated read-only backup account; the server needs no agent.", desktop: [24, 26, 69, 46], mobile: [3, 27, 94, 52] },
    { label: "Key and host trust", detail: "Paste the private key, then compare the server's discovered host-key fingerprint with a trusted source before accepting it. Host-key checking is always enforced.", desktop: [24, 60, 69, 38], mobile: [3, 80, 94, 18] },
  ] },
  { id: "jobs", name: "Backup job", title: "Follow the backup", guide: "architecture", icon: ListChecks, points: [
    { label: "Run stages", detail: "The timeline separates transfer, verification and restore testing. Check which stages ran; a skipped stage does not count as passed.", desktop: [18, 20, 80, 28], mobile: [3, 26, 94, 38] },
    { label: "Progress and duration", detail: "Transferred bytes, elapsed time and per-stage durations tell you where a run is spending time, including slow restore tests.", desktop: [18, 51, 80, 12], mobile: [3, 65, 94, 20] },
    { label: "Job log", detail: "Inspect the log when a job warns or fails. This completed run shows publication after the restore test.", desktop: [18, 65, 80, 32], mobile: [3, 87, 94, 12] },
  ] },
  { id: "integrity", name: "Integrity", title: "Read the evidence", guide: "integrity-verification", icon: ShieldCheck, points: [
    { label: "Verification levels", detail: "Transfer, SHA-256, archive, database restore and application checks prove different things. The legend distinguishes not tested from passed.", desktop: [18, 16, 80, 31], mobile: [3, 5, 94, 56] },
    { label: "Resource matrix", detail: "Read results per database or directory. An N/A means a check cannot apply; not tested means there is no evidence for that check.", desktop: [18, 49, 80, 28], mobile: [3, 62, 94, 33] },
  ] },
  { id: "recovery", name: "Recovery", title: "Prepare a recovery", guide: "restore-guide", icon: LifeBuoy, points: [
    { label: "Choose a source", detail: "Select the server whose snapshot you need. The wizard then asks for the snapshot and which databases or directories to include.", desktop: [19, 27, 78, 9], mobile: [3, 33, 94, 9] },
    { label: "Validate before export", detail: "The next steps check the selection, space and integrity before starting an export or isolated restore test. The tool does not write into production.", desktop: [18, 16, 80, 10], mobile: [3, 22, 80, 11] },
    { label: "Follow the request", detail: "Once started, the request appears below the wizard and links to a job where you can follow progress and inspect the result.", desktop: [18, 58, 80, 26], mobile: [3, 64, 94, 24] },
  ] },
];

function regionStyle(point: Point): React.CSSProperties {
  const [x, y, w, h] = point.desktop;
  const [mx, my, mw, mh] = point.mobile;
  return { "--x": `${x}%`, "--y": `${y}%`, "--w": `${w}%`, "--h": `${h}%`, "--mx": `${mx}%`, "--my": `${my}%`, "--mw": `${mw}%`, "--mh": `${mh}%` } as React.CSSProperties;
}

export function ProductTour() {
  const [step, setStep] = React.useState(0);
  const [focus, setFocus] = React.useState(0);
  const [zoom, setZoom] = React.useState(false);
  const current = screens[step];
  const selectStep = (index: number) => { setStep(index); setFocus(0); };

  React.useEffect(() => {
    if (!zoom) return;
    const closeOnEscape = (event: KeyboardEvent) => { if (event.key === "Escape") setZoom(false); };
    window.addEventListener("keydown", closeOnEscape);
    return () => window.removeEventListener("keydown", closeOnEscape);
  }, [zoom]);

  const image = (large: boolean) => (
    <div className={`tour-image ${large ? "large" : ""}`}>
      <picture>
        <source media="(max-width: 700px)" srcSet={`${import.meta.env.BASE_URL}tour/${current.id}-mobile.png`} />
        <img src={`${import.meta.env.BASE_URL}tour/${current.id}-desktop.png`} alt={`Backup Center ${current.name} interface with sample data`} width="1280" height="800" />
      </picture>
      {current.points.map((point, index) => (
        <button key={point.label} className={`tour-hotspot ${focus === index ? "selected" : ""}`} style={regionStyle(point)} onClick={() => setFocus(index)} aria-label={`Explore ${point.label}`} aria-pressed={focus === index} title={point.label}>
          <span>{index + 1}</span>
        </button>
      ))}
    </div>
  );

  return (
    <main id="content" className="tour-page">
      <header className="tour-heading"><div><p className="eyebrow">Interactive walkthrough</p><h1>Explore Backup Center</h1><p>Follow a backup from setup to recovery using actual application screens.</p></div><span className="tour-counter">{String(step + 1).padStart(2, "0")} / {String(screens.length).padStart(2, "0")}</span></header>
      <nav className="tour-steps" aria-label="Walkthrough steps">{screens.map((screen, index) => <button key={screen.id} className={index === step ? "active" : ""} onClick={() => selectStep(index)} aria-current={index === step ? "step" : undefined}><screen.icon /><span>{screen.name}</span></button>)}</nav>
      <div className="tour-workspace">
        <section className="tour-stage" aria-label={`${current.name} screenshot`}><div className="tour-stage-toolbar"><span>Backup Center / {current.name}</span><button onClick={() => setZoom(true)} aria-label="Expand screenshot" title="Expand screenshot"><Expand /></button></div>{image(false)}</section>
        <aside className="tour-guide" aria-live="polite">
          <span className="tour-step-label">Step {step + 1} of {screens.length}</span><h2>{current.title}</h2>
          <div className="tour-points" aria-label="Explore this screen">{current.points.map((point, index) => <button key={point.label} className={index === focus ? "active" : ""} onClick={() => setFocus(index)} aria-pressed={index === focus}><span>{index + 1}</span>{point.label}</button>)}</div>
          <div className="tour-explanation" key={`${step}-${focus}`}><h3>{current.points[focus].label}</h3><p>{current.points[focus].detail}</p></div>
          <AppLink className="tour-guide-link" href={docHref(current.guide)}>Read the full guide <ArrowRight /></AppLink>
          <div className="tour-guide-actions"><button onClick={() => selectStep(step - 1)} disabled={step === 0} aria-label="Previous screen" title="Previous screen"><ArrowLeft /></button><button onClick={() => selectStep(step + 1)} disabled={step === screens.length - 1}>Next screen <ArrowRight /></button></div>
        </aside>
      </div>
      {zoom && <div className="tour-lightbox" role="presentation" onClick={() => setZoom(false)}><div className="tour-lightbox-content" role="dialog" aria-modal="true" aria-label={`${current.name} screenshot`} onClick={(event) => event.stopPropagation()}><button className="tour-close" onClick={() => setZoom(false)} aria-label="Close expanded screenshot" title="Close"><X /></button>{image(true)}</div></div>}
    </main>
  );
}
