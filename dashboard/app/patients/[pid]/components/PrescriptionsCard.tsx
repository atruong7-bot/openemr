import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

function medName(m: fhir4.MedicationRequest): string {
  return (
    m.medicationCodeableConcept?.text ??
    m.medicationCodeableConcept?.coding?.[0]?.display ??
    m.medicationCodeableConcept?.coding?.[0]?.code ??
    "—"
  )
}

function dose(m: fhir4.MedicationRequest): string {
  const di = m.dosageInstruction?.[0]
  return di?.text ?? ""
}

export async function PrescriptionsCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("MedicationRequest", {
    patient: pid,
    status: "active",
  })
  const items = bundleEntries<fhir4.MedicationRequest>(
    bundle,
    "MedicationRequest",
  )

  return (
    <Card title="Prescriptions (active)">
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
