import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

/**
 * "Prescriptions" — full prescription history (active, stopped, completed,
 * etc.) sorted most-recent first. Backed by FHIR MedicationRequest with no
 * status filter. Companion to MedicationsCard which filters the same
 * resource to status=active for the current-meds view.
 *
 * The PRD lists Medications and Prescriptions as separate clinical cards.
 * In this OpenEMR build both surfaces map to MedicationRequest (since
 * MedicationDispense isn't populated). The split is now: Medications =
 * what the patient is currently on; Prescriptions = the full chronological
 * record of what was ever prescribed.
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

function authoredDate(m: fhir4.MedicationRequest): string {
  return m.authoredOn?.slice(0, 10) ?? ""
}

function statusColor(status: string | undefined): string {
  switch (status) {
    case "active":
      return "text-green-700"
    case "completed":
      return "text-neutral-600"
    case "stopped":
    case "cancelled":
      return "text-amber-700"
    default:
      return "text-[var(--muted)]"
  }
}

export async function PrescriptionsCard({ pid }: { pid: string }) {
  // OpenEMR keeps two distinct medication tracks:
  //   * `lists` table (type='medication') — the patient's current med
  //     list as known from intake/history; surfaces in OpenEMR's
  //     Medications card
  //   * `prescriptions` table — orders written through OpenEMR's
  //     e-prescribing workflow; surfaces in OpenEMR's Prescriptions
  //     card and is what FHIR returns for MedicationRequest with
  //     category=community
  //
  // We mirror that split by filtering Prescriptions to community-
  // category entries only. Margaret's meds came from intake-form
  // persistence (lists table) so this card correctly shows
  // "Nothing recorded" — matching OpenEMR's PHP Prescriptions card.
  const bundle = await fhirSearch("MedicationRequest", {
    patient: pid,
    category: "community",
    _sort: "-authored",
    _count: 25,
  })
  const items = bundleEntries<fhir4.MedicationRequest>(
    bundle,
    "MedicationRequest",
  )

  return (
    <Card title="Prescriptions">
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
                  <span
                    className={
                      "text-[10px] font-semibold uppercase tracking-wide " +
                      statusColor(m.status)
                    }
                  >
                    {m.status}
                  </span>
                ) : null}
              </div>
              {(dose(m) || authoredDate(m)) ? (
                <div className="text-xs text-[var(--muted)]">
                  {dose(m)}
                  {dose(m) && authoredDate(m) ? " · " : ""}
                  {authoredDate(m) ? `prescribed ${authoredDate(m)}` : ""}
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
