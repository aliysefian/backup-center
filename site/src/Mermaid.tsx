import { useEffect, useId, useState } from "react";

/** Renders a Mermaid diagram lazily (the library is only downloaded on pages that contain one); falls back to the source text. */
export function Mermaid({ source }: { source: string }) {
  const id = "mmd-" + useId().replace(/[^a-zA-Z0-9]/g, "");
  const [svg, setSvg] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    const dark = document.documentElement.getAttribute("data-theme") === "dark";
    import("mermaid")
      .then(async ({ default: mermaid }) => {
        mermaid.initialize({ startOnLoad: false, securityLevel: "strict", theme: dark ? "dark" : "neutral" });
        const out = await mermaid.render(id, source);
        if (live) setSvg(out.svg);
      })
      .catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [id, source]);
  if (failed) return <pre><code>{source}</code></pre>;
  if (!svg) return <div className="mermaid-box" aria-busy="true">Rendering diagram…</div>;
  return <div className="mermaid-box" role="img" aria-label="Diagram" dangerouslySetInnerHTML={{ __html: svg }} />;
}
