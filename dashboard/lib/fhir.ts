import { auth } from "@/lib/auth"

export class FhirError extends Error {
  constructor(
    public status: number,
    message: string,
    public body?: string,
  ) {
    super(message)
    this.name = "FhirError"
  }
}

const base = () =>
  `${process.env.OPENEMR_BASE_URL}/apis/${process.env.OPENEMR_SITE ?? "default"}/fhir`

async function request<T>(
  path: string,
  params?: Record<string, string | number | undefined>,
): Promise<T> {
  const session = await auth()
  if (!session?.accessToken) {
    throw new FhirError(401, "no access token in session")
  }

  const url = new URL(path.startsWith("/") ? path.slice(1) : path, `${base()}/`)
  if (params) {
    for (const [k, v] of Object.entries(params)) {
      if (v !== undefined && v !== null && v !== "") {
        url.searchParams.set(k, String(v))
      }
    }
  }

  const resp = await fetch(url, {
    headers: {
      Authorization: `Bearer ${session.accessToken}`,
      Accept: "application/fhir+json",
    },
    cache: "no-store",
  })

  if (!resp.ok) {
    const body = await resp.text().catch(() => "")
    throw new FhirError(resp.status, `FHIR ${resp.status} on ${path}`, body)
  }

  return (await resp.json()) as T
}

export async function fhirRead<T extends fhir4.Resource>(
  resourceType: string,
  id: string,
): Promise<T> {
  return request<T>(`${resourceType}/${id}`)
}

export async function fhirSearch(
  resourceType: string,
  params?: Record<string, string | number | undefined>,
): Promise<fhir4.Bundle> {
  return request<fhir4.Bundle>(resourceType, params)
}

/** Pull resources of a single type out of a Bundle, narrowing by `resourceType`. */
export function bundleEntries<T extends fhir4.Resource>(
  bundle: fhir4.Bundle | undefined,
  resourceType: string,
): T[] {
  return (bundle?.entry ?? [])
    .map((e) => e.resource)
    .filter(
      (r): r is T =>
        r !== undefined &&
        (r as { resourceType?: string }).resourceType === resourceType,
    )
}
