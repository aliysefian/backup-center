import { useSearchParams } from "react-router-dom";
import { PageHeader } from "@/components/page-header";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuth } from "@/lib/auth";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { ApplicationTab } from "@/features/settings/ApplicationTab";
import { SchedulesTab } from "@/features/settings/SchedulesTab";
import { DefaultsTab } from "@/features/settings/DefaultsTab";
import { NotificationsTab } from "@/features/settings/NotificationsTab";
import { UsersTab } from "@/features/settings/UsersTab";
import { SecurityTab } from "@/features/settings/SecurityTab";

export default function SettingsPage() {
  useDocumentTitle("Settings");
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const admin = can("admin");
  const tabs = [
    { id: "application", label: "Application" },
    { id: "schedules", label: "Schedules" },
    { id: "defaults", label: "Retention & verification" },
    ...(admin ? [{ id: "notifications", label: "Notifications" }, { id: "users", label: "Users" }] : []),
    { id: "security", label: "Security" },
  ];
  const requested = params.get("tab") ?? "application";
  const tab = tabs.some((t) => t.id === requested) ? requested : "application";
  return (
    <div>
      <PageHeader title="Settings" description="Runtime configuration, schedules, notifications and access control." />
      <Tabs value={tab} onValueChange={(v) => setParams({ tab: v }, { replace: true })}>
        <TabsList>
          {tabs.map((t) => (
            <TabsTrigger key={t.id} value={t.id}>{t.label}</TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="application"><ApplicationTab /></TabsContent>
        <TabsContent value="schedules"><SchedulesTab /></TabsContent>
        <TabsContent value="defaults"><DefaultsTab /></TabsContent>
        {admin && <TabsContent value="notifications"><NotificationsTab /></TabsContent>}
        {admin && <TabsContent value="users"><UsersTab /></TabsContent>}
        <TabsContent value="security"><SecurityTab /></TabsContent>
      </Tabs>
    </div>
  );
}
