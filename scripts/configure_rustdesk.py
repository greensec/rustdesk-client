#!/usr/bin/env python3

from __future__ import annotations

import argparse
import base64
import json
import pathlib
import re
import shutil
import sys


def rust_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')




def dart_string(value: str, quote: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace("$", "\\$")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    if quote == '"':
        return escaped.replace('"', '\\"')
    return escaped.replace("'", "\\'")


def read_text(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def write_text(path: pathlib.Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def replace_one(path: pathlib.Path, pattern: str, replacement: str, label: str) -> None:
    text = read_text(path)

    new_text, count = re.subn(
        pattern,
        replacement,
        text,
        flags=re.MULTILINE | re.DOTALL,
    )

    if count != 1:
        raise RuntimeError(
            f"Expected to replace exactly one occurrence of {label} in {path}, "
            f"but replaced {count}."
        )

    write_text(path, new_text)
    print(f"Updated {label}")


def replace_optional(
    path: pathlib.Path, pattern: str, replacement: str, label: str
) -> int:
    if not path.exists():
        print(f"Skipped {label}; file not found: {path}")
        return 0

    text = read_text(path)

    new_text, count = re.subn(
        pattern,
        replacement,
        text,
        flags=re.MULTILINE | re.DOTALL,
    )

    if count:
        write_text(path, new_text)
        print(f"Updated {label} ({count})")
    else:
        print(f"Skipped {label}; no matching pattern found")

    return count


def update_desktop_file(path: pathlib.Path, app_name: str, description: str) -> None:
    if not path.exists():
        print(f"Skipped desktop file; not found: {path}")
        return

    if not app_name and not description:
        return

    text = read_text(path)

    if app_name:
        text = re.sub(r"^Name=.*$", f"Name={app_name}", text, flags=re.MULTILINE)

    if description:
        text = re.sub(
            r"^Comment=.*$", f"Comment={description}", text, flags=re.MULTILINE
        )

    write_text(path, text)
    print(f"Updated desktop file: {path}")


def touch_if_exists(path: pathlib.Path, label: str) -> None:
    if path.exists():
        path.touch()
        print(f"Touched {label}: {path}")


def touch_resource_build_inputs(source_dir: pathlib.Path) -> None:
    """Force build systems to recompile embedded resources after branding changes.

    RustDesk embeds icons through a few different platform-specific resource
    compilers. Some of those build scripts do not declare the icon files as
    rebuild inputs, so an incremental build can otherwise reuse the previous
    RustDesk icon even after the files were copied.
    """
    for rel, label in (
        ("build.rs", "root Cargo build script"),
        ("libs/portable/build.rs", "portable Cargo build script"),
        ("flutter/windows/runner/Runner.rc", "Windows runner resource script"),
    ):
        touch_if_exists(source_dir / rel, label)


def copy_branding_assets(source_dir: pathlib.Path, asset_dir_value: str) -> None:
    if not asset_dir_value:
        return

    asset_dir = pathlib.Path(asset_dir_value).resolve()

    if not asset_dir.exists():
        print(f"Branding asset directory not found, skipped: {asset_dir}")
        return

    mapping: list[tuple[str, str]] = [
        # Native/package resources
        ("icon.ico", "res/icon.ico"),
        ("tray-icon.ico", "res/tray-icon.ico"),
        ("icon.png", "res/icon.png"),
        ("32x32.png", "res/32x32.png"),
        ("64x64.png", "res/64x64.png"),
        ("128x128.png", "res/128x128.png"),
        ("128x128@2x.png", "res/128x128@2x.png"),
        ("logo.svg", "res/logo.svg"),
        ("logo-header.svg", "res/logo-header.svg"),
        ("rustdesk-banner.svg", "res/rustdesk-banner.svg"),
        ("scalable.svg", "res/scalable.svg"),
        ("mac-icon.png", "res/mac-icon.png"),
        ("mac-tray-dark-x2.png", "res/mac-tray-dark-x2.png"),
        ("mac-tray-light-x2.png", "res/mac-tray-light-x2.png"),
        # Windows Flutter runner generated icon
        ("icon.ico", "flutter/windows/runner/resources/app_icon.ico"),
        # Flutter runtime assets
        ("logo.png", "flutter/assets/logo.png"),
        ("icon.png", "flutter/assets/icon.png"),
        ("icon.ico", "flutter/assets/icon.ico"),
        ("logo.svg", "flutter/assets/icon.svg"),
    ]

    copied = 0

    for src_name, dst_name in mapping:
        src = asset_dir / src_name
        dst = source_dir / dst_name

        if src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            copied += 1
            print(f"Copied branding asset: {src_name} -> {dst_name}")

    # Current RustDesk Linux packages install res/scalable.svg as the hicolor
    # scalable app icon. The branding bundle historically only provided
    # logo.svg, so keep supporting that by using it as a fallback.
    scalable_svg = asset_dir / "scalable.svg"
    logo_svg = asset_dir / "logo.svg"
    if not scalable_svg.exists() and logo_svg.exists():
        dst = source_dir / "res" / "scalable.svg"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(logo_svg, dst)
        copied += 1
        print("Copied branding fallback: logo.svg -> res/scalable.svg")

    if copied == 0:
        print(f"No known branding assets found in {asset_dir}")
    else:
        touch_resource_build_inputs(source_dir)
        print(f"Copied {copied} branding asset(s)")


def inject_default_settings(
    config_file: pathlib.Path,
    host: str,
    key: str,
    relay: str,
    api: str,
    client_config: str,
) -> None:
    entries: list[tuple[str, str]] = [
        ("custom-rendezvous-server", host),
        ("key", key),
    ]

    if relay:
        entries.append(("relay-server", relay))

    if api:
        entries.append(("api-server", api))

    if client_config:
        try:
            extra = json.loads(client_config)
            if isinstance(extra, dict):
                for k, v in extra.items():
                    entries.append((str(k), str(v)))
            else:
                print(
                    "Warning: CLIENT_CONFIG is not a JSON object; ignoring",
                    file=sys.stderr,
                )
        except json.JSONDecodeError as exc:
            print(
                f"Warning: failed to parse CLIENT_CONFIG: {exc}; ignoring",
                file=sys.stderr,
            )

    rust_entries = ", ".join(
        f'("{rust_string(k)}".to_owned(), "{rust_string(v)}".to_owned())'
        for k, v in entries
    )

    replacement = (
        "pub static ref DEFAULT_SETTINGS: RwLock<HashMap<String, String>> = "
        f"RwLock::new(HashMap::from([{rust_entries}]));"
    )

    replace_one(
        config_file,
        r"pub\s+static\s+ref\s+DEFAULT_SETTINGS\s*:\s*RwLock\s*<\s*HashMap\s*<\s*String\s*,\s*String\s*>\s*>\s*=\s*Default::default\s*\(\s*\)\s*;",
        replacement,
        "DEFAULT_SETTINGS",
    )


def apply_server_config(
    source_dir: pathlib.Path,
    host: str,
    key: str,
    relay: str,
    api: str,
    client_config: str,
) -> None:
    config_file = source_dir / "libs" / "hbb_common" / "src" / "config.rs"

    if not config_file.exists():
        raise FileNotFoundError(f"Config file not found: {config_file}")

    if not host:
        raise ValueError("Missing --host / RENDEZVOUS_SERVER")

    if not key:
        raise ValueError("Missing --key / custom server key")

    replace_one(
        config_file,
        r"pub\s+const\s+RENDEZVOUS_SERVERS\s*:\s*&\s*\[\s*&str\s*\]\s*=\s*&\s*\[.*?\]\s*;",
        f'pub const RENDEZVOUS_SERVERS: &[&str] = &["{rust_string(host)}"];',
        "RENDEZVOUS_SERVERS",
    )

    inject_default_settings(
        config_file=config_file,
        host=host,
        key=key,
        relay=relay,
        api=api,
        client_config=client_config,
    )

    print("Self-hosted server configuration injected")


def apply_branding(
    source_dir: pathlib.Path,
    app_name: str,
    app_id: str,
    description: str,
    company: str,
    asset_dir: str,
) -> None:
    if not any([app_name, app_id, description, company, asset_dir]):
        print("No branding values/assets provided; branding skipped")
        return

    cargo_file = source_dir / "Cargo.toml"
    config_file = source_dir / "libs" / "hbb_common" / "src" / "config.rs"

    if not cargo_file.exists():
        raise FileNotFoundError(f"Cargo.toml not found: {cargo_file}")

    if not config_file.exists():
        raise FileNotFoundError(f"Config file not found: {config_file}")

    if app_name:
        replace_optional(
            cargo_file,
            r'ProductName\s*=\s*".*?"',
            f'ProductName = "{rust_string(app_name)}"',
            "Windows ProductName",
        )

    if description:
        replace_optional(
            cargo_file,
            r'FileDescription\s*=\s*".*?"',
            f'FileDescription = "{rust_string(description)}"',
            "Windows FileDescription",
        )

        replace_optional(
            cargo_file,
            r'\bdescription\s*=\s*".*?"',
            f'description = "{rust_string(description)}"',
            "package description",
        )

    if app_id:
        replace_optional(
            cargo_file,
            r'identifier\s*=\s*".*?"',
            f'identifier = "{rust_string(app_id)}"',
            "bundle identifier",
        )

        parts = app_id.split(".")
        if len(parts) >= 2:
            mac_org = ".".join(parts[:-1])
            replace_optional(
                config_file,
                r'pub\s+static\s+ref\s+ORG\s*:\s*RwLock\s*<\s*String\s*>\s*=\s*RwLock::new\(".*?"\.to_owned\(\)\)\s*;',
                f'pub static ref ORG: RwLock<String> = RwLock::new("{rust_string(mac_org)}".to_owned());',
                "macOS ORG",
            )

    if company:
        replace_optional(
            cargo_file,
            r'LegalCopyright\s*=\s*".*?"',
            f'LegalCopyright = "Copyright © {rust_string(company)}. All rights reserved."',
            "Windows LegalCopyright",
        )

    update_desktop_file(
        source_dir / "res" / "rustdesk.desktop",
        app_name=app_name,
        description=description,
    )

    update_desktop_file(
        source_dir / "res" / "rustdesk-link.desktop",
        app_name=app_name,
        description=description,
    )

    copy_branding_assets(source_dir=source_dir, asset_dir_value=asset_dir)

    print("Branding injection finished")


def apply_links(source_dir: pathlib.Path, website_url: str, privacy_url: str) -> None:
    if not website_url and not privacy_url:
        print("No link overrides provided; link patching skipped")
        return

    files = [
        source_dir
        / "flutter"
        / "lib"
        / "desktop"
        / "pages"
        / "desktop_setting_page.dart",
        source_dir / "flutter" / "lib" / "mobile" / "pages" / "settings_page.dart",
        source_dir / "flutter" / "lib" / "desktop" / "pages" / "install_page.dart",
        source_dir / "flutter" / "lib" / "common.dart",
    ]

    for path in files:
        if not path.exists():
            print(f"Skipped link patching; file not found: {path}")
            continue

        text = read_text(path)
        original = text

        if privacy_url:
            text = text.replace("https://rustdesk.com/privacy.html", privacy_url)

        if website_url:
            text = text.replace("https://rustdesk.com", website_url)

        if text != original:
            write_text(path, text)
            print(f"Updated links in {path.relative_to(source_dir)}")
        else:
            print(f"No link matches in {path.relative_to(source_dir)}")

    print("Link patching finished")


def patch_rpm_dependencies(source_dir: pathlib.Path) -> None:
    fedora_spec = source_dir / "res" / "rpm-flutter.spec"
    suse_spec = source_dir / "res" / "rpm-flutter-suse.spec"

    # Fedora/RHEL spec
    replace_optional(
        fedora_spec,
        r"(Requires:\s+gtk3 libxcb libXfixes alsa-lib libva(?: pam)? gstreamer1-plugins-base)(\n)",
        r"\1, glibc >= 2.31, libstdc++ >= 10.2.1\2",
        "fedora rpm runtime dependencies",
    )

    # openSUSE spec
    replace_optional(
        suse_spec,
        r"(Requires:\s+gtk3 libxcb1 libXfixes3 alsa-utils libXtst6 libva2(?: pam)? gstreamer-plugins-base gstreamer-plugin-pipewire)(\n)",
        r"\1, glibc >= 2.31, libstdc++6 >= 10.2.1\2",
        "suse rpm runtime dependencies",
    )


APT_REPO_POSTINST_TEMPLATE = """
# Register the rustdesk-client apt repository so future updates
# are offered through apt upgrade.
if [ "$1" = configure ]; then
    APT_KEYRING=@KEYRING@
    cat > "$APT_KEYRING" <<'RUSTDESK_CLIENT_APT_KEY'
@KEY@
RUSTDESK_CLIENT_APT_KEY
    chmod 0644 "$APT_KEYRING"

    DISTRO_ID=debian
    if [ -r /etc/os-release ]; then
        . /etc/os-release
        DISTRO_ID="${ID:-debian}"
    fi

    if [ -f "/etc/apt/sources.list.d/${DISTRO_ID}.sources" ]; then
        rm -f /etc/apt/sources.list.d/rustdesk-client.list
        cat > /etc/apt/sources.list.d/rustdesk-client.sources <<EOF
Types: deb
URIs: @URL@
Suites: stable
Components: main
Signed-By: $APT_KEYRING
Architectures: amd64
EOF
    else
        rm -f /etc/apt/sources.list.d/rustdesk-client.sources
        echo "deb [signed-by=$APT_KEYRING arch=amd64] @URL@ stable main" \\
            > /etc/apt/sources.list.d/rustdesk-client.list
    fi
fi
"""

APT_REPO_KEYRING_PATH = "/usr/share/keyrings/rustdesk-client-archive-keyring.asc"


def patch_deb_postinst_apt_repo(
    source_dir: pathlib.Path, repo_url: str, repo_key: str
) -> None:
    """Register the apt repository in the deb maintainer scripts.

    Appends a repository-setup block to upstream's res/DEBIAN/postinst and a
    cleanup block to postrm. The armored public key is embedded directly so
    the keyring is installed even on offline hosts. Nothing is patched when
    no repo url/key is configured, keeping forks without an apt repo unaffected.
    """
    if not repo_url or not repo_key:
        print("No apt repo url/key provided; apt repository injection skipped")
        return

    if not repo_url.startswith("https://"):
        raise ValueError(f"--apt-repo-url must be an https URL, got: {repo_url}")
    key_body = repo_key.strip()
    if not key_body.startswith("-----BEGIN PGP PUBLIC KEY BLOCK-----"):
        raise ValueError("--apt-repo-key must be an ASCII-armored PGP public key")
    if not key_body.endswith("-----END PGP PUBLIC KEY BLOCK-----"):
        raise ValueError("--apt-repo-key looks truncated or malformed")

    debian_dir = source_dir / "res" / "DEBIAN"
    postinst = debian_dir / "postinst"
    if not postinst.exists():
        print(f"Skipped apt repo injection; file not found: {postinst}")
        return

    block = APT_REPO_POSTINST_TEMPLATE.replace("@KEYRING@", APT_REPO_KEYRING_PATH)
    block = block.replace("@URL@", repo_url.rstrip("/"))
    block = block.replace("@KEY@", key_body)

    text = read_text(postinst)
    if "RUSTDESK_CLIENT_APT_KEY" in text:
        print("apt repo injection already present in postinst")
    else:
        if not text.endswith("\n"):
            text += "\n"
        write_text(postinst, text + block)
        print("Updated deb postinst with apt repository setup")

    postrm = debian_dir / "postrm"
    if postrm.exists():
        text = read_text(postrm)
        if "rustdesk-client-archive-keyring" not in text:
            cleanup = (
                "\nif [ \"$1\" = purge ]; then\n"
                "    rm -f /etc/apt/sources.list.d/rustdesk-client.list \\\n"
                "        /etc/apt/sources.list.d/rustdesk-client.sources \\\n"
                f"        {APT_REPO_KEYRING_PATH}\n"
                "fi\n"
            )
            stripped = text.rstrip()
            if stripped.endswith("exit 0"):
                # upstream postrm ends with `exit 0`; appended code after it
                # would never run, so insert the cleanup before it instead
                head, sep, tail = stripped.rpartition("exit 0")
                text = head + cleanup + "\n" + sep + tail + "\n"
            else:
                if not text.endswith("\n"):
                    text += "\n"
                text += cleanup
            write_text(postrm, text)
            print("Updated deb postrm with apt repository cleanup")


def patch_deb_dependencies(source_dir: pathlib.Path) -> None:
    build_py = source_dir / "build.py"
    if not build_py.exists():
        print("Skipped deb dependency patch; build.py not found")
        return

    # Insert minimum libc6/libstdc++6 into the .deb control template. This
    # makes dpkg refuse to install the package on distributions that are too
    # old to satisfy the glibc/libstdc++ baseline we build against
    # (currently glibc 2.31 / GLIBCXX_3.4.28, i.e. Ubuntu 20.04 / Debian 11).
    replace_optional(
        build_py,
        r"(Depends:[^\n]*gstreamer1\.0-pipewire)(%s)",
        r"\1, libc6 (>= 2.31), libstdc++6 (>= 10.2.1)\2",
        "deb runtime dependencies",
    )


def apply_flutter_titles(source_dir: pathlib.Path, app_name: str, company: str) -> None:
    if not app_name and not company:
        print("No app name or company provided; title patching skipped")
        return

    common_file = source_dir / "flutter" / "lib" / "common.dart"
    if common_file.exists() and app_name:
        text = read_text(common_file)
        original = text

        # Patch getWindowName() to use the branded name for the window title bar
        text = text.replace(
            "  final name = bind.mainGetAppNameSync();",
            f'  final name = "{dart_string(app_name, chr(34))}";',
        )

        if text != original:
            write_text(common_file, text)
            print("Updated window title (flutter/lib/common.dart)")
        else:
            print("No window title match found")
    elif not common_file.exists():
        print(f"Skipped title patching; file not found: {common_file}")

    settings_file = (
        source_dir
        / "flutter"
        / "lib"
        / "desktop"
        / "pages"
        / "desktop_setting_page.dart"
    )
    if settings_file.exists():
        text = read_text(settings_file)
        original = text

        if app_name:
            # Patch about dialog title
            text = text.replace(
                "_Card(title: translate('About RustDesk'), children: [",
                f"_Card(title: 'About {dart_string(app_name, chr(39))}', children: [",
            )

        if company:
            # Patch hardcoded copyright in about dialog
            text, _ = re.subn(
                r"Purslane( Tech Pte\.)? Ltd\.",
                lambda _match: dart_string(company, chr(39)),
                text,
            )

            # Remove the upstream slogan/tagline
            text = re.sub(
                r"Text\(\s*translate\(['\"]Slogan_tip['\"]\),\s*style:\s*TextStyle\([\s\S]*?\),\s*\)\s*,?",
                "",
                text,
            )

        if text != original:
            write_text(settings_file, text)
            if app_name:
                print(
                    "Updated about dialog title (flutter/lib/desktop/pages/desktop_setting_page.dart)"
                )
            if company:
                print(
                    "Updated about dialog copyright (flutter/lib/desktop/pages/desktop_setting_page.dart)"
                )
        else:
            print("No about dialog matches found")
    else:
        print(f"Skipped about dialog patching; file not found: {settings_file}")


def apply_update_config(
    source_dir: pathlib.Path,
    update_repo: str,
    update_key_id: str,
    update_pubkey: str,
) -> None:
    """Retarget the built-in update check to this repo's GitHub releases.

    Upstream RustDesk disables the whole update path for branded clients
    (app name != "RustDesk") and pins every URL plus the metadata signing
    key to rustdesk/rustdesk. The patches below undo the custom-client
    blocks and repoint the release page, download prefix and trusted key
    at our own releases. Older refs that lack parts of this machinery are
    skipped with a warning via replace_optional.
    """
    if not update_repo:
        print("No update repo provided; update config skipped")
        return

    repo_parts = update_repo.split("/")
    if len(repo_parts) != 2 or not all(repo_parts):
        raise ValueError(f"--update-repo must be 'owner/repo', got: {update_repo}")
    owner, repo = repo_parts

    hbb_lib = source_dir / "libs" / "hbb_common" / "src" / "lib.rs"
    common_rs = source_dir / "src" / "common.rs"
    updater_rs = source_dir / "src" / "updater.rs"
    updater_artifact = source_dir / "src" / "updater" / "artifact.rs"
    metadata_rs = source_dir / "src" / "update_metadata.rs"
    flutter_ffi = source_dir / "src" / "flutter_ffi.rs"

    # Version check endpoint: upstream POSTs api.rustdesk.com/version/latest.
    # GitHub's releases/latest endpoint is GET-only and needs a User-Agent.
    replace_optional(
        hbb_lib,
        r'const URL: &str = "https://api\.rustdesk\.com/version/latest";',
        f'const URL: &str = "https://api.github.com/repos/{update_repo}/releases/latest";',
        "version check endpoint",
    )

    # GitHub's release JSON exposes the release page as html_url, not url.
    # Must be rename, not alias: the payload carries both keys, and alias
    # would error out on the duplicate field.
    replace_optional(
        hbb_lib,
        r"(pub struct VersionCheckResponse\s*\{\s*)#\[serde\(default\)\]",
        r'\1#[serde(default, rename = "html_url")]',
        "VersionCheckResponse html_url rename",
    )

    # Check the GitHub release instead of skipping branded builds.
    replace_optional(
        common_rs,
        r"pub fn check_software_update\(\) \{\s*if is_custom_client\(\) \{\s*return;\s*\}\s*",
        "pub fn check_software_update() {\n    ",
        "custom client update check guard",
    )

    replace_optional(
        common_rs,
        r"let \(request, url\) =\s*\n?\s*hbb_common::version_check_request",
        "let (_request, url) =\n        hbb_common::version_check_request",
        "version check request binding",
    )

    replace_optional(
        common_rs,
        r"client\.post\(&url\)\.json\(&request\)",
        'client.get(&url).header(reqwest::header::USER_AGENT, "rustdesk-client")',
        "version check GET request",
    )

    # Stale upstream comment: the endpoint is no longer api.rustdesk.com.
    replace_optional(
        common_rs,
        r"// Because the url is always `https://api\.rustdesk\.com/version/latest`\.",
        "// Because the url is a fixed GitHub API endpoint.",
        "version check TLS comment",
    )

    # 1.5.x validates that the release page URL lives under a fixed repo.
    replace_optional(
        common_rs,
        r'\["rustdesk", "rustdesk", "releases", "tag",',
        f'["{owner}", "{repo}", "releases", "tag",',
        "release id repo path",
    )

    # Download prefix and asset validation used by the verified updater.
    replace_optional(
        updater_artifact,
        r'"https://github\.com/rustdesk/rustdesk/releases/download/\{release_id\}/"',
        '"https://github.com/{}/releases/download/{{release_id}}/"'.format(update_repo),
        "update artifact URL prefix",
    )

    replace_optional(
        updater_artifact,
        r'owner != "rustdesk"\s*\|\|\s*repo != "rustdesk"',
        f'owner != "{owner}"\n        || repo != "{repo}"',
        "update download file owner/repo",
    )

    # 1.4.x style updater builds the asset name from the tag directly.
    replace_optional(
        updater_rs,
        r'"\{\}/rustdesk-\{\}-x86_64\.\{\}"',
        '"{}/rustdesk-client-{}-windows-x86_64.{}"',
        "legacy update artifact filename",
    )

    # Offer the MSI artifact to clients that were installed via MSI.
    replace_optional(
        updater_rs,
        r"crate::platform::is_msi_installed\(\)\? && !crate::is_custom_client\(\)",
        "crate::platform::is_msi_installed()?",
        "MSI update format check",
    )
    replace_optional(
        flutter_ffi,
        r"crate::platform::windows::is_msi_installed\(\)\? && !crate::is_custom_client\(\)",
        "crate::platform::windows::is_msi_installed()?",
        "FFI MSI update format check",
    )

    # macOS root-service auto-update skipped custom clients entirely.
    replace_optional(
        updater_rs,
        r'if crate::is_custom_client\(\) \{\s*log::info!\("\[root-update\] Custom client detected, skipping stock update\."\);\s*return Ok\(false\);\s*\}\s*',
        "",
        "root update custom client guard",
    )

    # The macOS offline/dmg verification expects the metadata package_id to
    # equal the app bundle id on custom clients, while the online path and our
    # generated metadata both use "rustdesk". Align the offline check so one
    # metadata document serves every platform.
    replace_optional(
        source_dir / "src" / "manual_update.rs",
        r"let bundle_id = bundle_id\s*\.filter\(\|value\| !value\.is_empty\(\)\)\s*\.ok_or_else\(\|\| anyhow!\(\"client bundle identifier is missing\"\)\)\?;\s*if !is_custom_client && bundle_id == PUBLIC_MACOS_BUNDLE_ID \{\s*return Ok\(crate::update_metadata::PUBLIC_UPDATE_PACKAGE_ID\.to_owned\(\)\);\s*\}\s*Ok\(bundle_id\)",
        "let _ = (is_custom_client, bundle_id);\n    Ok(crate::update_metadata::PUBLIC_UPDATE_PACKAGE_ID.to_owned())",
        "offline update package id",
    )

    if update_key_id and update_pubkey:
        pubkey_bytes = ", ".join(str(b) for b in base64.b64decode(update_pubkey))
        replace_optional(
            metadata_rs,
            r'key_id: "[^"]*"',
            f'key_id: "{update_key_id}"',
            "trusted update key id",
        )
        replace_optional(
            metadata_rs,
            r"public_key:\s*\[[\d,\s]*\]",
            f"public_key: [\n        {pubkey_bytes},\n    ]",
            "trusted update public key",
        )
    else:
        print(
            "Warning: no update key id/pubkey provided; verified auto-update "
            "will reject our update metadata"
        )

    # Flutter: upstream hides update UI and the startup check for branded builds.
    replace_optional(
        source_dir / "flutter" / "lib" / "common.dart",
        r"if \(!bind\.isCustomClient\(\)\) \{\s*\n(\s*)platformFFI\.registerEventHandler",
        r"{\n\1platformFFI.registerEventHandler",
        "flutter checkUpdate custom client guard",
    )

    home_page = source_dir / "flutter" / "lib" / "desktop" / "pages" / "desktop_home_page.dart"
    replace_optional(
        home_page,
        r"!bind\.isCustomClient\(\)\s*&&\s*updateUrl\.isNotEmpty\s*&&\s*!isCardClosed\s*&&\s*bind\.mainUriPrefixSync\(\)\.contains\('rustdesk'\)",
        "updateUrl.isNotEmpty && !isCardClosed",
        "update card custom client guard",
    )
    replace_optional(
        home_page,
        r"Uri\.parse\('https://rustdesk\.com/download'\)",
        "Uri.parse(updateUrl)",
        "update card download URL",
    )

    settings_page = source_dir / "flutter" / "lib" / "desktop" / "pages" / "desktop_setting_page.dart"
    replace_optional(
        settings_page,
        r"if \(!isWeb && !bind\.isCustomClient\(\)\)",
        "if (!isWeb)",
        "check update option custom client guard",
    )
    replace_optional(
        settings_page,
        r"bind\.mainIsInstalledDaemon\(prompt: false\) && !bind\.isCustomClient\(\)\)",
        "bind.mainIsInstalledDaemon(prompt: false))",
        "auto update option custom client guard",
    )

    connection_page = source_dir / "flutter" / "lib" / "mobile" / "pages" / "connection_page.dart"
    replace_optional(
        connection_page,
        r"if \(!bind\.isCustomClient\(\) && !isIOS\)",
        "if (!isIOS)",
        "mobile update button custom client guard",
    )
    replace_optional(
        connection_page,
        r"final url = 'https://rustdesk\.com/download';",
        "final url = updateUrl;",
        "mobile update download URL",
    )

    replace_optional(
        source_dir / "flutter" / "lib" / "mobile" / "pages" / "settings_page.dart",
        r"if \(!bind\.isCustomClient\(\)\) \{\s*\n(\s*)enhancementsTiles\.add",
        r"{\n\1enhancementsTiles.add",
        "mobile check update option guard",
    )

    print("Update configuration finished")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inject self-hosted RustDesk server config and optional branding."
    )

    parser.add_argument("--source-dir", required=True)

    parser.add_argument("--host", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--relay", default="")
    parser.add_argument("--api", default="")

    parser.add_argument("--app-name", default="")
    parser.add_argument("--app-id", default="")
    parser.add_argument("--description", default="")
    parser.add_argument("--company", default="")
    parser.add_argument("--asset-dir", default="")
    parser.add_argument("--website-url", default="")
    parser.add_argument("--privacy-url", default="")
    parser.add_argument("--client-config", default="")
    parser.add_argument("--update-repo", default="")
    parser.add_argument("--update-key-id", default="")
    parser.add_argument("--update-pubkey", default="")
    parser.add_argument("--apt-repo-url", default="")
    parser.add_argument("--apt-repo-key", default="")

    return parser.parse_args()


def main() -> int:
    args = parse_args()

    source_dir = pathlib.Path(args.source_dir).resolve()

    if not source_dir.exists():
        print(f"Source directory not found: {source_dir}", file=sys.stderr)
        return 1

    host = args.host.strip()
    key = args.key.strip()
    relay = args.relay.strip()
    api = args.api.strip()

    app_name = args.app_name.strip()
    app_id = args.app_id.strip()
    description = args.description.strip()
    company = args.company.strip()
    asset_dir = args.asset_dir.strip()
    website_url = args.website_url.strip()
    privacy_url = args.privacy_url.strip()
    client_config = args.client_config.strip()
    update_repo = args.update_repo.strip()
    update_key_id = args.update_key_id.strip()
    update_pubkey = args.update_pubkey.strip()

    try:
        apply_server_config(
            source_dir=source_dir,
            host=host,
            key=key,
            relay=relay,
            api=api,
            client_config=client_config,
        )

        apply_branding(
            source_dir=source_dir,
            app_name=app_name,
            app_id=app_id,
            description=description,
            company=company,
            asset_dir=asset_dir,
        )

        apply_links(
            source_dir=source_dir,
            website_url=website_url,
            privacy_url=privacy_url,
        )

        patch_deb_dependencies(source_dir=source_dir)
        patch_rpm_dependencies(source_dir=source_dir)

        apply_flutter_titles(source_dir=source_dir, app_name=app_name, company=company)

        patch_deb_postinst_apt_repo(
            source_dir=source_dir,
            repo_url=args.apt_repo_url.strip(),
            repo_key=args.apt_repo_key.strip(),
        )

        apply_update_config(
            source_dir=source_dir,
            update_repo=update_repo,
            update_key_id=update_key_id,
            update_pubkey=update_pubkey,
        )

    except Exception as exc:
        print(f"Configuration failed: {exc}", file=sys.stderr)
        return 1

    print("RustDesk customization finished successfully")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
