import * as React from "react";

export type Route =
  | { kind: "home" }
  | { kind: "tour" }
  | { kind: "guide" }
  | { kind: "doc"; slug: string; section?: string };

function parseRoute(): Route {
  const value = window.location.hash.replace(/^#\/?/, "");
  if (value === "tour") return { kind: "tour" };
  if (value === "guide") return { kind: "guide" };
  if (value.startsWith("docs/")) {
    const [path, query = ""] = value.split("?");
    const section = new URLSearchParams(query).get("section") ?? undefined;
    return { kind: "doc", slug: path.slice(5), section };
  }
  return { kind: "home" };
}

export function docHref(slug: string, section?: string) {
  const query = section ? `?section=${encodeURIComponent(section)}` : "";
  return `#/docs/${slug}${query}`;
}

export function navigate(href: string) {
  if (!href.startsWith("#")) return;
  const next = href.slice(1);
  if (window.location.hash.slice(1) !== next) window.location.hash = next;
  window.dispatchEvent(new Event("backup-center:navigate"));
}

export function AppLink({ href, onClick, ...props }: React.AnchorHTMLAttributes<HTMLAnchorElement> & { href: string }) {
  return (
    <a
      href={href}
      {...props}
      onClick={(event) => {
        onClick?.(event);
        if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || !href.startsWith("#")) return;
        event.preventDefault();
        navigate(href);
      }}
    />
  );
}

export function useRoute() {
  const [route, setRoute] = React.useState<Route>(parseRoute);
  React.useEffect(() => {
    const update = () => setRoute(parseRoute());
    window.addEventListener("hashchange", update);
    window.addEventListener("popstate", update);
    window.addEventListener("backup-center:navigate", update);
    return () => {
      window.removeEventListener("hashchange", update);
      window.removeEventListener("popstate", update);
      window.removeEventListener("backup-center:navigate", update);
    };
  }, []);
  React.useEffect(() => {
    if (route.kind === "doc" && route.section) {
      window.requestAnimationFrame(() => document.getElementById(route.section!)?.scrollIntoView());
      return;
    }
    window.scrollTo({ top: 0 });
  }, [route]);
  return route;
}
