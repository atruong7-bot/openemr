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
        <table className="w-full text-sm">
          <thead>
            <tr className="text-[10px] uppercase tracking-wide text-[var(--muted)] border-b border-neutral-100">
              <th className="text-left font-semibold pb-1.5">Member</th>
              <th className="text-left font-semibold pb-1.5">Role</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-100">
            {members.map((p, i) => (
              <tr key={i}>
                <td className="py-1.5 font-medium text-[var(--foreground)]">
                  {memberName(p)}
                </td>
                <td className="py-1.5 text-xs text-[var(--muted)]">
                  {memberRole(p)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}
