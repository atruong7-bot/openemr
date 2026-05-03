"""Smoke-test the SMART Backend Services token request against the live OpenEMR.

Run from agent/ with the venv:

    .venv/bin/python scripts/smoke_test_token.py
    .venv/bin/python scripts/smoke_test_token.py --bisect

Reads all config from .env. Prints the token endpoint response, redacting the
access_token to its first 12 characters for safety. Exits non-zero on failure
so this is CI-runnable.

In ``--bisect`` mode, the token request is repeated once per scope. The output
identifies exactly which scope(s) the OpenEMR token endpoint refuses. Common
cause is that the registered client was not marked Trusted in
``Admin → System → API Clients`` (system/* scopes are filtered out for
non-trusted clients), or the FHIR / system-scope Globals were toggled off.
"""
from __future__ import annotations

import argparse
import asyncio
import pathlib
import sys

# Allow `python scripts/smoke_test_token.py` from agent/ — without this, the
# script's own dir is on sys.path but agent/ is not, so `import app` fails.
_AGENT_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(_AGENT_ROOT))

import httpx  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.tools.openemr_client import (  # noqa: E402
    CLIENT_ASSERTION_TYPE,
    OpenEMRAuthError,
    OpenEMRClient,
)


async def _try_token(client: OpenEMRClient, scope: str) -> tuple[bool, str]:
    """Issue a token request with the given scope string. Return (ok, detail)."""
    try:
        assertion = client._build_client_assertion()
    except OpenEMRAuthError as exc:
        return False, f"jwt_build_failed: {exc}"

    data = {
        "grant_type": "client_credentials",
        "scope": scope,
        "client_assertion_type": CLIENT_ASSERTION_TYPE,
        "client_assertion": assertion,
    }
    try:
        resp = await client._http.post(
            client.token_url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
    except httpx.HTTPError as exc:
        return False, f"network: {exc}"
    if resp.status_code == 200:
        return True, f"ok ({resp.json().get('expires_in', '?')}s)"
    body = resp.text[:200].replace("\n", " ")
    return False, f"HTTP {resp.status_code}: {body}"


async def _bisect(client: OpenEMRClient, scopes: list[str]) -> int:
    print()
    print("─" * 72)
    print("  Bisect: requesting one token per scope")
    print("─" * 72)
    accepted: list[str] = []
    for scope in scopes:
        ok, detail = await _try_token(client, scope)
        marker = "ACCEPTED" if ok else "REJECTED"
        print(f"  [{marker:8}]  {scope:50s}  {detail}")
        if ok:
            accepted.append(scope)
    print("─" * 72)
    if accepted and len(accepted) < len(scopes):
        print(f"  Accepted: {' '.join(accepted)}")
        print(f"  Rejected: {' '.join(s for s in scopes if s not in accepted)}")
    elif not accepted:
        print("  All scopes were rejected. Likely causes:")
        print("    • client not marked Trusted+Enabled in Admin → System → API Clients")
        print("    • rest_fhir_api / rest_system_scopes_api Globals are off")
        print("    • client_id mismatched (re-registered? old id still in env)")
    else:
        print("  All scopes were accepted individually. The combined-scope failure")
        print("  is rare — recheck the live OPENEMR_OAUTH_SCOPES env var for typos.")
    return 0 if accepted else 1


async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument(
        "--bisect",
        action="store_true",
        help="After (or instead of) the standard token call, retry one scope at a time.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    print("=" * 60)
    print(" SMART Backend Services token smoke test")
    print("=" * 60)
    print(f"  base_url:         {settings.openemr_base_url}")
    print(f"  site:             {settings.openemr_site}")
    print(f"  client_id:        {settings.openemr_oauth_client_id[:12]}...{settings.openemr_oauth_client_id[-4:]}" if settings.openemr_oauth_client_id else "  client_id:        (missing)")
    print(f"  jwt_kid:          {settings.openemr_jwt_kid or '(missing)'}")
    print(f"  private_key:      {settings.openemr_private_key_path or '(missing)'}")
    print(f"  scopes:           {settings.openemr_oauth_scopes}")
    print(f"  openemr_enabled:  {settings.openemr_enabled}")
    print()

    if not settings.openemr_enabled:
        print("FAIL: missing required OpenEMR env vars. See above.")
        return 2

    client = OpenEMRClient(settings)
    print(f"Building JWT assertion (alg=RS384, aud={client.token_url}) ...")
    try:
        assertion = client._build_client_assertion()
        print(f"  assertion: {assertion[:30]}...{assertion[-12:]}")
    except OpenEMRAuthError as exc:
        print(f"FAIL: could not build/sign JWT — {exc}")
        return 3

    print()
    print(f"POST {client.token_url}")
    rc = 0
    try:
        token = await client.get_token()
    except OpenEMRAuthError as exc:
        print(f"FAIL: {exc}")
        rc = 4

    if rc == 0:
        print()
        print(f"OK: received access_token: {token[:12]}...{token[-6:]}")
        print(f"    cached entry expires at: {client._token.expires_at_epoch if client._token else 'n/a'}")
        print()

        # Sanity check: try a single FHIR call using the token.
        print("Verifying token works against /fhir/metadata ...")
        try:
            meta = await client.request_json("GET", f"/apis/{client.site}/fhir/metadata")
            rt = meta.get("resourceType") if isinstance(meta, dict) else None
            print(f"  fhir/metadata resourceType={rt!r} (expected 'CapabilityStatement')")
        except Exception as exc:  # noqa: BLE001
            print(f"  /fhir/metadata call failed (token issued but maybe scopes missing): {exc}")
            rc = rc or 5

    if args.bisect:
        scopes = [s for s in settings.openemr_oauth_scopes.split() if s]
        bisect_rc = await _bisect(client, scopes)
        rc = rc or bisect_rc

    await client.aclose()
    print()
    if rc == 0:
        print("PASS: token issuance + FHIR call both succeeded.")
    return rc


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
