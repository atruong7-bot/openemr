"""Seed the four W2 demo patients via FHIR POST against a deployed OpenEMR.

Run after a fresh OpenEMR install (or whenever the patient_data table is empty)
to land Chen / Whitaker / Reyes / Kowalski — the four patients whose lab and
intake fixtures live under agent/eval/fixtures/example-documents/.

Uses the agent's existing SMART Backend Services OAuth client (system-scoped).
The client must be registered with `system/Patient.cruds` AND have Enabled +
Is Trusted flipped on in OpenEMR's Admin → System → API Clients.

Usage::

    cd agent
    .venv/bin/python scripts/seed_demo_patients.py

Reads OPENEMR_BASE_URL, OPENEMR_OAUTH_CLIENT_ID, OPENEMR_JWT_KID,
OPENEMR_PRIVATE_KEY_PATH (or _PEM) from environment.

Output:
    Prints a JSON object mapping patient name → FHIR uuid. Saves the same
    map to scripts/last_seed.json so subsequent steps (e.g. eval-case
    rewrite) can pick it up.

Idempotency:
    The script does NOT check whether a patient with the same name already
    exists. Re-running creates duplicates. If you need to re-seed cleanly,
    truncate patient_data first (or delete the duplicates via the OpenEMR UI).
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.tools.openemr_client import get_openemr_client


# Demographics correspond to Byron's example-documents fixtures. Each block
# matches the names that appear in the lab-results / intake-forms file
# basenames (p01-chen, p02-whitaker, p03-reyes, p04-kowalski). DOBs and
# addresses are synthetic but plausible for the clinical narratives implied
# by the fixtures (Chen lipid panel, Whitaker CBC, Reyes A1c, Kowalski CMP).
PATIENTS: list[dict[str, object]] = [
    {
        "key": "chen",
        "fhir": {
            "resourceType": "Patient",
            "active": True,
            "name": [
                {"use": "official", "family": "Chen", "given": ["Margaret"]}
            ],
            "gender": "female",
            "birthDate": "1967-08-14",
            "telecom": [
                {"system": "phone", "value": "415-555-0101", "use": "home"}
            ],
            "address": [
                {
                    "use": "home",
                    "line": ["742 Evergreen Ave"],
                    "city": "San Francisco",
                    "state": "CA",
                    "postalCode": "94110",
                    "country": "US",
                }
            ],
        },
    },
    {
        "key": "whitaker",
        "fhir": {
            "resourceType": "Patient",
            "active": True,
            "name": [
                {"use": "official", "family": "Whitaker", "given": ["James"]}
            ],
            "gender": "male",
            "birthDate": "1955-02-09",
            "telecom": [
                {"system": "phone", "value": "415-555-0102", "use": "home"}
            ],
            "address": [
                {
                    "use": "home",
                    "line": ["88 Marina Blvd"],
                    "city": "San Francisco",
                    "state": "CA",
                    "postalCode": "94123",
                    "country": "US",
                }
            ],
        },
    },
    {
        "key": "reyes",
        "fhir": {
            "resourceType": "Patient",
            "active": True,
            "name": [
                {"use": "official", "family": "Reyes", "given": ["Sofia"]}
            ],
            "gender": "female",
            "birthDate": "1983-12-19",
            "telecom": [
                {"system": "phone", "value": "415-555-0103", "use": "home"}
            ],
            "address": [
                {
                    "use": "home",
                    "line": ["1219 Mission St"],
                    "city": "San Francisco",
                    "state": "CA",
                    "postalCode": "94103",
                    "country": "US",
                }
            ],
        },
    },
    {
        "key": "kowalski",
        "fhir": {
            "resourceType": "Patient",
            "active": True,
            "name": [
                {"use": "official", "family": "Kowalski", "given": ["David"]}
            ],
            "gender": "male",
            "birthDate": "1948-06-30",
            "telecom": [
                {"system": "phone", "value": "415-555-0104", "use": "home"}
            ],
            "address": [
                {
                    "use": "home",
                    "line": ["3401 California St"],
                    "city": "San Francisco",
                    "state": "CA",
                    "postalCode": "94118",
                    "country": "US",
                }
            ],
        },
    },
]


async def main_async() -> int:
    settings = get_settings()
    if not settings.openemr_enabled:
        print(
            "ERROR: OpenEMR is not configured. Need OPENEMR_BASE_URL, "
            "OPENEMR_OAUTH_CLIENT_ID, OPENEMR_JWT_KID, and OPENEMR_PRIVATE_KEY_*."
        )
        return 2

    client = get_openemr_client()
    base = client.base_url
    site = client.site
    fhir_root = f"{base}/apis/{site}/fhir"

    print(
        "==============================================================================\n"
        " Seeding demo patients via FHIR POST\n"
        "==============================================================================\n"
        f"  base:       {base}\n"
        f"  site:       {site}\n"
        f"  client_id:  {settings.openemr_oauth_client_id[:12]}...\n"
        f"  jwt_kid:    {settings.openemr_jwt_kid}\n"
        f"  patients:   {[p['key'] for p in PATIENTS]}\n"
    )

    # Verify token issuance once before iterating; surfaces auth failure with
    # one clear error rather than four.
    try:
        await client.get_token()
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL: cannot acquire OAuth token: {exc}")
        return 3
    print("  token:      issued OK\n")

    # We post directly via httpx — the W1 OpenEMRClient.request_json is read-
    # only (caches GETs and unwraps JSON); for POST we want raw control over
    # body/headers and to inspect response.headers["Location"] for the new
    # resource id.
    headers = {
        "Authorization": f"Bearer {await client.get_token()}",
        "Content-Type": "application/fhir+json",
        "Accept": "application/fhir+json",
    }

    seeded: dict[str, dict[str, str]] = {}
    failures: list[str] = []

    async with httpx.AsyncClient(timeout=30.0) as http:
        for pat in PATIENTS:
            key = pat["key"]
            body = pat["fhir"]
            url = f"{fhir_root}/Patient"
            print(f"POST {url}  ({key})")
            try:
                resp = await http.post(url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                failures.append(f"{key}: network error {exc}")
                print(f"  -> network error: {exc}")
                continue

            if resp.status_code in (200, 201):
                # FHIR POST conventionally returns 201 with Location header,
                # but OpenEMR's Patient POST sometimes returns 200 with an
                # empty body and no Location. In that case we recover the
                # uuid by searching FHIR for the name+DOB we just posted.
                location = resp.headers.get("Location") or resp.headers.get("location") or ""
                try:
                    payload = resp.json()
                except Exception:  # noqa: BLE001
                    payload = {}
                fhir_id = payload.get("id") or _extract_id_from_location(location)
                if not fhir_id:
                    fhir_id = await _recover_id_by_search(http, fhir_root, headers, body)
                if not fhir_id:
                    failures.append(f"{key}: 200/201 with no id and search recovery failed")
                    print(f"  -> {resp.status_code} but could not recover uuid")
                    continue
                seeded[str(key)] = {
                    "fhir_uuid": fhir_id,
                    "name": _display_name(body),
                    "dob": body.get("birthDate") if isinstance(body, dict) else None,
                    "gender": body.get("gender") if isinstance(body, dict) else None,
                    "location": location,
                }
                print(f"  -> {resp.status_code}  fhir_uuid={fhir_id}")
            else:
                snippet = resp.text[:300].replace("\n", " ")
                failures.append(f"{key}: HTTP {resp.status_code} {snippet}")
                print(f"  -> HTTP {resp.status_code}: {snippet}")


async def _recover_id_by_search(
    http: httpx.AsyncClient,
    fhir_root: str,
    headers: dict[str, str],
    body: dict[str, object],
) -> str:
    """Recover the FHIR uuid of a just-created Patient by searching for its
    family + given + birthdate. Used when OpenEMR's POST response is empty.
    """
    if not isinstance(body, dict):
        return ""
    names = body.get("name") or []
    if not isinstance(names, list) or not names or not isinstance(names[0], dict):
        return ""
    family = names[0].get("family") or ""
    given_list = names[0].get("given") or []
    given = given_list[0] if isinstance(given_list, list) and given_list else ""
    birth = body.get("birthDate") or ""
    if not (family and given and birth):
        return ""
    params = {"family": family, "given": given, "birthdate": birth}
    try:
        r = await http.get(f"{fhir_root}/Patient", params=params, headers=headers)
        if r.status_code != 200:
            return ""
        bundle = r.json()
        for entry in bundle.get("entry") or []:
            res = entry.get("resource") or {}
            if (
                res.get("resourceType") == "Patient"
                and res.get("id")
                and (res.get("birthDate") == birth)
            ):
                return res["id"]
    except Exception:  # noqa: BLE001
        return ""
    return ""

    print()
    print("------------------------------------------------------------------")
    if seeded:
        print("Seeded patients:")
        for k, info in seeded.items():
            print(f"  {k:10s} {info['name']:24s} fhir_uuid={info['fhir_uuid']}")
    if failures:
        print("Failures:")
        for f in failures:
            print(f"  - {f}")

    out_path = Path(__file__).parent / "last_seed.json"
    out_path.write_text(json.dumps(seeded, indent=2))
    print(f"\nWrote {out_path}")

    return 0 if not failures else 1


def _display_name(fhir_patient: dict[str, object]) -> str:
    names = fhir_patient.get("name") or []
    if isinstance(names, list) and names:
        n = names[0]
        if isinstance(n, dict):
            given = " ".join(n.get("given") or [])
            family = n.get("family") or ""
            return f"{given} {family}".strip()
    return "?"


def _extract_id_from_location(location: str) -> str:
    """Pull the resource id off the end of a Location URL.

    OpenEMR returns either:
        Location: <base>/apis/default/fhir/Patient/<uuid>
        Location: Patient/<uuid>
    """
    if not location:
        return ""
    # Strip query/fragment, take last path segment.
    no_qs = location.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    return no_qs.rsplit("/", 1)[-1]


if __name__ == "__main__":
    sys.exit(asyncio.run(main_async()))
