import { Component, type ReactNode } from 'react';

interface ModelBoundaryProps {
  /** Drawn instead of the children once they have thrown (e.g. the glTF failed to load). */
  fallback: ReactNode;
  children: ReactNode;
}

interface ModelBoundaryState {
  failed: boolean;
}

/** Errors already reported, so five robots failing on the same file log one warning. */
const reported = new Set<string>();

/**
 * Catches a failure of the glTF robot model (network error, 404, corrupt file) and keeps the
 * primitive robot instead. Only the robot's body sits inside it: the label, the hit target, the
 * selection ring and the glide stay outside, so selection keeps working whatever happens.
 * It never retries: the primitive robot is a complete drawing, and the next page load tries again.
 */
export class ModelBoundary extends Component<ModelBoundaryProps, ModelBoundaryState> {
  override state: ModelBoundaryState = { failed: false };

  static getDerivedStateFromError(): ModelBoundaryState {
    return { failed: true };
  }

  override componentDidCatch(error: unknown): void {
    const message = error instanceof Error ? error.message : String(error);
    if (!reported.has(message)) {
      reported.add(message);
      console.warn(`3D robot model unavailable, drawing the simple robot instead: ${message}`);
    }
  }

  override render(): ReactNode {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}
