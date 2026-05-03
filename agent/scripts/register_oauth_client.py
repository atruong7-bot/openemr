"""Register the agent as a SMART Backend Services client against a deployed OpenEMR.

This is the script the operator runs after deploying both services and before
the agent can fetch any FHIR data. It POSTs to OpenEMR's dynamic-registration
endpoint with the agent's JWKS embedded inline, then prints the issued
client_id so it can be wired into the agent's environment.

Failure modes this script is built to make obvious:

  * "invalid_scope" — OpenEMR rejected one or more scopes. With ``--bisect``
    we re-register one scope at a time so the operator sees exactly which
    scope is rejected (almost always means ``rest_system_scopes_api`` or
    ``rest_fhir_api`` is off in OpenEMR's Globals).
  * Network/HTTP errors — printed verbatim with status + body.
  * JWKS path missing — fail fast with a usable message.

Usage::

    cd agent
    .venv/bin/python scripts/register_oauth_client.py \\
        --openemr https://your-openemr.up.railway.app \\
        --jwks keys/jwks.json

If ``--openemr`` is omitted, the script reads ``OPENEMR_BASE_URL`` from the
environment (so ``.env`` works). Same for ``--site`` (``OPENEMR_SITE``,
default ``default``) and ``--scopes`` (``OPENEMR_OAUTH_SCOPES``).

The full registration response is written to
``agent/scripts/last_registration.json`` (gitignored). Nothing is mutated on
the agent service automatically — the script prints the env var the operator
needs to set so changes are explicit and auditable.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

import httpx


DEFAULT_SCOPES = (
    "api:fhir "
    "system/Patient.read "
    "system/Encounter.read "
    "system/Observation.read "
    "system/AllergyIntolerance.read "
    "system/MedicationRequest.read"
)


def _build_body(*, jwks: dict, scope: str, redirect_uris: list[str]) -> dict:
    return {
        "application_type": "private",
        "client_name": "Clinical Co-Pilot Agent",
        "redirect_uris": redirect_uris,
        "token_endpoint_auth_method": "private_key_jwt",
        "grant_types": ["client_credentials"],
        "jwks": jwks,
        "scope": scope,
    }


def _post_register(
    openemr: str,
    site: str,
    body: dict,
    *,
    timeout: float = 30.0,
) -> tuple[int, dict | str]:
    url = f"{openemr.rstrip('/')}/oauth2/{site}/registration"
    resp = httpx.post(url, json=body, headers={"Content-Type": "application/json"}, timeout=timeout)
    try:
        payload: dict | str = resp.json()
    except json.JSONDecodeError:
        payload = resp.text
    return resp.status_code, payload


def _is_invalid_scope(payload: dict | str) -> bool:
    return isinstance(payload, dict) and payload.get("error") == "invalid_scope"


def _bisect_scopes(
    openemr: str,
    site: str,
    jwks: dict,
    scopes: list[str],
    redirect_uris: list[str],
) -> list[str]:
    """Re-register one scope at a time. Return the list of scopes that the
    server accepts. Side-effect: prints a per-scope verdict.
    """
    print()
    print("─" * 72)
    print("  Bisecting scopes (one registration per scope; each is independent)")
    print("─" * 72)
    accepted: list[str] = []
    for scope in scopes:
        body = _build_body(jwks=jwks, scope=scope, redirect_uris=redirect_uris)
        status, payload = _post_register(openemr, site, body)
        ok = status < 400
        marker = "ACCEPTED" if ok else "REJECTED"
        detail = ""
        if not ok and isinstance(payload, dict):
            detail = f" — {payload.get('error')}: {payload.get('error_description', '')[:80]}"
        print(f"  [{marker:8}]  {scope}{detail}")
        if ok:
            accepted.append(scope)
    print("─" * 72)
    return accepted


def _print_followup(client_id: str, openemr: str) -> None:
    print()
    print("Next steps (manual — script will not run these for you):")
    print()
    print(f"  1. Sign in to {openemr} as admin and open")
    print("     Admin → System → API Clients.")
    print()
    print(f"  2. Find the client just registered (id={client_id}) and:")
    print("       • flip 'Enabled' to Yes")
    print("       • flip 'Is Trusted' to Yes  ← required for system/* scopes")
    print()
    print("  3. Set the agent service env var on Railway (or in agent/.env):")
    print()
    print(f"       OPENEMR_OAUTH_CLIENT_ID={client_id}")
    print()
    print("     The agent reads this on startup; restart the agent service")
    print("     after setting it.")
    print()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--openemr",
        default=os.environ.get("OPENEMR_BASE_URL", ""),
        help="OpenEMR base URL (no trailing slash). Falls back to $OPENEMR_BASE_URL.",
    )
    parser.add_argument(
        "--site",
        default=os.environ.get("OPENEMR_SITE", "default"),
        help="OpenEMR site name. Default: %(default)s.",
    )
    parser.add_argument(
        "--jwks",
        default=str(pathlib.Path(__file__).resolve().parent.parent / "keys" / "jwks.json"),
        help="Path to the agent's JWKS (public-keys-only JSON file).",
    )
    parser.add_argument(
        "--scopes",
        default=os.environ.get("OPENEMR_OAUTH_SCOPES", DEFAULT_SCOPES),
        help="Space-separated OAuth scopes to register.",
    )
    parser.add_argument(
        "--redirect-uri",
        action="append",
        default=None,
        help=(
            "Redirect URI to register. May be passed multiple times. Required for "
            "the registration request even on a backend-only client. Defaults to "
            "https://localhost/oauth/callback if omitted."
        ),
    )
    parser.add_argument(
        "--bisect",
        action="store_true",
        help="On invalid_scope, re-register one scope at a time to identify the rejected one.",
    )
    args = parser.parse_args()

    if not args.openemr:
        print("error: --openemr is required (or set OPENEMR_BASE_URL).", file=sys.stderr)
        return 2

    jwks_path = pathlib.Path(args.jwks)
    if not jwks_path.exists():
        print(f"error: jwks file not found at {jwks_path}", file=sys.stderr)
        print("       generate one with: python scripts/generate_keypair.py", file=sys.stderr)
        return 2
    try:
        jwks = json.loads(jwks_path.read_text())
    except json.JSONDecodeError as exc:
        print(f"error: jwks file is not valid JSON: {exc}", file=sys.stderr)
        return 2

    scope_list = [s for s in args.scopes.split() if s]
    redirect_uris = args.redirect_uri or ["https://localhost/oauth/callback"]

    print("=" * 72)
    print(" SMART Backend Services dynamic registration")
    print("=" * 72)
    print(f"  openemr:        {args.openemr}")
    print(f"  site:           {args.site}")
    print(f"  jwks:           {jwks_path} ({len(jwks.get('keys', []))} key(s))")
    print(f"  scopes ({len(scope_list)}):     {args.scopes}")
    print(f"  redirect_uris:  {redirect_uris}")
    print()

    body = _build_body(jwks=jwks, scope=args.scopes, redirect_uris=redirect_uris)
    print(f"POST {args.openemr.rstrip('/')}/oauth2/{args.site}/registration")
    try:
        status, payload = _post_register(args.openemr, args.site, body)
    except httpx.HTTPError as exc:
        print(f"FAIL: HTTP transport error — {exc}", file=sys.stderr)
        return 4

    out_path = pathlib.Path(__file__).resolve().parent / "last_registration.json"
    out_path.write_text(json.dumps({"status": status, "response": payload}, indent=2))
    print(f"  → response saved to {out_path}")

    if status >= 400:
        print(f"  HTTP {status}")
        print(f"  body:  {json.dumps(payload, indent=2) if isinstance(payload, dict) else payload}")

        if _is_invalid_scope(payload):
            print()
            print("Diagnosis: OpenEMR rejected one or more requested scopes.")
            print("  Most common cause: the FHIR/system-scopes Globals are off.")
            print("  In OpenEMR Admin → Globals → Connectors, set both to Yes:")
            print("    • 'Enable OpenEMR Standard FHIR REST API'  (rest_fhir_api)")
            print("    • 'Enable OpenEMR System Scopes'           (rest_system_scopes_api)")
            print("  Then re-run this script.")
            if args.bisect:
                accepted = _bisect_scopes(args.openemr, args.site, jwks, scope_list, redirect_uris)
                if accepted:
                    print()
                    print(f"  Server accepts these scopes today: {' '.join(accepted)}")
                    print("  Server rejects:                    "
                          f"{' '.join(s for s in scope_list if s not in accepted)}")
                else:
                    print()
                    print("  Server rejected every scope individually — FHIR is likely disabled.")
            else:
                print("  Re-run with --bisect to identify the specific rejected scope(s).")
        return 5

    if not isinstance(payload, dict):
        print("error: registration succeeded but response was not JSON; aborting.", file=sys.stderr)
        return 6

    client_id = payload.get("client_id") or payload.get("clientId")
    if not client_id:
        print("error: registration succeeded but no client_id in response.", file=sys.stderr)
        print(json.dumps(payload, indent=2), file=sys.stderr)
        return 6

    print()
    print(f"OK  client_id: {client_id}")
    _print_followup(client_id, args.openemr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
