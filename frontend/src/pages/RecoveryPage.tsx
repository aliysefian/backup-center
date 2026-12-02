import { PageHeader } from "@/components/page-header";
import { RecoveryWizard } from "@/features/recovery/RecoveryWizard";
import { RecoveryList } from "@/features/recovery/RecoveryList";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Cloud } from "lucide-react";

export default function RecoveryPage() {
  useDocumentTitle("Recovery");
  return (
    <div className="space-y-4">
      <PageHeader title="Recovery Center" description="Export data to the host recovery directory or run an isolated restore test. Production is never modified." actions={<Button variant="outline" asChild><Link to="/storage/repositories"><Cloud /> Cloud recovery points</Link></Button>} />
      <RecoveryWizard />
      <RecoveryList />
    </div>
  );
}
