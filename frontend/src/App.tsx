import * as React from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "./lib/auth";
import { Layout } from "./components/layout";
import { Skeleton } from "./components/ui/skeleton";
import type { Role } from "./api/types";
import { NotFoundPage } from "./pages/NotFoundPage";
import { LoginPage } from "./pages/LoginPage";
import { ChangePasswordPage } from "./pages/ChangePasswordPage";

const OverviewPage = React.lazy(() => import("./pages/OverviewPage"));
const SourcesPage = React.lazy(() => import("./pages/SourcesPage"));
const SourceWizardPage = React.lazy(() => import("./pages/SourceWizardPage"));
const GitLabWizardPage = React.lazy(() => import("./pages/GitLabWizardPage"));
const ApplicationsPage = React.lazy(() => import("./pages/ApplicationsPage"));
const PostgresWizardPage = React.lazy(() => import("./pages/PostgresWizardPage"));
const ComposeConfigPage = React.lazy(() => import("./pages/ComposeConfigPage"));
const GroupsPage = React.lazy(() => import("./pages/GroupsPage"));
const GroupDetailPage = React.lazy(() => import("./pages/GroupDetailPage"));
const GroupEditorPage = React.lazy(() => import("./pages/GroupEditorPage"));
const ExportServersPage = React.lazy(() => import("./pages/ExportServersPage"));
const ExportServerPage = React.lazy(() => import("./pages/ExportServerPage"));
const ExportSourcePage = React.lazy(() => import("./pages/ExportSourcePage"));
const ExportWizardPage = React.lazy(() => import("./pages/ExportWizardPage"));
const InfrastructurePage = React.lazy(() => import("./pages/InfrastructurePage"));
const PostgresInstancePage = React.lazy(() => import("./pages/PostgresInstancePage"));
const JobsPage = React.lazy(() => import("./pages/JobsPage"));
const JobDetailPage = React.lazy(() => import("./pages/JobDetailPage"));
const SnapshotsPage = React.lazy(() => import("./pages/SnapshotsPage"));
const SnapshotDetailPage = React.lazy(() => import("./pages/SnapshotDetailPage"));
const IntegrityPage = React.lazy(() => import("./pages/IntegrityPage"));
const RecoveryPage = React.lazy(() => import("./pages/RecoveryPage"));
const StoragePage = React.lazy(() => import("./pages/StoragePage"));
const OffsitePage = React.lazy(() => import("./pages/OffsitePage"));
const ActivityPage = React.lazy(() => import("./pages/ActivityPage"));
const SettingsPage = React.lazy(() => import("./pages/SettingsPage"));

function FullScreenLoading() {
  return (
    <div className="flex min-h-screen items-center justify-center" aria-busy="true" aria-label="Loading application">
      <Skeleton className="h-6 w-40" />
    </div>
  );
}

/** Route guard: requires session, forces password change, optionally requires a minimum role. */
function Protected({ children, min }: { children: React.ReactNode; min?: Role }) {
  const { user, loading, can } = useAuth();
  const loc = useLocation();
  if (loading) return <FullScreenLoading />;
  if (!user) return <Navigate to="/login" replace state={{ from: loc.pathname + loc.search }} />;
  if (user.must_change_password) return <Navigate to="/change-password" replace />;
  if (min && !can(min)) {
    return (
      <div className="mx-auto max-w-md py-16 text-center" role="alert">
        <h1>Access restricted</h1>
        <p className="mt-1 text-xs text-muted-foreground">This page requires the {min} role.</p>
      </div>
    );
  }
  return <>{children}</>;
}

export function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/change-password" element={<ChangePasswordPage />} />
      <Route
        element={
          <Layout>
            <React.Suspense fallback={<div className="space-y-2" aria-busy="true"><Skeleton className="h-8 w-48" /><Skeleton className="h-40 w-full" /></div>}>
              <RoutedPages />
            </React.Suspense>
          </Layout>
        }
        path="/*"
      />
    </Routes>
  );
}

function RoutedPages() {
  return (
    <Routes>
      <Route path="/" element={<Protected><OverviewPage /></Protected>} />
      <Route path="/sources" element={<Protected><SourcesPage /></Protected>} />
      <Route path="/sources/new" element={<Protected min="admin"><SourceWizardPage /></Protected>} />
      <Route path="/sources/new/postgresql" element={<Protected min="admin"><PostgresWizardPage /></Protected>} />
      <Route path="/sources/new/compose" element={<Protected min="admin"><ComposeConfigPage /></Protected>} />
      <Route path="/sources/new/gitlab" element={<Protected min="admin"><GitLabWizardPage /></Protected>} />
      <Route path="/groups" element={<Protected><GroupsPage /></Protected>} />
      <Route path="/groups/new" element={<Protected min="admin"><GroupEditorPage /></Protected>} />
      <Route path="/groups/:id" element={<Protected><GroupDetailPage /></Protected>} />
      <Route path="/groups/:id/edit" element={<Protected min="admin"><GroupEditorPage /></Protected>} />
      <Route path="/export" element={<Protected><ExportServersPage /></Protected>} />
      <Route path="/export/new" element={<Protected min="admin"><ExportWizardPage /></Protected>} />
      <Route path="/export/sources/:sourceId" element={<Protected><ExportSourcePage /></Protected>} />
      <Route path="/export/:serverId/setup" element={<Protected min="admin"><ExportWizardPage /></Protected>} />
      <Route path="/export/:serverId" element={<Protected><ExportServerPage /></Protected>} />
      <Route path="/infrastructure" element={<Protected><InfrastructurePage /></Protected>} />
      <Route path="/infrastructure/:serverId/postgres/:resourceId" element={<Protected><PostgresInstancePage /></Protected>} />
      <Route path="/applications" element={<Protected><ApplicationsPage /></Protected>} />
      <Route path="/sources/:id/edit" element={<Protected min="admin"><SourceWizardPage /></Protected>} />
      <Route path="/jobs" element={<Protected><JobsPage /></Protected>} />
      <Route path="/jobs/:id" element={<Protected><JobDetailPage /></Protected>} />
      <Route path="/snapshots" element={<Protected><SnapshotsPage /></Protected>} />
      <Route path="/snapshots/:id" element={<Protected><SnapshotDetailPage /></Protected>} />
      <Route path="/integrity" element={<Protected><IntegrityPage /></Protected>} />
      <Route path="/recovery" element={<Protected><RecoveryPage /></Protected>} />
      <Route path="/storage" element={<Protected><StoragePage /></Protected>} />
      <Route path="/storage/repositories" element={<Protected><OffsitePage /></Protected>} />
      <Route path="/activity" element={<Protected min="admin"><ActivityPage /></Protected>} />
      <Route path="/settings" element={<Protected><SettingsPage /></Protected>} />
      <Route path="*" element={<Protected><NotFoundPage /></Protected>} />
    </Routes>
  );
}
