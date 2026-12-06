import { Plus, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";

const MAX_TIMES = 24;

/** Editable list of daily HH:MM backup times. The first input gets id `sch-time-0` so a <Field htmlFor> can label it. */
export function ScheduleTimes({ value, onChange }: { value: string[]; onChange: (times: string[]) => void }) {
  const set = (i: number, v: string) => onChange(value.map((t, j) => (j === i ? v : t)));
  // suggest a time that is not taken yet: 12 hours after the last one
  const next = () => {
    const [h = 0, m = 0] = (value[value.length - 1] ?? "03:00").split(":").map(Number);
    return `${String((h + 12) % 24).padStart(2, "0")}:${String(m).padStart(2, "0")}`;
  };
  return (
    <div className="space-y-1.5">
      {value.map((t, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <Input id={`sch-time-${i}`} type="time" className="w-36 font-mono" value={t} aria-label={`Backup time ${i + 1}`} onChange={(e) => set(i, e.target.value)} />
          {value.length > 1 && (
            <Button type="button" size="icon" variant="ghost" aria-label={`Remove time ${t || i + 1}`} onClick={() => onChange(value.filter((_, j) => j !== i))}><X /></Button>
          )}
        </div>
      ))}
      <Button type="button" size="sm" variant="outline" disabled={value.length >= MAX_TIMES} onClick={() => onChange([...value, next()])}><Plus /> Add time</Button>
    </div>
  );
}
