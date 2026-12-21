import * as React from "react";
import { capacity, fmtGb, type CapacityInputs } from "./capacity";

const NUM = (v: string, fallback = 0) => (Number.isFinite(Number(v)) && v !== "" ? Number(v) : fallback);

export function CapacityCalculator() {
  const [i, setI] = React.useState<CapacityInputs>({ provider: "gitlab", sizeGb: 20, perDay: 1, keepLast: 3, minAgeHours: 72, centralDaily: 7, centralWeekly: 4, centralMonthly: 6, centralYearly: 1, offsite: true, offsiteCopies: 14 });
  const r = capacity(i);
  const num = (k: keyof CapacityInputs, label: string, hint?: string) => (
    <label className="guide-field" key={k}><span>{label}</span><input type="number" min={0} step="any" value={String(i[k])} onChange={(e) => setI({ ...i, [k]: NUM(e.target.value) })} />{hint && <small>{hint}</small>}</label>
  );
  return (
    <section className="calculator" aria-label="Storage capacity calculator" data-testid="capacity">
      <div className="guide-grid">
        <label className="guide-field"><span>Provider</span><select value={i.provider} onChange={(e) => setI({ ...i, provider: e.target.value as CapacityInputs["provider"] })}><option value="gitlab">GitLab</option><option value="postgresql">PostgreSQL</option><option value="files">Files</option></select></label>
        {num("sizeGb", "Size of one export (GB)", "your largest recent one")}
        {num("perDay", "Exports per day")}
        {num("keepLast", "keep_last_successful")}
        {num("minAgeHours", "minimum_age_hours")}
      </div>
      <div className="guide-grid">
        {num("centralDaily", "Backup Center: daily kept")}{num("centralWeekly", "weekly")}{num("centralMonthly", "monthly")}{num("centralYearly", "yearly")}
        <label className="guide-field"><span>Offsite copy</span><select value={i.offsite ? "yes" : "no"} onChange={(e) => setI({ ...i, offsite: e.target.value === "yes" })}><option value="yes">yes</option><option value="no">no</option></select></label>
        {i.offsite && num("offsiteCopies", "Snapshots kept offsite")}
      </div>
      <table>
        <thead><tr><th>Where</th><th>Estimate</th><th>How</th></tr></thead>
        <tbody>
          <tr><td>Production server, steady</td><td data-testid="steady"><strong>{fmtGb(r.serverSteady)}</strong></td><td>{r.keptOnServer} export(s) kept × {fmtGb(i.sizeGb)}</td></tr>
          <tr><td>Production server, peak during a run</td><td data-testid="peak"><strong>{fmtGb(r.serverPeak)}</strong></td><td>kept + one being built in staging{i.provider === "gitlab" ? " + GitLab's native archive in the container" : ""}</td></tr>
          <tr><td>Backup Center storage (worst case)</td><td data-testid="central"><strong>{fmtGb(r.centralWorstCase)}</strong></td><td>{i.centralDaily + i.centralWeekly + i.centralMonthly + i.centralYearly} snapshots, no deduplication</td></tr>
          <tr><td>Offsite (S3)</td><td data-testid="offsite"><strong>{fmtGb(r.offsiteWorstCase)}</strong></td><td>{i.offsite ? `${i.offsiteCopies} snapshots, no deduplication` : "not used"}</td></tr>
        </tbody>
      </table>
      <details><summary>Assumptions</summary><ul>{r.assumptions.map((a) => <li key={a}>{a}</li>)}</ul></details>
    </section>
  );
}
