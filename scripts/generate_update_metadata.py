#!/usr/bin/env python3
"""Generate rustdesk-update.json and rustdesk-update.json.sig for a release.

RustDesk's verified updater (src/update_metadata.rs in upstream) downloads
these sidecars from the release's download URL, validates an ed25519
signature over b"RustDesk update metadata v1\\n" + <metadata bytes> against
the public key compiled into the client, and then selects an artifact
matching the client's platform/arch/format.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import json
import pathlib
import sys

SIGNATURE_CONTEXT = b"RustDesk update metadata v1\n"


def classify_asset(name: str) -> tuple[str, str, str] | None:
    """Map a staged release asset name to (platform, arch, format)."""
    lower = name.lower()
    if lower.endswith(".msi") or lower.endswith(".exe"):
        if "arm64" in lower or "aarch64" in lower:
            arch = "aarch64"
        else:
            arch = "x86_64"
        return "windows", arch, lower.rsplit(".", 1)[-1]
    if lower.endswith(".dmg"):
        if "arm64" in lower or "aarch64" in lower:
            arch = "aarch64"
        elif "x86_64" in lower or "x64" in lower:
            arch = "x86_64"
        else:
            return None
        return "macos", arch, "dmg"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate signed RustDesk update metadata for release assets."
    )
    parser.add_argument("--assets-dir", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--key-id", required=True)
    parser.add_argument(
        "--signing-key",
        required=True,
        help="Base64-encoded 32-byte ed25519 signing seed",
    )
    args = parser.parse_args()

    try:
        import nacl.signing
    except ImportError:
        print("PyNaCl is required: pip install pynacl", file=sys.stderr)
        return 1

    try:
        seed = base64.b64decode(args.signing_key, validate=True)
    except ValueError:
        print("Signing key is not valid base64", file=sys.stderr)
        return 1
    if len(seed) != 32:
        print("Signing key must decode to a 32-byte ed25519 seed", file=sys.stderr)
        return 1
    signing_key = nacl.signing.SigningKey(seed)

    assets_dir = pathlib.Path(args.assets_dir)
    download_base = f"https://github.com/{args.repo}/releases/download/{args.tag}"

    artifacts = []
    for path in sorted(assets_dir.iterdir()):
        if not path.is_file():
            continue
        classified = classify_asset(path.name)
        if classified is None:
            continue
        platform, arch, fmt = classified
        artifacts.append(
            {
                "platform": platform,
                "arch": arch,
                "format": fmt,
                "url": f"{download_base}/{path.name}",
                "file_name": path.name,
                "size": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )

    if not artifacts:
        print(
            "No updatable artifacts (exe/msi/dmg) found in assets dir",
            file=sys.stderr,
        )
        return 1

    metadata = {
        "schema_version": 1,
        "app": "rustdesk",
        "package_id": "rustdesk",
        "version": args.tag.lstrip("v"),
        "release_id": args.tag,
        "published_at": datetime.datetime.now(datetime.timezone.utc)
        .isoformat()
        .replace("+00:00", "Z"),
        "signature_key_id": args.key_id,
        "artifacts": artifacts,
    }
    metadata_bytes = json.dumps(metadata, separators=(",", ":")).encode()
    metadata_path = assets_dir / "rustdesk-update.json"
    metadata_path.write_bytes(metadata_bytes)

    signature = signing_key.sign(SIGNATURE_CONTEXT + metadata_bytes).signature
    signature_doc = {
        "schema_version": 1,
        "algorithm": "ed25519",
        "key_id": args.key_id,
        "signature": base64.b64encode(signature).decode(),
    }
    (assets_dir / "rustdesk-update.json.sig").write_text(
        json.dumps(signature_doc) + "\n"
    )

    print(
        f"Wrote update metadata for {len(artifacts)} artifact(s): "
        + ", ".join(f"{a['platform']}/{a['arch']}/{a['format']}" for a in artifacts)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
