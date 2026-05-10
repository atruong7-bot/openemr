import { Suspense } from "react"
import Link from "next/link"
import { auth, signIn } from "@/lib/auth"
import { PatientHeader } from "./components/PatientHeader"
import { AllergiesCard } from "./components/AllergiesCard"
import { ProblemListCard } from "./components/ProblemListCard"
import { MedicationsCard } from "./components/MedicationsCard"
import { PrescriptionsCard } from "./components/PrescriptionsCard"
import { CareTeamCard } from "./components/CareTeamCard"
import { EncountersCard } from "./components/EncountersCard"

export default async function PatientPage({
 params,
}: {
 params: Promise<{ pid: string }>
}) {
 const { pid } = await params
 const session = await auth()
 if (!session?.accessToken) {
   // Deep-link preservation: when the user lands here unauthenticated
   // (typical when arriving via OpenEMR's "Open in Modern Dashboard"
   // chip in a fresh browser session), kick off OAuth with redirectTo
   // pointing back at THIS patient's page so post-auth they land on
   // the chart they came in for, not the patient list.
   await signIn("openemr", { redirectTo: `/patients/${pid}` })
 }

 return (
 <main className="mx-auto w-full max-w-6xl flex-1 p-6">
 <nav className="mb-4 text-sm">
 <Link
 href="/patients"
 className="text-neutral-500 hover:text-neutral-900"
 >
 ← All patients
 </Link>
 </nav>

 <Suspense fallback={<HeaderSkeleton />}>
 <PatientHeader pid={pid} />
 </Suspense>

 <div className="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2">
 <Suspense fallback={<CardSkeleton title="Allergies" />}>
 <AllergiesCard pid={pid} />
 </Suspense>
 <Suspense fallback={<CardSkeleton title="Problem List" />}>
 <ProblemListCard pid={pid} />
 </Suspense>
 <Suspense fallback={<CardSkeleton title="Medications" />}>
 <MedicationsCard pid={pid} />
 </Suspense>
 <Suspense fallback={<CardSkeleton title="Prescriptions" />}>
 <PrescriptionsCard pid={pid} />
 </Suspense>
 <Suspense fallback={<CardSkeleton title="Care Team" />}>
 <CareTeamCard pid={pid} />
 </Suspense>
 <Suspense fallback={<CardSkeleton title="Encounters" />}>
 <EncountersCard pid={pid} />
 </Suspense>
 </div>
 </main>
 )
}

function HeaderSkeleton() {
 return (
 <div className="h-20 animate-pulse rounded border border-neutral-200 bg-neutral-50 " />
 )
}

function CardSkeleton({ title }: { title: string }) {
 return (
 <div className="rounded border border-neutral-200 p-4 ">
 <h2 className="mb-3 text-sm font-semibold text-neutral-500">{title}</h2>
 <div className="h-24 animate-pulse rounded bg-neutral-100 " />
 </div>
 )
}
