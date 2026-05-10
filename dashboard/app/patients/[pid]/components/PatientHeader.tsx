import { fhirRead } from "@/lib/fhir"

function fullName(p: fhir4.Patient): string {
  const n = p.name?.[0]
  if (!n) return "(unnamed)"
  const family = n.family ?? ""
  const given = (n.given ?? []).join(" ")
  return [given, family].filter(Boolean).join(" ") || "(unnamed)"
}

function mrnOf(p: fhir4.Patient): string {
  const id = p.identifier?.find((i) =>
    (i.system ?? "").toLowerCase().includes("openemr") ||
    (i.type?.coding ?? []).some((c) => c.code === "MR"),
  )
  return id?.value ?? p.id ?? "—"
}

function ageFromDob(dob?: string): string {
  if (!dob) return ""
  const birth = new Date(dob)
  if (Number.isNaN(birth.getTime())) return ""
  const now = new Date()
  let age = now.getFullYear() - birth.getFullYear()
  const m = now.getMonth() - birth.getMonth()
  if (m < 0 || (m === 0 && now.getDate() < birth.getDate())) age--
  return `Age ${age}`
}

export async function PatientHeader({ pid }: { pid: string }) {
  const p = await fhirRead<fhir4.Patient>("Patient", pid)
  const inactive = p.active === false
  return (
    <section className="rounded-md border border-[var(--border)] bg-[var(--surface)] shadow-sm">
      <div className="flex items-start justify-between gap-4 px-5 py-3">
        <div className="flex items-center gap-3">
          <div className="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--primary)] text-sm font-semibold text-white">
            {(fullName(p)[0] ?? "?").toUpperCase()}
          </div>
          <div>
            <h1 className="text-lg font-semibold text-[var(--foreground)] leading-tight">
              {fullName(p)}
            </h1>
            <p className="text-xs text-[var(--muted)] mt-0.5">
              DOB: {p.birthDate ?? "—"}
              {ageFromDob(p.birthDate) ? ` · ${ageFromDob(p.birthDate)}` : ""}
              {p.gender ? ` · ${p.gender}` : ""}
            </p>
          </div>
        </div>
        <div className="flex flex-col items-end gap-0.5 text-xs">
          <span className="font-mono text-[var(--muted)]">MRN: {mrnOf(p)}</span>
          <span
            className={
              "rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide " +
              (inactive
                ? "bg-neutral-200 text-neutral-700"
                : "bg-green-100 text-green-800")
            }
          >
            {inactive ? "Inactive" : "Active"}
          </span>
        </div>
      </div>
    </section>
  )
}
