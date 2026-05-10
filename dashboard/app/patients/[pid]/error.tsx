"use client"

/**
 * Route-level error boundary for /patients/[pid]. Triggers a fresh sign-in
 * when an FHIR 401 (or any other server-component error) bubbles up past
 * the per-card boundaries. This keeps the "click chip in OpenEMR → land
 * on patient chart" flow from ever showing a generic Next.js error page
 * even when the cached session token has gone stale (e.g. the OAuth client
 * was disabled or scopes changed since the session was issued).
 */
import { signIn } from "next-auth/react"
import { useEffect } from "react"
import { useParams } from "next/navigation"

export default function PatientPageError({
  error,
  reset,
}: {
  error: Error & { digest?: string }
  reset: () => void
}) {
  const params = useParams<{ pid: string }>()
  const pid = params?.pid

  useEffect(() => {
    console.error("PatientPage error:", error)
  }, [error])

  return (
    <main className="mx-auto flex max-w-md flex-1 flex-col items-center justify-center gap-4 p-8 text-center">
      <h1 className="text-lg font-semibold text-[var(--foreground)]">
        Couldn&apos;t load this chart
      </h1>
      <p className="text-sm text-[var(--muted)]">
        Your session may have expired. Sign in again to refresh access to
        OpenEMR&apos;s FHIR data.
      </p>
      <div className="flex gap-2">
        <button
          type="button"
          onClick={() =>
            signIn("openemr", {
              callbackUrl: pid ? `/patients/${pid}` : "/patients",
            })
          }
          className="rounded-md bg-[var(--primary)] px-4 py-2 text-sm font-medium text-white hover:bg-[var(--primary-light)]"
        >
          Re-authenticate
        </button>
        <button
          type="button"
          onClick={reset}
          className="rounded-md border border-[var(--border)] px-4 py-2 text-sm text-[var(--muted)] hover:bg-[var(--code-bg)]"
        >
          Retry
        </button>
      </div>
    </main>
  )
}
