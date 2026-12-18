import { Link } from "react-router-dom";
import { PageHeader } from "@/components/page-header";
import { GitLabWizard } from "@/features/applications/GitLabWizard";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function GitLabWizardPage() {
  useDocumentTitle("Add GitLab backup");
  return (
    <div className="mx-auto max-w-4xl">
      <PageHeader title="Add GitLab backup" description={<>Native GitLab backup (<code>gitlab-backup create</code>) without stopping GitLab. <Link to="/applications" className="underline">Back to applications</Link></>} />
      <GitLabWizard />
    </div>
  );
}
