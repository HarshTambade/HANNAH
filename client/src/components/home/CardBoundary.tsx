/**
 * Keeps one home card's crash inside that card. Each card says what failed in
 * its own words (a data card: its source answered oddly; the companion: the
 * 3D scene couldn't load on this device), and the rest of the home keeps
 * working.
 */
import { Component, type ReactNode } from "react";

export const CARD_FAILED_DEFAULT = "Its data wasn't what this card expected.";
export const COMPANION_SCENE_FAILED = "The 3D companion couldn't load on this device (WebGL may be off or unsupported, or the scene didn't download). Chat still works.";

type Props = { name: string; message?: string; children: ReactNode };
type State = { failed: string | null };

export class CardBoundary extends Component<Props, State> {
  state: State = { failed: null };

  static getDerivedStateFromError(error: unknown): State {
    return { failed: error instanceof Error ? error.message : String(error) };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <section role="alert" className="rounded-2xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
        <p className="font-semibold">{this.props.name} couldn't be shown.</p>
        <p className="mt-1">{this.props.message ?? CARD_FAILED_DEFAULT} ({this.state.failed}) The rest of the home still works.</p>
        <button type="button" className="mt-2 rounded-lg border border-amber-300 bg-white px-3 py-1.5 text-xs font-medium text-amber-900 hover:bg-amber-100" onClick={() => this.setState({ failed: null })}>Try again</button>
      </section>
    );
  }
}
