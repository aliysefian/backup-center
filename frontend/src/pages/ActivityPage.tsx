import { PageHeader } from "@/components/page-header";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AuditTab } from "@/features/activity/AuditTab";
import { AlertsTab } from "@/features/activity/AlertsTab";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function ActivityPage() {
  useDocumentTitle("Activity");
  return (
    <div>
      <PageHeader title="Activity" description="Audit log of who did what, and notification alert history." />
      <Tabs defaultValue="audit">
        <TabsList>
          <TabsTrigger value="audit">Audit log</TabsTrigger>
          <TabsTrigger value="alerts">Alerts</TabsTrigger>
        </TabsList>
        <TabsContent value="audit"><AuditTab /></TabsContent>
        <TabsContent value="alerts"><AlertsTab /></TabsContent>
      </Tabs>
    </div>
  );
}
