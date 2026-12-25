#!/usr/bin/env python3
"""Generate docs/_data/release.yml and docs/_data/config.yml for the GitHub Pages site."""

import argparse
import base64
import json
import os
import pathlib
import re
import subprocess


def yaml_string(value: str) -> str:
    return json.dumps(value)


def encode_rustdesk_server_config(cfg: dict[str, str]) -> str:
    """Return the server config string expected by RustDesk's Import Server Config.

    RustDesk's Flutter client encodes ServerConfig as JSON with the short keys
    `host`, `relay`, `api`, and `key`, base64-url-encodes that JSON, then
    reverses the encoded string. The import path reverses the string again before
    base64 decoding it.
    """

    payload = json.dumps(
        {
            "host": cfg["id_server"],
            "relay": cfg["relay_server"],
            "api": cfg["api_server"],
            "key": cfg["key"],
        },
        separators=(",", ":"),
    )
    return base64.urlsafe_b64encode(payload.encode()).decode()[::-1]


def encode_rustdesk_qr_config(cfg: dict[str, str]) -> str:
    """Return the server config string for RustDesk's QR code scanner.

    Format: config={"host": "...", "key": "..."} (plain JSON, not base64 encoded).
    """

    payload: dict[str, str] = {"host": cfg["id_server"]}
    if cfg.get("relay_server"):
        payload["relay"] = cfg["relay_server"]
    if cfg.get("api_server"):
        payload["api"] = cfg["api_server"]
    if cfg.get("key"):
        payload["key"] = cfg["key"]
    return "config=" + json.dumps(payload, separators=(",", ":"))


def latest_release(repo: str) -> dict:
    # Prefer the newest stable (non-prerelease) release; fall back to any
    # published release if no stable one exists yet.
    result = subprocess.run(
        [
            "gh",
            "api",
            f"repos/{repo}/releases",
            "--jq",
            (
                "(map(select(.draft == false and .prerelease == false))[0]) "
                "// (map(select(.draft == false))[0]) // {}"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    release = json.loads(result.stdout)
    if not release:
        raise RuntimeError(f"No non-draft releases found for {repo}")
    return release


def infer_rustdesk_ref(tag: str) -> str:
    match = re.fullmatch(r"rustdesk-client-(.+)-\d+", tag)
    if match:
        return match.group(1)
    return tag


def asset_sort_key(item: dict) -> tuple[int, str]:
    name = item["name"].lower()

    order = [
        ("linux-x86_64.appimage", 10),
        ("linux-x86_64.deb", 20),
        ("linux-x86_64.rpm", 30),
        ("linux-x86_64-suse.rpm", 40),
        ("linux-x86_64.flatpak", 50),
        ("windows-x86_64.exe", 10),
        ("windows-x86_64.msi", 20),
        ("android-arm64-v8a.apk", 10),
        ("android-armeabi-v7a.apk", 20),
        ("android-x86_64.apk", 30),
        ("android-x86.apk", 40),
    ]

    for marker, rank in order:
        if marker in name:
            return rank, name

    return 100, name


def generate_release_yml() -> None:
    repo = os.environ["REPO"]
    tag = os.environ.get("RELEASE_TAG", "")
    title = os.environ.get("RELEASE_TITLE", "")
    prerelease = os.environ.get("RELEASE_PRERELEASE", "").lower() == "true"
    rustdesk_ref = os.environ.get("RUSTDESK_REF", "")

    if not tag:
        discovered = latest_release(repo)
        tag = discovered["tag_name"]
        title = discovered.get("name") or tag
        prerelease = bool(discovered.get("prerelease"))
        rustdesk_ref = infer_rustdesk_ref(tag)
    elif not rustdesk_ref:
        rustdesk_ref = infer_rustdesk_ref(tag)

    if not title:
        title = tag

    release = {
        "tag": tag,
        "title": title,
        "url": f"https://github.com/{repo}/releases/tag/{tag}",
        "prerelease": prerelease,
        "assets": {"linux": [], "windows": [], "macos": [], "android": []},
        "upstream_macos": {
            "x64": {"name": "", "url": ""},
            "arm64": {"name": "", "url": ""},
        },
        "upstream_android": {
            "arm64": {"name": "", "url": ""},
            "arm32": {"name": "", "url": ""},
            "x64": {"name": "", "url": ""},
            "universal": {"name": "", "url": ""},
        },
    }

    # Fetch this repo's release assets via gh CLI.
    try:
        result = subprocess.run(
            ["gh", "release", "view", tag, "--repo", repo, "--json", "assets"],
            capture_output=True,
            text=True,
            check=True,
        )
        asset_data = json.loads(result.stdout)
        for a in asset_data.get("assets", []):
            name = a["name"].lower()
            item = {"name": a["name"], "url": a.get("browser_download_url") or a["url"]}
            if "linux" in name or name.endswith((".deb", ".rpm", ".appimage", ".flatpak")):
                release["assets"]["linux"].append(item)
            elif "windows" in name or name.endswith((".exe", ".msi")):
                release["assets"]["windows"].append(item)
            elif "macos" in name or name.endswith((".dmg", ".pkg")):
                release["assets"]["macos"].append(item)
            elif "android" in name or name.endswith(".apk"):
                release["assets"]["android"].append(item)
    except subprocess.CalledProcessError as exc:
        print(exc.stderr.strip())
        raise

    # Upstream fallback downloads (macOS/Android are not built by this repo).
    # Only advertise names that really exist on the upstream release; a naming
    # or version drift must not produce dead links on the site.
    upstream_version = rustdesk_ref.lstrip("v")
    upstream_repo = "rustdesk/rustdesk"
    upstream_asset_names = set()
    try:
        result = subprocess.run(
            [
                "gh",
                "api",
                f"repos/{upstream_repo}/releases/tags/{upstream_version}",
                "--jq",
                ".assets[].name",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        upstream_asset_names = {
            line.strip() for line in result.stdout.splitlines() if line.strip()
        }
    except subprocess.CalledProcessError as exc:
        print(
            f"::warning::could not list upstream {upstream_repo}@{upstream_version} "
            f"assets: {exc.stderr.strip()}"
        )

    base_url = f"https://github.com/{upstream_repo}/releases/download/{upstream_version}"
    candidates = {
        ("upstream_macos", "x64"): f"rustdesk-{upstream_version}-x86_64.dmg",
        ("upstream_macos", "arm64"): f"rustdesk-{upstream_version}-aarch64.dmg",
        ("upstream_android", "arm64"): f"rustdesk-{upstream_version}-aarch64-signed.apk",
        ("upstream_android", "arm32"): f"rustdesk-{upstream_version}-armv7-signed.apk",
        ("upstream_android", "x64"): f"rustdesk-{upstream_version}-x86_64-signed.apk",
        ("upstream_android", "universal"): f"rustdesk-{upstream_version}-universal-signed.apk",
    }
    for (section, arch), asset_name in candidates.items():
        if upstream_asset_names and asset_name not in upstream_asset_names:
            print(f"::warning::upstream asset missing, not advertised: {asset_name}")
            continue
        if not upstream_asset_names:
            print(f"::warning::upstream assets unknown, advertising unverified: {asset_name}")
        release[section][arch] = {"name": asset_name, "url": f"{base_url}/{asset_name}"}

    out = pathlib.Path("docs/_data/release.yml")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        f.write("# Auto-generated by CI. Do not edit manually.\n")
        f.write(f"tag: {yaml_string(release['tag'])}\n")
        f.write(f"title: {yaml_string(release['title'])}\n")
        f.write(f"url: {yaml_string(release['url'])}\n")
        f.write(f"prerelease: {str(release['prerelease']).lower()}\n")
        f.write("assets:\n")
        for plat in ("linux", "windows", "macos", "android"):
            f.write(f"  {plat}:\n")
            for item in sorted(release["assets"][plat], key=asset_sort_key):
                f.write(f"    - name: {yaml_string(item['name'])}\n")
                f.write(f"      url: {yaml_string(item['url'])}\n")
        f.write("upstream_macos:\n")
        for arch in ("x64", "arm64"):
            f.write(f"  {arch}:\n")
            f.write(f"    name: {yaml_string(release['upstream_macos'][arch]['name'])}\n")
            f.write(f"    url: {yaml_string(release['upstream_macos'][arch]['url'])}\n")
        f.write("upstream_android:\n")
        for arch in ("arm64", "arm32", "x64", "universal"):
            f.write(f"  {arch}:\n")
            f.write(f"    name: {yaml_string(release['upstream_android'][arch]['name'])}\n")
            f.write(f"    url: {yaml_string(release['upstream_android'][arch]['url'])}\n")


def generate_config_yml() -> None:
    cfg = {
        "id_server": os.environ.get("RENDEZVOUS_SERVER", ""),
        "relay_server": os.environ.get("RELAY_SERVER", ""),
        "api_server": os.environ.get("API_SERVER", ""),
        "key": os.environ.get("RS_PUB_KEY", ""),
    }

    encoded = encode_rustdesk_server_config(cfg)
    qr_data = encode_rustdesk_qr_config(cfg)

    out = pathlib.Path("docs/_data/config.yml")
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w") as f:
        f.write("# Auto-generated by CI. Do not edit manually.\n")
        f.write(f"client_name: {yaml_string(os.environ.get('CLIENT_NAME', 'RustDesk Client'))}\n")
        f.write(f"encoded_string: {yaml_string(encoded)}\n")
        for k, v in cfg.items():
            f.write(f"{k}: {yaml_string(v)}\n")
        f.write(f"imprint_url: {yaml_string(os.environ.get('IMPRINT_URL', ''))}\n")
        apt_enabled = os.environ.get("APT_REPO_ENABLED", "true").lower() == "true"
        f.write(f"apt_enabled: {str(apt_enabled).lower()}\n")

    # Generate static SVG QR code for server-side rendering
    try:
        import qrcode
        import qrcode.image.svg

        qr = qrcode.QRCode(
            image_factory=qrcode.image.svg.SvgPathImage,
            box_size=10,
            border=2,
        )
        qr.add_data(qr_data)
        qr.make(fit=True)
        img = qr.make_image(fill_color="#1e293b", back_color="#ffffff")

        from io import BytesIO
        buf = BytesIO()
        img.save(buf)
        svg = buf.getvalue().decode("utf-8")

        # Clean up for inline use
        import re
        svg = svg.replace('<?xml version=\'1.0\' encoding=\'UTF-8\'?>', "")
        svg = re.sub(r'width="\d+mm"\s+height="\d+mm"', 'width="200" height="200"', svg)
        svg = re.sub(r'fill_color="[^"]*"\s+back_color="[^"]*"\s*', "", svg)
        # Ensure the path uses the theme dark colour
        svg = svg.replace('fill="#000000"', 'fill="#1e293b"')

        inc = pathlib.Path("docs/_includes/qr-config.svg")
        inc.parent.mkdir(parents=True, exist_ok=True)
        with inc.open("w") as f:
            f.write(svg.strip() + "\n")
    except Exception as exc:
        print(f"Could not generate QR SVG: {exc}")
        raise


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--release-only",
        action="store_true",
        help="Only refresh docs/_data/release.yml; leave config.yml unchanged.",
    )
    args = parser.parse_args()

    generate_release_yml()
    if not args.release_only:
        generate_config_yml()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
