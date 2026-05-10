import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

/**
 * "Medications" — what the patient is currently prescribed. Backed by FHIR
 * MedicationRequest (which OpenEMR exposes from the `lists` table where
 * intake-form-derived medications are stored).
 *
 * Note: an earlier version split this into "Medications (dispensed)" via
 * MedicationDispense and "Prescriptions (active)" via MedicationRequest.
 * In this OpenEMR build MedicationDispense is always empty (no dispense
 * pipeline configured), so the dispense card showed "Nothing recorded"
 * even when the patient clearly had active scripts. Collapsing into one
 * card with the conventional "Medications" label matches the OpenEMR
 * PHP chart's nomenclature and avoids the empty-card confusion.
 */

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

export async function MedicationsCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("MedicationRequest", {
    patient: pid,
    status: "active",
  })
  const items = bundleEntries<fhir4.MedicationRequest>(
    bundle,
    "MedicationRequest",
  )

  return (
    <Card title="Medications">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="divide-y divide-neutral-100 text-sm">
          {items.map((m) => (
            <li key={m.id} className="py-1.5 first:pt-0 last:pb-0">
              <div className="flex items-baseline justify-between gap-3">
                <span className="font-medium text-[var(--foreground)]">
                  {medName(m)}
                </span>
                {m.status ? (
                  <span className="text-[10px] font-semibold uppercase tracking-wide text-green-700">
                    {m.status}
                  </span>
                ) : null}
              </div>
              {dose(m) ? (
                <div className="text-xs text-[var(--muted)]">{dose(m)}</div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
