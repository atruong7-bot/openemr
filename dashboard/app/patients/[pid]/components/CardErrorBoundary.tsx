"use client"

import { Component, type ReactNode } from "react"

interface Props {
  title: string
  children: ReactNode
}

interface State {
  error: Error | null
}

/**
 * Per-card error boundary so one card's FHIR failure (e.g. missing OAuth
 * scope, 5xx from the EHR, schema-shape surprise) doesn't take down the
 * whole patient page. The bad card renders its own error state with the
 * card title preserved; sibling cards continue to render normally.
 *
 * Use as a wrapper around <Suspense><FooCard /></Suspense> in
 * page.tsx. Server-component children become its child tree, the
 * boundary itself is a tiny client component (only ~3KB).
 */
export class CardErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error) {
    console.error("CardErrorBoundary caught:", error)
  }

  render() {
    if (this.state.error) {
      return (
        <section className="rounded-md border border-red-200 bg-red-50 shadow-sm">
          <header className="border-b border-red-200 px-4 py-2.5">
            <h2 className="text-[13px] font-semibold uppercase tracking-wide text-red-700">
              {this.props.title}
            </h2>
          </header>
          <div className="px-4 py-3 text-sm text-red-700">
            <p className="font-medium">Could not load this card.</p>
            <p className="mt-1 text-xs italic text-red-600">
              {this.state.error.message || "FHIR request failed"}
            </p>
          </div>
        </section>
      )
    }
    return this.props.children
  }
}
