import { Link } from "react-router-dom";
import { PageHeader } from "@/components/page-header";
import { ComposeConfigForm } from "@/features/postgres/ComposeConfigForm";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function ComposeConfigPage() {
  useDocumentTitle("Add Compose configuration backup");
  return (
    <div className="mx-auto max-w-3xl">
      <PageHeader title="Back up Compose configuration" description={<>Compose files and approved configuration, plus sanitised deployment metadata. <Link to="/infrastructure" className="underline">Back to infrastructure</Link></>} />
      <ComposeConfigForm />
    </div>
  );
}
