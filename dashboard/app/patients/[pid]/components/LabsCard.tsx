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

/**
 * Strip XHTML wrapper tags from a FHIR Narrative div and return the inner
 * text. OpenEMR's FHIR layer sometimes returns Observation.code.coding
 * as data-absent-reason "unknown" (when procedure_result.result_code is
 * empty) but puts the human-readable test name in resource.text.div as
 * embedded XHTML — same pattern AllergyIntolerance uses.
 */
function narrativeText(text: fhir4.Narrative | undefined): string | undefined {
  const div = text?.div
  if (!div) return undefined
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

function testName(o: fhir4.Observation): string {
  const c = o.code
  // Skip the data-absent-reason coding the way AllergiesCard does.
  const realCoding = c?.coding?.find(
    (x) =>
      x.system !==
      "http://terminology.hl7.org/CodeSystem/data-absent-reason",
  )
  return (
    c?.text ??
    realCoding?.display ??
    realCoding?.code ??
    narrativeText(o.text) ??
    "(unspecified)"
  )
}

function valueOf(o: fhir4.Observation): string {
  if (o.valueQuantity) {
    const v = o.valueQuantity.value
    const u = o.valueQuantity.unit ?? ""
    if (v !== undefined) return `${v}${u ? " " + u : ""}`
  }
  if (o.valueString) return o.valueString
  if (o.valueCodeableConcept) return display(o.valueCodeableConcept)
  return "—"
}

function flagOf(o: fhir4.Observation): { label: string; color: string } | null {
  const interp = o.interpretation?.[0]?.coding?.[0]?.code
  if (!interp) return null
  switch (interp.toUpperCase()) {
    case "H":
    case "HH":
      return { label: "High", color: "text-red-700 bg-red-50" }
    case "L":
    case "LL":
      return { label: "Low", color: "text-amber-700 bg-amber-50" }
    case "N":
      return { label: "Normal", color: "text-green-700 bg-green-50" }
    default:
      return { label: interp, color: "text-neutral-600 bg-neutral-100" }
  }
}

function dateOf(o: fhir4.Observation): string {
  return (
    o.effectiveDateTime?.slice(0, 10) ??
    o.effectivePeriod?.start?.slice(0, 10) ??
    o.issued?.slice(0, 10) ??
    "—"
  )
}

export async function LabsCard({ pid }: { pid: string }) {
  // FHIR Observation with category=laboratory returns rows from OpenEMR's
  // procedure_result table — same data the agent's W2 lab-PDF extraction
  // pipeline persists via ProcedureService::insert().
  const bundle = await fhirSearch("Observation", {
    patient: pid,
    category: "laboratory",
    _sort: "-date",
    _count: 20,
  })
  const items = bundleEntries<fhir4.Observation>(bundle, "Observation")

  return (
    <Card title="Labs">
      {items.length === 0 ? (
        <EmptyRow />
      ) : (
        <table className="w-full text-sm">
          <thead>
            <tr className="text-[10px] uppercase tracking-wide text-[var(--muted)] border-b border-neutral-100">
              <th className="text-left font-semibold pb-1.5">Date</th>
              <th className="text-left font-semibold pb-1.5">Test</th>
              <th className="text-left font-semibold pb-1.5">Value</th>
              <th className="text-right font-semibold pb-1.5">Flag</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100">
            {items.map((o) => {
              const flag = flagOf(o)
              return (
                <tr key={o.id}>
                  <td className="py-1.5 font-mono text-xs text-[var(--muted)]">
                    {dateOf(o)}
                  </td>
                  <td className="py-1.5 font-medium text-[var(--foreground)]">
                    {testName(o)}
                  </td>
                  <td className="py-1.5 text-[var(--foreground)]">
                    {valueOf(o)}
                  </td>
                  <td className="py-1.5 text-right">
                    {flag ? (
                      <span
                        className={
                          "rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide " +
                          flag.color
                        }
                      >
                        {flag.label}
                      </span>
                    ) : null}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      )}
    </Card>
  )
}
