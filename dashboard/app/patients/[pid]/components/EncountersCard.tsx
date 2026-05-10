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

function encounterType(e: fhir4.Encounter): string {
  return display(e.type?.[0])
}

function encounterReason(e: fhir4.Encounter): string {
  return display(e.reasonCode?.[0])
}

function encounterDate(e: fhir4.Encounter): string {
  return e.period?.start?.slice(0, 10) ?? "—"
}

export async function EncountersCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("Encounter", {
    patient: pid,
    _sort: "-date",
    _count: 10,
  })
  const items = bundleEntries<fhir4.Encounter>(bundle, "Encounter")

  return (
    <Card title="Encounters">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="text-[10px] uppercase tracking-wide text-[var(--muted)] border-b border-neutral-100">
              <th className="text-left font-semibold pb-1.5">Date</th>
              <th className="text-left font-semibold pb-1.5">Type</th>
              <th className="text-left font-semibold pb-1.5">Reason</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100">
            {items.map((e) => (
              <tr key={e.id}>
                <td className="py-1.5 font-mono text-xs text-[var(--muted)]">
                  {encounterDate(e)}
                </td>
                <td className="py-1.5 font-medium text-[var(--foreground)]">
                  {encounterType(e)}
                </td>
                <td className="py-1.5 text-xs text-[var(--muted)]">
                  {encounterReason(e)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}
