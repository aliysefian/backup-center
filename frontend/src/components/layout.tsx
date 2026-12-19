import * as React from "react";
import { NavLink, useLocation } from "react-router-dom";
import { Activity, Boxes, Layers, Network, Camera, Cloud, Database, HardDrive, History, LayoutDashboard, LifeBuoy, LogOut, Menu, Moon, Server, Settings, ShieldCheck, Sun, KeyRound, ListChecks } from "lucide-react";
import { useAuth } from "@/lib/auth";
import { useTheme } from "@/lib/theme";
import { cn } from "@/lib/utils";
import { Button } from "./ui/button";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "./ui/dialog";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "./ui/dropdown-menu";
import { Pill } from "./status";
import { useNavigate } from "react-router-dom";

interface NavItem {
  to: string;
  label: string;
  icon: typeof Activity;
  end?: boolean;
  admin?: boolean;
}
export const NAV: NavItem[] = [
  { to: "/", label: "Overview", icon: LayoutDashboard, end: true },
  { to: "/infrastructure", label: "Infrastructure", icon: Network },
  { to: "/export", label: "Read-only Export", icon: ShieldCheck },
  { to: "/groups", label: "Backup Groups", icon: Layers },
  { to: "/sources", label: "Sources", icon: Server },
  { to: "/applications", label: "Applications", icon: Boxes },
  { to: "/jobs", label: "Backup Jobs", icon: ListChecks },
  { to: "/snapshots", label: "Snapshots", icon: Camera },
  { to: "/integrity", label: "Integrity", icon: ShieldCheck },
  { to: "/recovery", label: "Recovery", icon: LifeBuoy },
  { to: "/storage", label: "Storage", icon: HardDrive },
  { to: "/storage/repositories", label: "Repositories", icon: Cloud },
  { to: "/activity", label: "Activity", icon: History, admin: true },
  { to: "/settings", label: "Settings", icon: Settings },
];

function Brand() {
  return (
    <div className="flex h-12 items-center gap-2 px-4 text-sidebar-foreground">
      <Database className="h-5 w-5 text-primary" aria-hidden />
      <span className="text-sm font-semibold tracking-tight text-white">Backup Center</span>
    </div>
  );
}

function SidebarNav({ onNavigate }: { onNavigate?: () => void }) {
  const { can } = useAuth();
  return (
    <nav aria-label="Main" className="flex-1 space-y-0.5 px-2 py-2">
      {NAV.filter((n) => !n.admin || can("admin")).map((n) => (
        <NavLink
          key={n.to}
          to={n.to}
          end={n.end}
          onClick={onNavigate}
          className={({ isActive }) =>
            cn(
              "flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-[13px] font-medium text-sidebar-foreground transition-colors hover:bg-white/10 hover:text-white focus-visible:ring-offset-sidebar",
              isActive && "bg-white/15 text-white",
            )
          }
        >
          <n.icon className="h-4 w-4 shrink-0" aria-hidden />
          {n.label}
        </NavLink>
      ))}
    </nav>
  );
}

export function Layout({ children }: { children: React.ReactNode }) {
  const { user, logout } = useAuth();
  const { resolved, toggle } = useTheme();
  const [mobileOpen, setMobileOpen] = React.useState(false);
  const loc = useLocation();
  const navigate = useNavigate();
  React.useEffect(() => setMobileOpen(false), [loc.pathname]);

  if (!user || user.must_change_password) return <>{children}</>;

  return (
    <div className="flex min-h-screen">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-card focus:px-3 focus:py-1.5">
        Skip to content
      </a>
      <aside className="sticky top-0 hidden h-screen w-52 shrink-0 flex-col bg-sidebar lg:flex" aria-label="Sidebar">
        <Brand />
        <SidebarNav />
        <div className="px-4 py-3 text-[11px] text-sidebar-foreground/60">Self-hosted backup &amp; DR</div>
      </aside>

      <Dialog open={mobileOpen} onOpenChange={setMobileOpen}>
        <DialogContent side="right" className="left-0 right-auto w-64 max-w-[80vw] gap-0 border-0 border-r bg-sidebar p-0 data-[state=open]:slide-in-from-left data-[state=closed]:slide-out-to-left [&>button]:text-white">
          <DialogTitle className="sr-only">Navigation</DialogTitle>
          <DialogDescription className="sr-only">Main navigation</DialogDescription>
          <Brand />
          <SidebarNav onNavigate={() => setMobileOpen(false)} />
        </DialogContent>
      </Dialog>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-12 items-center gap-2 border-b bg-background/95 px-3 backdrop-blur sm:px-5">
          <Button variant="ghost" size="icon" className="lg:hidden" aria-label="Open navigation" onClick={() => setMobileOpen(true)}>
            <Menu />
          </Button>
          <div className="flex-1" />
          <Button variant="ghost" size="icon" onClick={toggle} aria-label={resolved === "dark" ? "Switch to light theme" : "Switch to dark theme"} title="Toggle theme">
            {resolved === "dark" ? <Sun /> : <Moon />}
          </Button>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="outline" size="sm" aria-label="Account menu">
                <span className="max-w-[8rem] truncate">{user.username}</span>
                <Pill className="hidden sm:inline-flex">{user.role}</Pill>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuLabel>Signed in as {user.username}</DropdownMenuLabel>
              <DropdownMenuItem onSelect={() => navigate("/settings?tab=security")}>
                <KeyRound /> Change password
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem
                onSelect={async () => {
                  await logout();
                  navigate("/login");
                }}
              >
                <LogOut /> Sign out
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </header>
        <main id="main" className="mx-auto w-full max-w-[1400px] flex-1 px-3 py-4 sm:px-5" tabIndex={-1}>
          {children}
        </main>
      </div>
    </div>
  );
}
