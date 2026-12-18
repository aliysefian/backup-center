import { Link } from "react-router-dom";
import { PageHeader } from "@/components/page-header";
import { PostgresWizard } from "@/features/postgres/PostgresWizard";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function PostgresWizardPage() {
  useDocumentTitle("Add PostgreSQL backup");
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader title="Add PostgreSQL logical backup" description={<>pg_dump per database in a container, without stopping PostgreSQL. <Link to="/infrastructure" className="underline">Back to infrastructure</Link></>} />
      <PostgresWizard />
    </div>
  );
}
