import { NextRequest } from "next/server"
import { signIn } from "@/lib/auth"

/**
 * Re-auth route handler. Server components can detect a stale session
 * (session.error from the JWT callback) but can't call NextAuth's
 * signIn() directly — server components in Next.js 16 can't write
 * cookies. Route handlers CAN.
 *
 * Deep-link preserved via ?to=/patients/{uuid}; NextAuth bounces to
 * OpenEMR's /authorize, then back here, then redirects to the deep
 * link with a fresh session cookie.
 *
 * Used by /patients/[pid]/page.tsx via redirect("/api/relogin?to=...")
 * when it sees session.error or no accessToken.
 */
export async function GET(req: NextRequest) {
  const url = new URL(req.url)
  const to = url.searchParams.get("to") || "/patients"
  // NextAuth's signIn() in a route handler writes the OAuth state
  // cookie, then throws a redirect to OpenEMR's /authorize. The throw
  // is caught by Next's request handler and turned into the response.
  await signIn("openemr", { redirectTo: to })
  // signIn() should always redirect; if it returns, fall back to home.
  return Response.redirect(new URL("/", req.url), 302)
}
