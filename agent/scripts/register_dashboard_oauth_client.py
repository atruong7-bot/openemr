"""Register the Next.js patient dashboard as an Authorization-Code + PKCE client.

This is the dashboard equivalent of ``register_oauth_client.py``. The agent uses
SMART Backend Services (client_credentials + JWKS + ``system/*`` scopes); the
dashboard uses an interactive Authorization-Code grant with PKCE +
``user/*`` scopes. Different grant type, different scope class, different
redirect URI — so the two clients cannot be shared.

Usage::

    cd agent
    .venv/bin/python scripts/register_dashboard_oauth_client.py \\
        --openemr https://openemr-production-6c45.up.railway.app \\
        --redirect-uri http://localhost:3000/api/auth/callback/openemr \\
        --redirect-uri https://<dashboard-host>/api/auth/callback/openemr

Multiple ``--redirect-uri`` flags are supported; pass at least the local-dev
URL and the deployed-Railway URL so a single client works for both. The script
writes the registration response to ``agent/scripts/last_dashboard_registration.json``
(gitignored) and prints the issued ``client_id``.

After registration, you still need to flip ``is_enabled = 1`` and
``is_trusted = 1`` on the new client row via OpenEMR Admin → System →
API Clients. There is no API for those flags; the script prints the
follow-up steps so you don't forget.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

import httpx


DEFAULT_SCOPES = (
    "openid fhirUser offline_access "
    "user/Patient.read "
    "user/AllergyIntolerance.read "
    "user/Condition.read "
    "user/MedicationRequest.read "
    "user/MedicationDispense.read "
    "user/CareTeam.read "
    "user/Encounter.read "
    "user/Observation.read"
)


def _build_body(*, scope: str, redirect_uris: list[str]) -> dict:
    # OpenEMR requires a *confidential* client for `user/*` and `system/*`
    # scopes (security rule in src/RestControllers/AuthorizationController.php).
    # We register as a confidential web client (client_secret_basic) and use
    # PKCE on top of that — the secret stays server-side in Next.js (NextAuth
    # keeps it out of the browser bundle).
    return {
        "application_type": "private",
        "client_name": "OpenEMR Patient Dashboard (Next.js)",
        "redirect_uris": redirect_uris,
        "token_endpoint_auth_method": "client_secret_basic",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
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
    resp = httpx.post(
        url,
        json=body,
        headers={"Content-Type": "application/json"},
        timeout=timeout,
    )
    try:
        payload: dict | str = resp.json()
    except json.JSONDecodeError:
        payload = resp.text
    return resp.status_code, payload


def _print_followup(client_id: str, openemr: str) -> None:
    print()
    print("Next steps (manual — script will not run these for you):")
    print()
    print(f"  1. Sign in to {openemr} as admin and open")
    print("     Admin → System → API Clients.")
    print()
    print(f"  2. Find 'OpenEMR Patient Dashboard (Next.js)' (id={client_id}) and:")
    print("       • flip 'Enabled' to Yes")
    print("       • flip 'Is Trusted' to Yes  ← skips the per-launch consent screen")
    print()
    print("  3. Set the dashboard env vars (locally in dashboard/.env.local and")
    print("     on the Railway dashboard service):")
    print()
    print(f"       OPENEMR_OAUTH_CLIENT_ID={client_id}")
    print(f"       OPENEMR_OAUTH_CLIENT_SECRET=<the client_secret printed above>")
    print(f"       OPENEMR_BASE_URL={openemr}")
    print(f"       NEXTAUTH_URL=<this dashboard's host>  # http://localhost:3000 in dev")
    print(f"       NEXTAUTH_SECRET=$(openssl rand -base64 32)")
    print()
    print("     The client_secret never leaves the Next.js server runtime.")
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
        "--scopes",
        default=DEFAULT_SCOPES,
        help="Space-separated OAuth scopes to register.",
    )
    parser.add_argument(
        "--redirect-uri",
        action="append",
        default=None,
        help=(
            "Redirect URI to register. May be passed multiple times — pass both "
            "the local-dev URL and the deployed URL so a single client works for "
            "both. Default: http://localhost:3000/api/auth/callback/openemr."
        ),
    )
    args = parser.parse_args()

    if not args.openemr:
        print("error: --openemr is required (or set OPENEMR_BASE_URL).", file=sys.stderr)
        return 2

    redirect_uris = args.redirect_uri or [
        "http://localhost:3000/api/auth/callback/openemr"
    ]

    print("=" * 72)
    print(" Authorization-Code + PKCE dynamic registration (dashboard)")
    print("=" * 72)
    print(f"  openemr:        {args.openemr}")
    print(f"  site:           {args.site}")
    print(f"  scopes:         {args.scopes}")
    print(f"  redirect_uris:  {redirect_uris}")
    print()

    body = _build_body(scope=args.scopes, redirect_uris=redirect_uris)
    print(f"POST {args.openemr.rstrip('/')}/oauth2/{args.site}/registration")
    try:
        status, payload = _post_register(args.openemr, args.site, body)
    except httpx.HTTPError as exc:
        print(f"FAIL: HTTP transport error — {exc}", file=sys.stderr)
        return 4

    out_path = pathlib.Path(__file__).resolve().parent / "last_dashboard_registration.json"
    out_path.write_text(json.dumps({"status": status, "response": payload}, indent=2))
    print(f"  → response saved to {out_path}")

    if status >= 400:
        print(f"  HTTP {status}")
        print(
            "  body:  "
            + (json.dumps(payload, indent=2) if isinstance(payload, dict) else str(payload))
        )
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
