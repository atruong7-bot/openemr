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
    <main className="mx-auto w-full max-w-4xl flex-1 p-6">
      <header className="mb-6 flex items-center justify-between">
        <h1 className="text-xl font-semibold">Patients</h1>
        <form
          action={async () => {
            "use server"
            await signOut({ redirectTo: "/" })
          }}
        >
          <button
            type="submit"
            className="rounded border border-neutral-300 px-3 py-1 text-sm text-neutral-700 hover:bg-neutral-100 dark:border-neutral-600 dark:text-neutral-200 dark:hover:bg-neutral-800"
          >
            Sign out
          </button>
        </form>
      </header>

      {patients.length === 0 ? (
        <p className="text-sm text-neutral-500">No patients found.</p>
      ) : (
        <ul className="divide-y divide-neutral-200 rounded border border-neutral-200 dark:divide-neutral-700 dark:border-neutral-700">
          {patients.map((p) => (
            <li key={p.id}>
              <Link
                href={`/patients/${p.id}`}
                className="flex items-center justify-between gap-4 px-4 py-3 hover:bg-neutral-50 dark:hover:bg-neutral-900"
              >
                <div className="flex flex-col">
                  <span className="font-medium">{nameOf(p)}</span>
                  <span className="text-xs text-neutral-500">
                    {p.birthDate ?? "DOB unknown"} · {p.gender ?? "—"} ·{" "}
                    {p.active ? "active" : "inactive"}
                  </span>
                </div>
                <span className="font-mono text-xs text-neutral-400">
                  {mrnOf(p)}
                </span>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </main>
  )
}
