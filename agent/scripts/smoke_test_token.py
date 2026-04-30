"""Smoke-test the SMART Backend Services token request against the live OpenEMR.

Run from agent/ with the venv:

    .venv/bin/python scripts/smoke_test_token.py

Reads all config from .env. Prints the token endpoint response, redacting the
access_token to its first 12 characters for safety. Exits non-zero on failure
so this is CI-runnable.
"""
from __future__ import annotations

import asyncio
import json
import sys

from app.config import get_settings
from app.tools.openemr_client import OpenEMRAuthError, OpenEMRClient


async def _main() -> int:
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
    try:
        token = await client.get_token()
    except OpenEMRAuthError as exc:
        print(f"FAIL: {exc}")
        await client.aclose()
        return 4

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
        await client.aclose()
        return 5

    await client.aclose()
    print()
    print("PASS: token issuance + FHIR call both succeeded.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
