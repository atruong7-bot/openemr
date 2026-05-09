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
          {items.map((a) => (
            <li
              key={a.id}
              className="flex items-baseline justify-between gap-3"
            >
              <span className="font-medium">{display(a.code)}</span>
              <span className="text-xs text-neutral-500">
                {display(a.reaction?.[0]?.manifestation?.[0])}
                {a.reaction?.[0]?.severity
                  ? ` · ${a.reaction[0].severity}`
                  : ""}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
