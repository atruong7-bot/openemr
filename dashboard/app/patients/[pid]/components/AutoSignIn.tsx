"use client"

import { signIn } from "next-auth/react"
import { useEffect } from "react"

/**
 * Triggers a fresh OAuth sign-in immediately on mount and redirects
 * back to the deep-link target on success. Used by the patient page
 * when the server-side session check finds a missing or stale session
 * (e.g. session.error = RefreshAccessTokenError because the OAuth
 * client was changed on the OpenEMR side).
 *
 * Client-side because NextAuth v5's signIn() helper does a proper
 * CSRF-tokened POST to /api/auth/signin — the only legitimate way to
 * initiate the OAuth flow in v5. Server components can't write
 * cookies; route handlers calling signIn() throw UnknownAction
 * because v5 routes signin via POST not GET. Client-side signIn()
 * is the supported pattern.
 *
 * Renders a brief "Signing in…" message while the redirect fires.
 */
export function AutoSignIn({ callbackUrl }: { callbackUrl: string }) {
  useEffect(() => {
    void signIn("openemr", { callbackUrl })
  }, [callbackUrl])

  return (
    <main className="mx-auto flex max-w-md flex-1 flex-col items-center justify-center gap-3 p-8 text-center">
      <div className="h-8 w-8 animate-spin rounded-full border-2 border-[var(--border)] border-t-[var(--primary)]" />
      <p className="text-sm text-[var(--muted)]">Signing you in…</p>
    </main>
  )
}
