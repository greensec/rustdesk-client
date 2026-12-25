#!/usr/bin/env bash
# Generate the Ed25519 update-metadata signing keypair for this repository.
#
# Writes:
#   .secret/update-signing.key   base64 32-byte seed (never commit, mode 0600)
#
# Prints the base64 public key and key id only. Without --upload it prints the
# exact manual setup commands. With --upload it pushes UPDATE_SIGNING_KEY as a
# secret and UPDATE_PUBKEY + UPDATE_KEY_ID as variables.
#
# Requires: python3 with PyNaCl (pip install pynacl).
#
# Options:
#   --repo OWNER/REPO   target GitHub repo (default: derived from origin/gh)
#   --key-id ID         key id embedded in update metadata (default: derived)
#   --upload            push the values to GitHub instead of printing them
set -euo pipefail
umask 077

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

usage() {
    sed -n '2,19p' "$0" >&2
    exit "${1:-1}"
}

die() {
    echo "error: $*" >&2
    exit 1
}

REPO=""
KEY_ID=""
UPLOAD=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --repo) REPO=${2:?--repo needs a value}; shift 2 ;;
        --key-id) KEY_ID=${2:?--key-id needs a value}; shift 2 ;;
        --upload) UPLOAD=1; shift ;;
        -h|--help) usage 0 ;;
        *) echo "unknown option: $1" >&2; usage ;;
    esac
done

parse_repo_url() {
    echo "$1" | sed -nE 's#.*github\.com[:/]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(\.git)?/?$#\1/\2#p'
}

if [ -z "$REPO" ]; then
    origin_repo=""
    gh_repo=""
    if url=$(git remote get-url origin 2>/dev/null); then
        origin_repo=$(parse_repo_url "$url")
    fi
    if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
        gh_repo=$(gh repo view --json nameWithOwner -q .nameWithOwner 2>/dev/null || true)
    fi
    if [ -n "$origin_repo" ] && [ -n "$gh_repo" ] && [ "$origin_repo" != "$gh_repo" ]; then
        die "ambiguous target repo: origin=$origin_repo but gh reports $gh_repo - pass --repo explicitly"
    fi
    REPO=${origin_repo:-$gh_repo}
    [ -n "$REPO" ] || die "could not determine target repo - pass --repo OWNER/REPO"
fi

if [ -z "$KEY_ID" ]; then
    KEY_ID="${REPO##*/}-ed25519-$(date +%Y)"
fi
echo "$KEY_ID" | grep -qE '^[A-Za-z0-9._-]{1,64}$' \
    || die "--key-id may only contain [A-Za-z0-9._-] (max 64 chars)"

SEED_FILE=.secret/update-signing.key
[ ! -e "$SEED_FILE" ] || die "$SEED_FILE already exists - refusing to overwrite"
mkdir -p .secret

pair=$(python3 - <<'PY'
import base64
try:
    import nacl.signing
except ImportError:
    raise SystemExit("error: PyNaCl is required (pip install pynacl)")
key = nacl.signing.SigningKey.generate()
print(base64.b64encode(bytes(key)).decode())
print(base64.b64encode(key.verify_key.encode()).decode())
PY
) || die "key generation failed"

seed_b64=$(echo "$pair" | sed -n '1p')
pubkey_b64=$(echo "$pair" | sed -n '2p')
if [ -z "$seed_b64" ] || [ -z "$pubkey_b64" ]; then
    die "key generation produced no keypair"
fi

printf '%s\n' "$seed_b64" >"$SEED_FILE"
chmod 600 "$SEED_FILE"
unset seed_b64 pair

echo "generated update signing key"
echo "  UPDATE_KEY_ID:  $KEY_ID"
echo "  UPDATE_PUBKEY:  $pubkey_b64"
echo "  private seed:   $SEED_FILE (never commit)"

if [ "$UPLOAD" = 1 ]; then
    command -v gh >/dev/null 2>&1 || die "--upload requires the gh CLI"
    gh secret set UPDATE_SIGNING_KEY --repo "$REPO" <"$SEED_FILE"
    gh variable set UPDATE_PUBKEY --repo "$REPO" --body "$pubkey_b64"
    gh variable set UPDATE_KEY_ID --repo "$REPO" --body "$KEY_ID"
    echo "uploaded UPDATE_SIGNING_KEY secret + UPDATE_PUBKEY/UPDATE_KEY_ID variables to $REPO"
else
    cat <<EOF

manual setup for $REPO:
  secret   UPDATE_SIGNING_KEY  <- $SEED_FILE
  variable UPDATE_PUBKEY       <- $pubkey_b64
  variable UPDATE_KEY_ID       <- $KEY_ID

or rerun with: $0 --repo $REPO --key-id "$KEY_ID" --upload
EOF
fi
