import { Link, Navigate, useParams } from "react-router-dom";
import { PageHeader } from "@/components/page-header";
import { QueryState } from "@/components/query-state";
import { useSource } from "@/api/queries";
import { SourceWizard } from "@/features/sources/SourceWizard";
import { GitLabWizard } from "@/features/applications/GitLabWizard";
import { PostgresWizard } from "@/features/postgres/PostgresWizard";
import { ComposeConfigForm } from "@/features/postgres/ComposeConfigForm";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function SourceWizardPage() {
  const { id } = useParams();
  const q = useSource(id);
  useDocumentTitle(id ? "Edit source" : "Add source");
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader
        title={id ? "Edit source" : "Add source"}
        description={<>Guided setup. <Link to="/sources" className="underline">Back to sources</Link></>}
      />
      {id ? <QueryState q={q}>{(s) => (s.config.application?.type === "export_import" ? <Navigate to={`/export/sources/${s.id}`} replace /> : s.config.application?.type === "postgresql_logical" ? <PostgresWizard key={s.id} source={s} /> : s.config.application?.type === "compose_config" ? <ComposeConfigForm key={s.id} source={s} /> : s.config.application ? <GitLabWizard key={s.id} source={s} /> : <SourceWizard key={s.id} source={s} />)}</QueryState> : <SourceWizard />}
    </div>
  );
}
