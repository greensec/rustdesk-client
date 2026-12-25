#!/usr/bin/env bash
# Generate the apt repository signing keypair for this repository.
#
# Writes:
#   .secret/apt-signing.key   armored private key (never commit, mode 0600)
#   .secret/apt-signing.pub   armored public key
#
# Without --upload it prints the exact manual setup commands. With --upload it
# pushes them as the APT_SIGNING_KEY secret and APT_PUBLIC_KEY variable.
#
# Options:
#   --repo OWNER/REPO   target GitHub repo (default: derived from origin/gh)
#   --name NAME         real-name part of the key identity
#   --email EMAIL       email part of the key identity
#   --upload            push the values to GitHub instead of printing them
set -euo pipefail
umask 077

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

usage() {
    sed -n '2,18p' "$0" >&2
    exit "${1:-1}"
}

die() {
    echo "error: $*" >&2
    exit 1
}

REPO=""
KEY_NAME=""
KEY_EMAIL=""
UPLOAD=0

while [ "$#" -gt 0 ]; do
    case "$1" in
        --repo) REPO=${2:?--repo needs a value}; shift 2 ;;
        --name) KEY_NAME=${2:?--name needs a value}; shift 2 ;;
        --email) KEY_EMAIL=${2:?--email needs a value}; shift 2 ;;
        --upload) UPLOAD=1; shift ;;
        -h|--help) usage 0 ;;
        *) echo "unknown option: $1" >&2; usage ;;
    esac
done

parse_repo_url() {
    # Accept https://github.com/o/r(.git), git@github.com:o/r(.git), ssh URLs.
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

if [ -z "$KEY_NAME" ]; then
    KEY_NAME="${REPO##*/} repository"
fi
if [ -z "$KEY_EMAIL" ]; then
    KEY_EMAIL="rustdesk-client@greensec.de"
fi

PRIV=.secret/apt-signing.key
PUB=.secret/apt-signing.pub
for f in "$PRIV" "$PUB"; do
    [ ! -e "$f" ] || die "$f already exists - refusing to overwrite"
done
mkdir -p .secret

GNUPGHOME=$(mktemp -d "${TMPDIR:-/tmp}/aptkey.XXXXXX")
export GNUPGHOME
trap 'rm -rf "$GNUPGHOME" "$BATCH"' EXIT

BATCH=$(mktemp)
cat >"$BATCH" <<EOF
Key-Type: RSA
Key-Length: 4096
Name-Real: $KEY_NAME
Name-Email: $KEY_EMAIL
Expire-Date: 0
%no-protection
%commit
EOF

gpg --batch --gen-key "$BATCH"

fp=$(gpg --batch --with-colons --list-keys "$KEY_EMAIL" | awk -F: '/^fpr/{print $10; exit}')
[ -n "$fp" ] || die "key generation produced no fingerprint"

gpg --armor --export "$fp" >"$PUB"
gpg --armor --export-secret-keys "$fp" >"$PRIV"
chmod 600 "$PRIV"

echo "generated apt signing key: $fp"
echo "  private: $PRIV"
echo "  public:  $PUB"

if [ "$UPLOAD" = 1 ]; then
    command -v gh >/dev/null 2>&1 || die "--upload requires the gh CLI"
    gh secret set APT_SIGNING_KEY --repo "$REPO" <"$PRIV"
    gh variable set APT_PUBLIC_KEY --repo "$REPO" --body "$(cat "$PUB")"
    echo "uploaded APT_SIGNING_KEY secret + APT_PUBLIC_KEY variable to $REPO"
else
    cat <<EOF

manual setup for $REPO:
  secret   APT_SIGNING_KEY  <- $PRIV
  variable APT_PUBLIC_KEY   <- $PUB

or rerun with: $0 --repo $REPO --upload
EOF
fi
