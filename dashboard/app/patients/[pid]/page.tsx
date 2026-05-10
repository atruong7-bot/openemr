import { Suspense } from "react"
import Link from "next/link"
import { redirect } from "next/navigation"
import { auth } from "@/lib/auth"
import { PatientHeader } from "./components/PatientHeader"
import { AllergiesCard } from "./components/AllergiesCard"
import { ProblemListCard } from "./components/ProblemListCard"
import { MedicationsCard } from "./components/MedicationsCard"
import { PrescriptionsCard } from "./components/PrescriptionsCard"
import { CareTeamCard } from "./components/CareTeamCard"
import { LabsCard } from "./components/LabsCard"
import { CardErrorBoundary } from "./components/CardErrorBoundary"

export default async function PatientPage({
  params,
}: {
  params: Promise<{ pid: string }>
}) {
  const { pid } = await params
  const session = await auth()
  // Re-auth on three conditions:
  //   1. No session at all (typical first visit / signed-out user)
  //   2. Session has an `error` flag (e.g., RefreshAccessTokenError —
  //      OpenEMR rejected the refresh; usually because the OAuth client
  //      was disabled on the OpenEMR side after the session was issued)
  //   3. No accessToken in the session
  //
  // Use redirect() to NextAuth's signin route handler instead of
  // calling signIn() directly: server components in Next.js 16 can't
  // write cookies, but signIn() needs to (state/PKCE cookies). The
  // /api/auth/signin/openemr route IS a route handler, so it can.
  if (!session || !session.accessToken || session.error) {
    const callback = encodeURIComponent(`/patients/${pid}`)
    redirect(`/api/auth/signin/openemr?callbackUrl=${callback}`)
  }

  return (
    <main className="mx-auto w-full max-w-[1400px] flex-1 px-4 py-4 sm:px-6">
      <nav className="mb-3 text-sm">
        <Link
          href="/patients"
          className="text-[var(--muted)] hover:text-[var(--primary)]"
        >
          ← All patients
        </Link>
      </nav>

      <Suspense fallback={<HeaderSkeleton />}>
        <PatientHeader pid={pid} />
      </Suspense>

      <div className="mt-4 grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-3">
        <CardErrorBoundary title="Allergies">
          <Suspense fallback={<CardSkeleton title="Allergies" />}>
            <AllergiesCard pid={pid} />
          </Suspense>
        </CardErrorBoundary>
        <CardErrorBoundary title="Problem List">
          <Suspense fallback={<CardSkeleton title="Problem List" />}>
            <ProblemListCard pid={pid} />
          </Suspense>
        </CardErrorBoundary>
        <CardErrorBoundary title="Medications">
          <Suspense fallback={<CardSkeleton title="Medications" />}>
            <MedicationsCard pid={pid} />
          </Suspense>
        </CardErrorBoundary>
        <CardErrorBoundary title="Prescriptions">
          <Suspense fallback={<CardSkeleton title="Prescriptions" />}>
            <PrescriptionsCard pid={pid} />
          </Suspense>
        </CardErrorBoundary>
        <CardErrorBoundary title="Care Team">
          <Suspense fallback={<CardSkeleton title="Care Team" />}>
            <CareTeamCard pid={pid} />
          </Suspense>
        </CardErrorBoundary>
        <CardErrorBoundary title="Labs">
          <Suspense fallback={<CardSkeleton title="Labs" />}>
            <LabsCard pid={pid} />
          </Suspense>
        </CardErrorBoundary>
      </div>
    </main>
  )
}

function HeaderSkeleton() {
  return (
    <div className="h-16 animate-pulse rounded-md border border-[var(--border)] bg-[var(--surface)]" />
  )
}

function CardSkeleton({ title }: { title: string }) {
  return (
    <div className="rounded-md border border-[var(--border)] bg-[var(--surface)]">
      <div className="border-b border-[var(--border)] px-4 py-2.5">
        <h2 className="text-[13px] font-semibold uppercase tracking-wide text-[var(--muted)]">
          {title}
        </h2>
      </div>
      <div className="p-4">
        <div className="h-16 animate-pulse rounded bg-neutral-100" />
      </div>
    </div>
  )
}
