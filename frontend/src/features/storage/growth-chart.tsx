import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { formatBytes } from "@/lib/format";

export function GrowthChart({ data }: { data: { date: string; logical_bytes: number }[] }) {
  if (data.length < 2) {
    return <p className="py-6 text-center text-xs text-muted-foreground">Not enough history yet: a trend needs snapshots from at least two different days.</p>;
  }
  const tick = { fill: "hsl(var(--muted-foreground))", fontSize: 11 };
  return (
    <div className="h-52 w-full" role="img" aria-label="Logical size of snapshots created per day">
      <ResponsiveContainer width="100%" height="100%">
        <LineChart data={data} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
          <CartesianGrid stroke="hsl(var(--border))" strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="date" tick={tick} tickLine={false} axisLine={{ stroke: "hsl(var(--border))" }} minTickGap={32} />
          <YAxis tick={tick} tickLine={false} axisLine={false} width={64} tickFormatter={(v: number) => formatBytes(v, 0)} />
          <Tooltip
            formatter={(v: number) => [formatBytes(v), "Logical size"]}
            contentStyle={{ background: "hsl(var(--popover))", border: "1px solid hsl(var(--border))", borderRadius: 6, fontSize: 12 }}
            labelStyle={{ color: "hsl(var(--foreground))" }}
          />
          <Line type="monotone" dataKey="logical_bytes" stroke="hsl(var(--primary))" strokeWidth={2} dot={data.length < 40} isAnimationActive={false} />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}
