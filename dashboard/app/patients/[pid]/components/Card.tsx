import type { ReactNode } from "react"

export function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="rounded border border-neutral-200 p-4 dark:border-neutral-700">
      <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-neutral-500">
        {title}
      </h2>
      {children}
    </section>
  )
}

export function EmptyRow({ label = "(none recorded)" }: { label?: string }) {
  return <p className="text-sm text-neutral-400">{label}</p>
}
