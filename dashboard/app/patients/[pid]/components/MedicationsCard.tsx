import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

function medName(m: fhir4.MedicationDispense): string {
  return (
    m.medicationCodeableConcept?.text ??
    m.medicationCodeableConcept?.coding?.[0]?.display ??
    m.medicationCodeableConcept?.coding?.[0]?.code ??
    "—"
  )
}

function dose(m: fhir4.MedicationDispense): string {
  const di = m.dosageInstruction?.[0]
  if (!di) return ""
  return di.text ?? ""
}

export async function MedicationsCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("MedicationDispense", { patient: pid })
  const items = bundleEntries<fhir4.MedicationDispense>(
    bundle,
    "MedicationDispense",
  )

  return (
    <Card title="Medications (dispensed)">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="space-y-1 text-sm">
          {items.map((m) => (
            <li
              key={m.id}
              className="flex items-baseline justify-between gap-3"
            >
              <span className="font-medium">{medName(m)}</span>
              <span className="text-xs text-neutral-500">
                {dose(m) || m.status}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
