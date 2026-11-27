import * as React from "react";
import { AlertTriangle } from "lucide-react";
import { Button } from "./ui/button";

interface State {
  error: Error | null;
}

export class ErrorBoundary extends React.Component<{ children: React.ReactNode }, State> {
  state: State = { error: null };
  static getDerivedStateFromError(error: Error): State {
    return { error };
  }
  componentDidCatch(error: Error, info: React.ErrorInfo) {
    console.error("UI error", error, info.componentStack);
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div role="alert" className="flex min-h-screen flex-col items-center justify-center gap-3 bg-background p-6 text-center text-foreground">
        <AlertTriangle className="h-8 w-8 text-warning" />
        <h1>The interface hit an unexpected error</h1>
        <p className="max-w-md text-xs text-muted-foreground">{this.state.error.message}</p>
        <div className="flex gap-2">
          <Button onClick={() => this.setState({ error: null })} variant="outline">
            Try again
          </Button>
          <Button onClick={() => window.location.assign("/")}>Reload application</Button>
        </div>
      </div>
    );
  }
}
