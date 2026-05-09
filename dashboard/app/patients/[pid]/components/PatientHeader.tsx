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

export async function PatientHeader({ pid }: { pid: string }) {
  const p = await fhirRead<fhir4.Patient>("Patient", pid)
  return (
    <section className="rounded border border-neutral-200 bg-neutral-50 p-4 dark:border-neutral-700 dark:bg-neutral-900">
      <h1 className="text-2xl font-semibold">{fullName(p)}</h1>
      <dl className="mt-2 grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-4">
        <Field label="DOB" value={p.birthDate} />
        <Field label="Sex" value={p.gender} />
        <Field label="MRN" value={mrnOf(p)} mono />
        <Field
          label="Status"
          value={p.active === false ? "inactive" : "active"}
        />
      </dl>
    </section>
  )
}

function Field({
  label,
  value,
  mono,
}: {
  label: string
  value: string | undefined
  mono?: boolean
}) {
  return (
    <div className="flex flex-col">
      <dt className="text-xs uppercase tracking-wide text-neutral-500">
        {label}
      </dt>
      <dd className={mono ? "font-mono text-sm" : "text-sm"}>{value ?? "—"}</dd>
    </div>
  )
}
