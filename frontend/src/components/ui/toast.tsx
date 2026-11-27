import * as React from "react";
import { CheckCircle2, Info, X, XCircle } from "lucide-react";
import { cn } from "@/lib/utils";

type Variant = "default" | "success" | "error";
interface ToastItem {
  id: number;
  title: string;
  description?: string;
  variant: Variant;
}
interface ToastApi {
  toast: (t: { title: string; description?: string; variant?: Variant }) => void;
}

const Ctx = React.createContext<ToastApi>({ toast: () => undefined });
export const useToast = () => React.useContext(Ctx);

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = React.useState<ToastItem[]>([]);
  const seq = React.useRef(0);
  const toast = React.useCallback<ToastApi["toast"]>((t) => {
    const id = ++seq.current;
    setItems((x) => [...x, { id, title: t.title, description: t.description, variant: t.variant ?? "default" }]);
    window.setTimeout(() => setItems((x) => x.filter((i) => i.id !== id)), 6000);
  }, []);
  const value = React.useMemo(() => ({ toast }), [toast]);
  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed bottom-3 right-3 z-[60] flex w-[calc(100%-1.5rem)] max-w-sm flex-col gap-2" role="region" aria-label="Notifications" aria-live="polite">
        {items.map((i) => (
          <div
            key={i.id}
            role={i.variant === "error" ? "alert" : "status"}
            className={cn(
              "pointer-events-auto flex items-start gap-2 rounded-md border bg-card p-3 shadow-lg",
              i.variant === "error" && "border-danger/50",
              i.variant === "success" && "border-success/50",
            )}
          >
            {i.variant === "error" ? <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-danger" /> : i.variant === "success" ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" /> : <Info className="mt-0.5 h-4 w-4 shrink-0 text-info" />}
            <div className="min-w-0 flex-1">
              <p className="font-medium">{i.title}</p>
              {i.description && <p className="break-words text-xs text-muted-foreground">{i.description}</p>}
            </div>
            <button className="rounded p-0.5 opacity-60 hover:opacity-100" aria-label="Dismiss" onClick={() => setItems((x) => x.filter((y) => y.id !== i.id))}>
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}
