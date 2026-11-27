import * as React from "react";

export function useDocumentTitle(title: string) {
  React.useEffect(() => {
    document.title = title ? `${title} · Backup Center` : "Backup Center";
  }, [title]);
}
