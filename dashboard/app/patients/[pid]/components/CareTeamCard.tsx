import { bundleEntries, fhirSearch } from "@/lib/fhir"
import { Card, EmptyRow } from "./Card"

function memberName(p: fhir4.CareTeamParticipant): string {
  return p.member?.display ?? p.member?.reference ?? "—"
}

function memberRole(p: fhir4.CareTeamParticipant): string {
  const r = p.role?.[0]
  return (
    r?.text ??
    r?.coding?.find((c) => c.display)?.display ??
    r?.coding?.[0]?.code ??
    ""
  )
}

export async function CareTeamCard({ pid }: { pid: string }) {
  const bundle = await fhirSearch("CareTeam", { patient: pid })
  const teams = bundleEntries<fhir4.CareTeam>(bundle, "CareTeam")
  const members = teams.flatMap((t) => t.participant ?? [])

  return (
    <Card title="Care Team">
      {members.length === 0 ? (
        <EmptyRow />
      ) : (
        <ul className="space-y-1 text-sm">
          {members.map((p, i) => (
            <li
              key={i}
              className="flex items-baseline justify-between gap-3"
            >
              <span className="font-medium">{memberName(p)}</span>
              <span className="text-xs text-neutral-500">{memberRole(p)}</span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
