import * as React from "react";
import { defaultsFor, type Inputs } from "./guideModel";

/** The single browser-side store behind the interactive guide AND the documentation pages. Holds names, addresses and progress only: never a password,
 *  private key or token (the guide has no field for one). Saved in localStorage; nothing is sent anywhere. */
const KEY = "bc-setup-guide-v2";
export interface Saved { inputs: Inputs; done: Record<string, boolean>; stage: number; touched: string[] }

const clean = (s: Saved): Saved => s;
export function load(): Saved {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) ?? "null") as Partial<Saved> | null;
    if (raw && raw.inputs) {
      const base = defaultsFor(raw.inputs.provider ?? "gitlab");
      return { inputs: { ...base, ...raw.inputs }, done: raw.done ?? {}, stage: Math.min(Math.max(raw.stage ?? 0, 0), 10), touched: raw.touched ?? [] };
    }
  } catch { /* corrupt storage: start fresh */ }
  return { inputs: defaultsFor("gitlab"), done: {}, stage: 0, touched: [] };
}

let current: Saved | null = null;
const listeners = new Set<() => void>();
export function get(): Saved {
  if (current === null) current = load();
  return current;
}
export function set(next: Saved | ((s: Saved) => Saved)): void {
  current = clean(typeof next === "function" ? next(get()) : next);
  try { localStorage.setItem(KEY, JSON.stringify(current)); } catch { /* private mode */ }
  listeners.forEach((l) => l());
}
export function reset(): void {
  current = { inputs: defaultsFor("gitlab"), done: {}, stage: 0, touched: [] };
  try { localStorage.removeItem(KEY); } catch { /* ignore */ }
  listeners.forEach((l) => l());
}
export function resetForTests(): void {
  current = null;
  listeners.forEach((l) => l());
}

export function useGuide(): Saved {
  return React.useSyncExternalStore((cb) => { listeners.add(cb); return () => listeners.delete(cb); }, get, get);
}
/** True when the reader changed this value (so the docs show it as theirs, not as the example). */
export const isTouched = (s: Saved, key: string) => s.touched.includes(key);
export function setInput(patch: Partial<Inputs>): void {
  set((s) => ({ ...s, inputs: { ...s.inputs, ...patch }, touched: [...new Set([...s.touched, ...Object.keys(patch)])] }));
}
