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
  return di?.text ?? ""
}

export async function MedicationsCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("MedicationDispense", { patient: pid })
  const items = bundleEntries<fhir4.MedicationDispense>(
    bundle,
    "MedicationDispense",
  )

  return (
    <Card title="Medications">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="divide-y divide-neutral-100 text-sm">
          {items.map((m) => (
            <li key={m.id} className="py-1.5 first:pt-0 last:pb-0">
              <div className="font-medium text-[var(--foreground)]">{medName(m)}</div>
              {(dose(m) || m.status) ? (
                <div className="text-xs text-[var(--muted)]">
                  {dose(m) || m.status}
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
