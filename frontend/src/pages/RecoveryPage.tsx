import { PageHeader } from "@/components/page-header";
import { RecoveryWizard } from "@/features/recovery/RecoveryWizard";
import { RecoveryList } from "@/features/recovery/RecoveryList";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function RecoveryPage() {
  useDocumentTitle("Recovery");
  return (
    <div className="space-y-4">
      <PageHeader title="Recovery Center" description="Export data to the host recovery directory or run an isolated restore test. Production is never modified." />
      <RecoveryWizard />
      <RecoveryList />
    </div>
  );
}
