import Link from "next/link"
import { redirect } from "next/navigation"
import { auth, signOut } from "@/lib/auth"
import { bundleEntries, fhirSearch } from "@/lib/fhir"

function nameOf(p: fhir4.Patient): string {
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
  return id?.value ?? p.id ?? ""
}

export default async function PatientsPage() {
  const session = await auth()
  if (!session?.accessToken) {
    redirect("/")
  }

  const bundle = await fhirSearch("Patient", { _count: 50 })
  const patients = bundleEntries<fhir4.Patient>(bundle, "Patient")

  return (
    <main className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-4 sm:px-6">
      <header className="mb-4 flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold text-[var(--foreground)]">
            Patients
          </h1>
          <p className="text-xs text-[var(--muted)]">
            {patients.length} patient{patients.length === 1 ? "" : "s"}
          </p>
        </div>
        <form
          action={async () => {
            "use server"
            await signOut({ redirectTo: "/" })
          }}
        >
          <button
            type="submit"
            className="rounded border border-[var(--border)] bg-[var(--surface)] px-3 py-1 text-sm text-[var(--muted)] hover:bg-[var(--code-bg)] hover:text-[var(--foreground)]"
          >
            Sign out
          </button>
        </form>
      </header>

      {patients.length === 0 ? (
        <p className="text-sm italic text-[var(--muted)]">No patients found.</p>
      ) : (
        <section className="rounded-md border border-[var(--border)] bg-[var(--surface)] shadow-sm overflow-hidden">
          <table className="w-full text-sm">
            <thead className="bg-[var(--code-bg)] text-[10px] uppercase tracking-wide text-[var(--muted)]">
              <tr>
                <th className="text-left font-semibold px-4 py-2.5">Name</th>
                <th className="text-left font-semibold px-4 py-2.5">DOB</th>
                <th className="text-left font-semibold px-4 py-2.5">Sex</th>
                <th className="text-left font-semibold px-4 py-2.5">Status</th>
                <th className="text-right font-semibold px-4 py-2.5">MRN</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-100">
              {patients.map((p) => (
                <tr key={p.id} className="hover:bg-[var(--code-bg)]">
                  <td className="px-4 py-2">
                    <Link
                      href={`/patients/${p.id}`}
                      className="font-medium text-[var(--primary)] hover:underline"
                    >
                      {nameOf(p)}
                    </Link>
                  </td>
                  <td className="px-4 py-2 text-[var(--muted)]">
                    {p.birthDate ?? "—"}
                  </td>
                  <td className="px-4 py-2 text-[var(--muted)]">
                    {p.gender ?? "—"}
                  </td>
                  <td className="px-4 py-2">
                    <span
                      className={
                        "rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide " +
                        (p.active === false
                          ? "bg-neutral-200 text-neutral-700"
                          : "bg-green-100 text-green-800")
                      }
                    >
                      {p.active === false ? "Inactive" : "Active"}
                    </span>
                  </td>
                  <td className="px-4 py-2 font-mono text-xs text-right text-[var(--muted)]">
                    {mrnOf(p)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </main>
  )
}
