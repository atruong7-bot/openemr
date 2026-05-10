import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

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
