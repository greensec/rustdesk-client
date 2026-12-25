#!/usr/bin/env python3
import base64
import binascii
import os
import re
import sys


def _bool_env(name):
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def _emit(name, value):
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")


def _fail(message):
    print(f"::error::{message}", file=sys.stderr)
    return 1


def _valid_key_id(value):
    return bool(re.fullmatch(r"[A-Za-z0-9._-]{1,64}", value))


def _decode_exact_32(value, label):
    try:
        decoded = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError(f"{label} must be strict base64") from None
    if len(decoded) != 32:
        raise ValueError(f"{label} must decode to exactly 32 bytes")
    return decoded


def main():
    publish_release = _bool_env("PUBLISH_RELEASE")
    allow_unsigned = _bool_env("ALLOW_UNSIGNED_UPDATES")
    key_id = (os.environ.get("UPDATE_KEY_ID") or "").strip()
    pubkey_b64 = (os.environ.get("UPDATE_PUBKEY") or "").strip()
    seed_b64 = (os.environ.get("UPDATE_SIGNING_KEY") or "").strip()

    public_parts = bool(key_id) + bool(pubkey_b64)
    if public_parts == 1:
        return _fail("UPDATE_KEY_ID and UPDATE_PUBKEY must be configured together")
    if public_parts == 2:
        if not _valid_key_id(key_id):
            return _fail("UPDATE_KEY_ID contains unsupported characters")
        try:
            _decode_exact_32(pubkey_b64, "UPDATE_PUBKEY")
        except ValueError as exc:
            return _fail(str(exc))
        public_configured = True
    else:
        public_configured = False

    if not publish_release:
        _emit("update_config_enabled", "true" if public_configured else "false")
        return 0

    if seed_b64 and not public_configured:
        return _fail("UPDATE_SIGNING_KEY is set without a complete public key pair")
    if not seed_b64 and public_configured:
        if not allow_unsigned:
            return _fail(
                "UPDATE_KEY_ID and UPDATE_PUBKEY are set, but UPDATE_SIGNING_KEY is missing"
            )
        print("::warning::Update signing is disabled by explicit waiver; metadata will not be signed")
        _emit("update_config_enabled", "false")
        return 0
    if not seed_b64 and not public_configured:
        if not allow_unsigned:
            return _fail(
                "Release requires UPDATE_SIGNING_KEY, UPDATE_KEY_ID and UPDATE_PUBKEY unless allow_unsigned_updates is true"
            )
        print("::warning::Update signing is disabled by explicit waiver; metadata will not be signed")
        _emit("update_config_enabled", "false")
        return 0

    try:
        seed = _decode_exact_32(seed_b64, "UPDATE_SIGNING_KEY")
        expected_pubkey = _decode_exact_32(pubkey_b64, "UPDATE_PUBKEY")
    except ValueError as exc:
        return _fail(str(exc))

    try:
        import nacl.signing
    except ImportError:
        return _fail("PyNaCl is required for update signing validation")

    actual_pubkey = nacl.signing.SigningKey(seed).verify_key.encode()
    if actual_pubkey != expected_pubkey:
        return _fail("UPDATE_PUBKEY does not match UPDATE_SIGNING_KEY")

    _emit("update_config_enabled", "true")
    return 0


if __name__ == "__main__":
    sys.exit(main())
