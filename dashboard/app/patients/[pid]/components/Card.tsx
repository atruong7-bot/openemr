import type { ReactNode } from "react"

/**
 * Polished card chrome modeled on OpenEMR's patient summary cards
 * (interface/patient_file/summary/demographics.php). Header bar with subtle
 * underline; consistent padding; rounded; soft shadow on hover so the card
 * feels interactive without being noisy by default.
 */
export function Card({
  title,
  children,
  className = "",
}: {
  title: string
  children: ReactNode
  className?: string
}) {
  return (
    <section
      className={
        "rounded-md border border-[var(--border)] bg-[var(--surface)] " +
        "shadow-sm hover:shadow transition-shadow " +
        className
      }
    >
      <header className="border-b border-[var(--border)] px-4 py-2.5">
        <h2 className="text-[13px] font-semibold uppercase tracking-wide text-[var(--muted)]">
          {title}
        </h2>
      </header>
      <div className="px-4 py-3">{children}</div>
    </section>
  )
}

export function EmptyRow({ label = "Nothing recorded" }: { label?: string }) {
  return (
    <p className="text-sm italic text-neutral-400">{label}</p>
  )
}
