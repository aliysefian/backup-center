import * as React from "react";
import { Label } from "./ui/label";
import { cn } from "@/lib/utils";

/** Label + control + hint + error. `children` receives ids to wire aria attributes. */
export function Field({ label, htmlFor, error, hint, children, className, required }: { label: React.ReactNode; htmlFor: string; error?: string; hint?: React.ReactNode; children: React.ReactNode; className?: string; required?: boolean }) {
  return (
    <div className={cn("space-y-1", className)}>
      <Label htmlFor={htmlFor}>
        {label}
        {required && <span className="ml-0.5 text-danger" aria-hidden>*</span>}
      </Label>
      {children}
      {hint && !error && <p className="text-[11px] text-muted-foreground">{hint}</p>}
      {error && (
        <p role="alert" id={`${htmlFor}-error`} className="text-[11px] text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
