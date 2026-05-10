import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

/**
 * Pull a human-readable name out of an AllergyIntolerance resource. OpenEMR's
 * FHIR layer doesn't always populate `code.text`/`code.coding[].display`
 * — the allergen name often only appears in `code.coding[].code`, a `note`,
 * or as the resource's `id` slug. Walk the most-specific-first list.
 */
function allergenName(a: fhir4.AllergyIntolerance): string {
  const c = a.code
  return (
    c?.text ??
    c?.coding?.find((x) => x.display)?.display ??
    c?.coding?.find((x) => x.code)?.code ??
    a.note?.find((n) => n.text)?.text ??
    "(unspecified)"
  )
}

function display(c: fhir4.CodeableConcept | undefined): string {
  return (
    c?.text ??
    c?.coding?.find((x) => x.display)?.display ??
    c?.coding?.[0]?.code ??
    ""
  )
}

export async function AllergiesCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("AllergyIntolerance", { patient: pid })
  const items = bundleEntries<fhir4.AllergyIntolerance>(
    bundle,
    "AllergyIntolerance",
  )

  return (
    <Card title="Allergies">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="space-y-1 text-sm">
          {items.map((a) => {
            const reaction = display(a.reaction?.[0]?.manifestation?.[0])
            const severity = a.reaction?.[0]?.severity
            const detail = [reaction, severity].filter(Boolean).join(" · ")
            return (
              <li
                key={a.id}
                className="flex items-baseline justify-between gap-3"
              >
                <span className="font-medium">{allergenName(a)}</span>
                {detail ? (
                  <span className="text-xs text-neutral-500">{detail}</span>
                ) : null}
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}
