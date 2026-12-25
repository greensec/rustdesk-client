#!/usr/bin/env python3
"""Generate rustdesk-update.json and rustdesk-update.json.sig for a release.

RustDesk's verified updater (src/update_metadata.rs in upstream) downloads
these sidecars from the release's download URL, validates an ed25519
signature over b"RustDesk update metadata v1\n" + <metadata bytes> against
the public key compiled into the client, and then selects an artifact
matching the client's platform/arch/format.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime
import hashlib
import json
import os
import pathlib
import re
import sys

SIGNATURE_CONTEXT = b"RustDesk update metadata v1\n"
ASSET_RE = re.compile(
    r"-(windows|macos)-(x86_64|aarch64|arm64|universal)\.(exe|msi|dmg)$"
)


def classify_asset(name: str) -> tuple[str, str, str] | None:
    """Map a normalized release asset name to (platform, arch, format)."""
    match = ASSET_RE.search(name.lower())
    if not match:
        return None
    platform, arch, fmt = match.groups()
    if platform == "windows" and fmt not in {"exe", "msi"}:
        return None
    if platform == "macos" and (fmt != "dmg" or arch == "universal"):
        return None
    if arch == "arm64":
        arch = "aarch64"
    return platform, arch, fmt


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate signed RustDesk update metadata for release assets."
    )
    parser.add_argument("--assets-dir", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--key-id", required=True)
    args = parser.parse_args()

    try:
        import nacl.signing
    except ImportError:
        return _fail("PyNaCl is required: pip install pynacl")

    seed_b64 = os.environ.get("UPDATE_SIGNING_KEY", "")
    try:
        seed = base64.b64decode(seed_b64, validate=True)
    except (ValueError, binascii.Error):
        return _fail("UPDATE_SIGNING_KEY is not valid base64")
    if len(seed) != 32:
        return _fail("UPDATE_SIGNING_KEY must decode to a 32-byte ed25519 seed")
    signing_key = nacl.signing.SigningKey(seed)

    assets_dir = pathlib.Path(args.assets_dir)
    download_base = f"https://github.com/{args.repo}/releases/download/{args.tag}"

    artifacts = []
    seen = set()
    for path in sorted(assets_dir.iterdir()):
        if not path.is_file() or path.name.startswith("rustdesk-update.json"):
            continue
        classified = classify_asset(path.name)
        if classified is None:
            continue
        if classified in seen:
            return _fail(
                "Duplicate update artifact for "
                + "/".join(classified)
                + f": {path.name}"
            )
        seen.add(classified)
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
        return _fail("No updatable artifacts (exe/msi/dmg) found in assets dir")

    metadata = {
        "schema_version": 1,
        "app": "rustdesk",
        "package_id": "rustdesk",
        "version": args.tag.lstrip("v"),
        "release_id": args.tag,
        "published_at": datetime.datetime.now(
            datetime.timezone.utc  # noqa: UP017 - self-hosted runner may have Python < 3.11
        )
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
    signature_path = assets_dir / "rustdesk-update.json.sig"
    signature_path.write_text(json.dumps(signature_doc) + "\n")

    loaded_metadata = json.loads(metadata_path.read_bytes())
    loaded_signature = json.loads(signature_path.read_text())
    if loaded_metadata != metadata:
        return _fail("Generated metadata changed unexpectedly")
    if loaded_signature["algorithm"] != "ed25519":
        return _fail("Generated signature has the wrong algorithm")
    if loaded_signature["key_id"] != args.key_id:
        return _fail("Generated signature has the wrong key id")
    try:
        loaded_sig = base64.b64decode(loaded_signature["signature"], validate=True)
    except (ValueError, binascii.Error):
        return _fail("Generated signature is not valid base64")
    try:
        signing_key.verify_key.verify(SIGNATURE_CONTEXT + metadata_bytes, loaded_sig)
    except nacl.exceptions.BadSignatureError:
        return _fail("Generated update metadata signature does not verify")

    for artifact in loaded_metadata["artifacts"]:
        path = assets_dir / artifact["file_name"]
        if not path.is_file():
            return _fail(f"Signed artifact is missing: {artifact['file_name']}")
        if artifact["size"] != path.stat().st_size:
            return _fail(f"Signed artifact size mismatch: {path.name}")
        if artifact["sha256"] != hashlib.sha256(path.read_bytes()).hexdigest():
            return _fail(f"Signed artifact hash mismatch: {path.name}")
        if artifact["url"] != f"{download_base}/{path.name}":
            return _fail(f"Signed artifact URL mismatch: {path.name}")
    if loaded_metadata["release_id"] != args.tag:
        return _fail("Generated metadata has the wrong release id")
    if loaded_metadata["signature_key_id"] != args.key_id:
        return _fail("Generated metadata has the wrong signing key id")

    print(
        f"Wrote update metadata for {len(artifacts)} artifact(s): "
        + ", ".join(f"{a['platform']}/{a['arch']}/{a['format']}" for a in artifacts)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
