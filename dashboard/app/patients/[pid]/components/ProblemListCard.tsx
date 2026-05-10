import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

function display(c: fhir4.CodeableConcept | undefined): string {
  return (
    c?.text ??
    c?.coding?.find((x) => x.display)?.display ??
    c?.coding?.[0]?.code ??
    "—"
  )
}

function status(c: fhir4.Condition): string {
  return display(c.clinicalStatus) || "—"
}

export async function ProblemListCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("Condition", { patient: pid })
  const items = bundleEntries<fhir4.Condition>(bundle, "Condition").filter((c) => {
    const code = c.clinicalStatus?.coding?.[0]?.code
    return !code || code === "active" || code === "recurrence" || code === "relapse"
  })

  return (
    <Card title="Problem List">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="divide-y divide-neutral-100 text-sm">
          {items.map((c) => (
            <li key={c.id} className="py-1.5 first:pt-0 last:pb-0">
              <div className="font-medium text-[var(--foreground)]">{display(c.code)}</div>
              <div className="text-xs text-[var(--muted)]">
                {c.onsetDateTime ?? c.recordedDate ?? ""}
                {(c.onsetDateTime || c.recordedDate) && status(c) !== "—" ? " · " : ""}
                <span className="font-medium uppercase tracking-wide text-green-700">
                  {status(c) !== "—" ? status(c) : ""}
                </span>
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
