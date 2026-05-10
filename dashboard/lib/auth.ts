import NextAuth, { customFetch, type DefaultSession } from "next-auth"

declare module "next-auth" {
  interface Session {
    accessToken?: string
    error?: "RefreshAccessTokenError"
    user: {
      id?: string
    } & DefaultSession["user"]
  }
}

declare module "@auth/core/jwt" {
  interface JWT {
    accessToken?: string
    refreshToken?: string
    accessTokenExpiresAt?: number
    error?: "RefreshAccessTokenError"
  }
}

const issuer = `${process.env.OPENEMR_BASE_URL}/oauth2/${process.env.OPENEMR_SITE ?? "default"}`

/**
 * OpenEMR's `.well-known/openid-configuration` advertises only
 * `client_secret_post` for `token_endpoint_auth_methods_supported`, but the
 * actual /token endpoint rejects POST-body credentials and challenges with
 * `WWW-Authenticate: Basic realm="OAuth"`. We patch the discovery response
 * to include `client_secret_basic` so oauth4webapi will use Basic auth (which
 * matches what we registered the client with).
 */
const patchedFetch: typeof fetch = async (input, init) => {
  const url = typeof input === "string" ? input : input instanceof URL ? input.toString() : input.url
  const resp = await fetch(input, init)
  if (url.includes("/.well-known/openid-configuration") && resp.ok) {
    const body = await resp.json()
    if (Array.isArray(body.token_endpoint_auth_methods_supported)) {
      if (!body.token_endpoint_auth_methods_supported.includes("client_secret_basic")) {
        body.token_endpoint_auth_methods_supported = [
          "client_secret_basic",
          ...body.token_endpoint_auth_methods_supported,
        ]
      }
    }
    return Response.json(body, { status: resp.status, headers: resp.headers })
  }
  return resp
}

export const { handlers, auth, signIn, signOut } = NextAuth({
  trustHost: true,
  providers: [
    {
      id: "openemr",
      name: "OpenEMR",
      type: "oidc",
      issuer,
      clientId: process.env.OPENEMR_OAUTH_CLIENT_ID,
      clientSecret: process.env.OPENEMR_OAUTH_CLIENT_SECRET,
      authorization: {
        params: {
          scope:
            "openid fhirUser offline_access " +
            "user/Patient.read user/AllergyIntolerance.read user/Condition.read " +
            "user/MedicationRequest.read user/MedicationDispense.read " +
            "user/CareTeam.read user/Encounter.read user/Observation.read",
        },
      },
      // OpenEMR's discovery doc advertises a userinfo endpoint that has no
      // route handler in the OpenEMR PHP code (returns 404). Read user
      // identity from the ID token claims instead, which OpenEMR DOES return
      // on the token response when `openid` scope is granted.
      idToken: true,
      [customFetch]: patchedFetch,
      checks: ["pkce", "state", "nonce"],
      profile(profile) {
        return {
          id: profile.sub as string,
          name:
            (profile.name as string | undefined) ??
            (profile.preferred_username as string | undefined) ??
            null,
          email: (profile.email as string | undefined) ?? null,
        }
      },
    },
  ],
  session: { strategy: "jwt" },
  callbacks: {
    async jwt({ token, account }) {
      if (account) {
        token.accessToken =
          typeof account.access_token === "string"
            ? account.access_token
            : undefined
        token.refreshToken =
          typeof account.refresh_token === "string"
            ? account.refresh_token
            : undefined
        token.accessTokenExpiresAt =
          typeof account.expires_at === "number"
            ? account.expires_at * 1000
            : Date.now() + 55 * 60_000
        return token
      }

      if (
        token.accessTokenExpiresAt &&
        Date.now() < token.accessTokenExpiresAt - 60_000
      ) {
        return token
      }

      if (!token.refreshToken) {
        token.error = "RefreshAccessTokenError"
        return token
      }

      try {
        const tokenUrl = `${issuer}/token`
        const body = new URLSearchParams({
          grant_type: "refresh_token",
          refresh_token: token.refreshToken,
        })
        const basic = Buffer.from(
          `${process.env.OPENEMR_OAUTH_CLIENT_ID}:${process.env.OPENEMR_OAUTH_CLIENT_SECRET}`,
        ).toString("base64")
        const resp = await fetch(tokenUrl, {
          method: "POST",
          headers: {
            "Content-Type": "application/x-www-form-urlencoded",
            Authorization: `Basic ${basic}`,
          },
          body,
        })
        if (!resp.ok) {
          throw new Error(`refresh failed: ${resp.status}`)
        }
        const refreshed = (await resp.json()) as {
          access_token: string
          expires_in?: number
          refresh_token?: string
        }
        token.accessToken = refreshed.access_token
        token.accessTokenExpiresAt =
          Date.now() + (refreshed.expires_in ?? 3300) * 1000
        if (refreshed.refresh_token) {
          token.refreshToken = refreshed.refresh_token
        }
        token.error = undefined
        return token
      } catch {
        token.error = "RefreshAccessTokenError"
        return token
      }
    },
    async session({ session, token }) {
      session.accessToken = token.accessToken
      session.error = token.error
      if (token.sub) session.user.id = token.sub
      return session
    },
  },
})
