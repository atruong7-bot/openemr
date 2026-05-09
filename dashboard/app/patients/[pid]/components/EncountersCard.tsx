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
    <Card title="Encounters (last 10)">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="space-y-1 text-sm">
          {items.map((e) => (
            <li key={e.id} className="flex items-baseline justify-between gap-3">
              <span className="font-medium">{encounterType(e)}</span>
              <span className="text-xs text-neutral-500">
                {encounterDate(e)}
                {encounterReason(e) ? ` · ${encounterReason(e)}` : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
