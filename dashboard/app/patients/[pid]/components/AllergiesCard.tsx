import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

/**
 * Strip XHTML wrapper tags from a FHIR Narrative div and return the inner
 * text. OpenEMR's FHIR returns AllergyIntolerance with code.coding =
 * data-absent-reason "unknown" (because lists.title isn't a SNOMED/RxNorm
 * code) but puts the human-readable allergen name in resource.text.div as
 * `<div xmlns="...">Penicillin</div>`. Per FHIR spec, the narrative IS
 * the canonical user-facing text when codes are unmappable.
 */
function narrativeText(text: fhir4.Narrative | undefined): string | undefined {
  const div = text?.div
  if (!div) return undefined
  // Strip all HTML tags, decode common entities, collapse whitespace.
  const stripped = div
    .replace(/<[^>]+>/g, "")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/\s+/g, " ")
    .trim()
  return stripped || undefined
}

function allergenName(a: fhir4.AllergyIntolerance): string {
  const c = a.code
  // Skip the FHIR data-absent-reason coding — it carries no information.
  const realCoding = c?.coding?.find(
    (x) =>
      x.system !==
      "http://terminology.hl7.org/CodeSystem/data-absent-reason",
  )
  return (
    c?.text ??
    realCoding?.display ??
    realCoding?.code ??
    narrativeText(a.text) ??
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
        <ul className="divide-y divide-neutral-100 text-sm">
          {items.map((a) => {
            const reaction = display(a.reaction?.[0]?.manifestation?.[0])
            const severity = a.reaction?.[0]?.severity
            const detail = [reaction, severity].filter(Boolean).join(" · ")
            return (
              <li key={a.id} className="py-1.5 first:pt-0 last:pb-0">
                <div className="font-medium text-[var(--foreground)]">
                  {allergenName(a)}
                </div>
                {detail ? (
                  <div className="text-xs text-[var(--muted)]">{detail}</div>
                ) : null}
              </li>
            )
          })}
        </ul>
      )}
    </Card>
  )
}
