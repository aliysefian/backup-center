/** Helpers for building the `resources` list sent to POST /recovery. Paths are relative to the snapshot root, no trailing slash. */
export function joinPath(prefix: string, name: string): string {
  const p = prefix.replace(/^\/+|\/+$/g, "");
  return p ? `${p}/${name}` : name;
}

/** True when `path` equals or lies below one of the selected paths (backend rule: path == w or startswith(w + "/")). */
export function isCovered(selected: readonly string[], path: string): boolean {
  return selected.some((s) => path === s || path.startsWith(`${s}/`));
}

/** True when an ancestor (not the path itself) is selected. */
export function coveredByAncestor(selected: readonly string[], path: string): boolean {
  return selected.some((s) => path !== s && path.startsWith(`${s}/`));
}

/** Toggle a path. Selecting a directory drops any selected descendants so the list stays minimal. */
export function toggleSelection(selected: readonly string[], path: string): string[] {
  if (selected.includes(path)) return selected.filter((s) => s !== path);
  if (coveredByAncestor(selected, path)) return [...selected];
  return [...selected.filter((s) => !s.startsWith(`${path}/`)), path].sort();
}

export function breadcrumbs(prefix: string): { label: string; path: string }[] {
  const parts = prefix.split("/").filter(Boolean);
  return parts.map((p, i) => ({ label: p, path: parts.slice(0, i + 1).join("/") }));
}
