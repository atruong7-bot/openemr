"""Generate an RSA-2048 keypair + JWKS for OpenEMR SMART Backend Services registration.

Run once, locally:

    cd agent
    .venv/bin/python scripts/generate_keypair.py

Outputs:
  - keys/private.pem       (RSA private key, PKCS#8 PEM, gitignored)
  - keys/public.pem        (RSA public key, PEM, gitignored)
  - keys/jwks.json         (JWKS JSON to paste into OpenEMR's registration form)

The JWKS is also printed to stdout so you can copy it directly.
"""
from __future__ import annotations

import base64
import json
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


def _b64url_uint(value: int) -> str:
    """Base64url-encode a positive integer (RFC 7518 — JWK numeric encoding)."""
    byte_length = (value.bit_length() + 7) // 8
    raw = value.to_bytes(byte_length, "big")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def main() -> None:
    here = Path(__file__).resolve().parent.parent
    keys_dir = here / "keys"
    keys_dir.mkdir(parents=True, exist_ok=True)

    private_pem = keys_dir / "private.pem"
    public_pem = keys_dir / "public.pem"
    jwks_path = keys_dir / "jwks.json"

    if private_pem.exists():
        print(f"Refusing to overwrite existing {private_pem}.")
        print("If you really want a fresh keypair, delete the existing files first.")
        raise SystemExit(1)

    print("Generating RSA-2048 keypair ...")
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()

    # PEM private key (PKCS#8, unencrypted — protected only by gitignore + filesystem perms)
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    private_pem.write_bytes(private_bytes)
    private_pem.chmod(0o600)

    public_bytes = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    public_pem.write_bytes(public_bytes)

    # Build JWKS from the public key.
    numbers = public_key.public_numbers()
    kid = secrets.token_hex(8)
    jwk = {
        "kty": "RSA",
        "kid": kid,
        "use": "sig",
        "alg": "RS384",  # OpenEMR's SMART Backend Services expects RS384
        "n": _b64url_uint(numbers.n),
        "e": _b64url_uint(numbers.e),
    }
    jwks = {"keys": [jwk]}
    jwks_json = json.dumps(jwks, indent=2)
    jwks_path.write_text(jwks_json + "\n")

    print()
    print("=" * 70)
    print(" RSA-2048 keypair generated")
    print("=" * 70)
    print(f"  Private key: {private_pem}  (gitignored, do not share)")
    print(f"  Public key:  {public_pem}")
    print(f"  JWKS file:   {jwks_path}")
    print(f"  Key ID:      {kid}")
    print()
    print("=" * 70)
    print(" Paste the JSON below into OpenEMR's 'JSON Web Key Set' field:")
    print("=" * 70)
    print(jwks_json)
    print("=" * 70)
    print()
    print("Add to agent/.env:")
    print(f"  OPENEMR_JWT_KID={kid}")
    print(f"  OPENEMR_PRIVATE_KEY_PATH={private_pem}")


if __name__ == "__main__":
    main()
