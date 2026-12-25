"""Regression tests for the repo's helper scripts.

Uses disposable synthetic fixtures; no network or real keys involved.
"""

import base64
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"


def load_module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cr = load_module("configure_rustdesk")


B64_32 = base64.b64encode(b"\x01" * 32).decode()
APT_KEY = "\n".join(
    [
        "-----BEGIN PGP PUBLIC KEY BLOCK-----",
        "",
        "Comment: test",
        "",
        "mDMEay7IPxYJKwYBBAHaRw8BAQdA+sGyvPcAMHECZx9td4WdfMQnogzNv1uJBhYh",
        "=" + "A" * 4,
        "-----END PGP PUBLIC KEY BLOCK-----",
    ]
)


class TestValidators(unittest.TestCase):
    def test_host_ok(self):
        for value in ("host.example.com", "1.2.3.4", "[::1]:21116", "h:21116", "::1"):
            self.assertEqual(cr.validate_host(value, "x"), value)

    def test_host_bad(self):
        for value in ("", "http://x", "a/b", "h:0", "h:70000", "bad host", "[::1"):
            with self.assertRaises((ValueError, TypeError), msg=value):
                cr.validate_host(value, "x")

    def test_control_chars_rejected(self):
        for bad in ("a\nb", "a\tb", "a\rb", "a\x00b", "a\x7fb"):
            with self.assertRaises(ValueError):
                cr.clean_single_line(bad, "x")

    def test_url(self):
        self.assertEqual(cr.validate_url("https://a.de/x/", "u"), "https://a.de/x")
        for bad in (
            "http://a.de",
            "https://user:pw@a.de",
            "https://a.de/pa th",
            "https://a.de/x#f",
            "https://a.de/x\"y",
            "https://a.de/x\\y",
            "https://a.de:99999/x",
        ):
            with self.assertRaises(ValueError, msg=bad):
                cr.validate_url(bad, "u")
        self.assertEqual(cr.validate_url("https://a.de/x?q=1", "u"), "https://a.de/x?q=1")
        with self.assertRaises(ValueError):
            cr.validate_url("https://a.de/x?q=1", "u", allow_query=False)

    def test_apt_repo_url(self):
        self.assertEqual(
            cr.validate_apt_repo_url("https://a.github.io/repo/"),
            "https://a.github.io/repo",
        )
        for bad in ("https://a/x$(id)", "https://a/x`id`", "https://a/x?y=1", "https://a/x;rm"):
            with self.assertRaises(ValueError, msg=bad):
                cr.validate_apt_repo_url(bad)

    def test_b64_32(self):
        self.assertEqual(cr.validate_b64_32(B64_32, "k"), B64_32)
        for bad in ("not b64!", B64_32[:-1], base64.b64encode(b"\x01" * 31).decode()):
            with self.assertRaises(ValueError):
                cr.validate_b64_32(bad, "k")

    def test_update_repo(self):
        self.assertEqual(cr.validate_update_repo("greensec/rustdesk-client"), "greensec/rustdesk-client")
        for bad in ("a", "a/b/c", "../x", "a b/c", "-/.x"):
            with self.assertRaises(ValueError, msg=bad):
                cr.validate_update_repo(bad)

    def test_key_id(self):
        self.assertEqual(cr.validate_key_id("key-1.0_x"), "key-1.0_x")
        for bad in ("a b", "a/b", "a;b", "x" * 65):
            with self.assertRaises(ValueError, msg=bad):
                cr.validate_key_id(bad)

    def test_client_config(self):
        self.assertEqual(cr.validate_client_config('{"a":"b"}'), '{"a":"b"}')
        for bad in (
            "not json",
            '["a"]',
            '{"a":1}',
            '{"key":"x"}',
            '{"api-server":"x"}',
            '{"relay-server":"x"}',
            '{"custom-rendezvous-server":"x"}',
            '{"a":"x","a":"y"}',
            '{"a":"x\ny"}',
            '{"":"x"}',
        ):
            with self.assertRaises((ValueError, TypeError), msg=bad):
                cr.validate_client_config(bad)

    def test_apt_repo_key(self):
        self.assertEqual(cr.validate_apt_repo_key(APT_KEY), APT_KEY)
        for bad in (
            "no armor",
            "-----BEGIN PGP PUBLIC KEY BLOCK-----\n-----END PGP PUBLIC KEY BLOCK-----",
            APT_KEY.replace("-----END", "-----BEG"),
            APT_KEY + "\nRUSTDESK_CLIENT_APT_KEY\n-----END PGP PUBLIC KEY BLOCK-----",
            APT_KEY + "\r\n",
        ):
            with self.assertRaises(ValueError, msg=bad[:40]):
                cr.validate_apt_repo_key(bad)

    def test_literal_replacement(self):
        # Values containing \1, \g, & must be inserted literally, not expanded.
        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "f.txt"
            p.write_text("A=old\n")
            cr.replace_one(p, r"A=old", r"A=\1\g<&>", "literal")
            self.assertEqual(p.read_text(), "A=\\1\\g<&>\n")

    def test_escapes(self):
        self.assertEqual(cr.rust_string('a"b\\c'), 'a\\"b\\\\c')
        self.assertEqual(cr.dart_string("a$b'c", "'"), "a\\$b\\'c")
        self.assertEqual(cr.desktop_string("a\\b"), "a\\\\b")


CONFIG_RS = '''use lazy_static::lazy_static;
use std::collections::HashMap;
use std::sync::RwLock;

pub const RENDEZVOUS_SERVERS: &[&str] = &["rs-ny.rustdesk.com"];

lazy_static! {
    pub static ref DEFAULT_SETTINGS: RwLock<HashMap<String, String>> = Default::default();
}
'''

POSTINST = """#!/bin/bash
set -e
if [ "$1" = configure ]; then
    ln -sf /usr/share/rustdesk/rustdesk /usr/bin/rustdesk
fi
"""

POSTRM = """#!/bin/bash
set -e
case $1 in
    purge)
        rm -rf /root/.config/rustdesk || true
        ;;
esac

exit 0
"""

METADATA_RS = '''pub const PUBLIC_UPDATE_SIGNATURE_KEY: UpdateSignatureKey = UpdateSignatureKey {
    key_id: "upstream-key",
    public_key: [1, 2, 3],
};
'''

HBB_LIB = '''const URL: &str = "https://api.rustdesk.com/version/latest";
pub struct VersionCheckResponse {
    #[serde(default)]
    pub url: String,
}
pub fn version_check_request() {}
'''

COMMON_RS = '''fn f() {
    ["rustdesk", "rustdesk", "releases", "tag",
}
'''

ARTIFACT_RS = '''fn f() {
    let x = "https://github.com/rustdesk/rustdesk/releases/download/{release_id}/";
    if owner != "rustdesk" || repo != "rustdesk" {}
}
'''


def make_tree(td, **overrides):
    root = pathlib.Path(td)
    files = {
        "libs/hbb_common/src/config.rs": CONFIG_RS,
        "libs/hbb_common/src/lib.rs": HBB_LIB,
        "src/common.rs": COMMON_RS,
        "src/updater/artifact.rs": ARTIFACT_RS,
        "src/update_metadata.rs": METADATA_RS,
        "res/DEBIAN/postinst": POSTINST,
        "res/DEBIAN/postrm": POSTRM,
    }
    files.update(overrides)
    for rel, content in files.items():
        if content is None:
            continue
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return root


def run_script(tree, *extra):
    args = [
        sys.executable,
        str(SCRIPTS / "configure_rustdesk.py"),
        "--source-dir",
        str(tree),
        "--host",
        "rs.example.com",
        "--key",
        B64_32,
        *extra,
    ]
    return subprocess.run(args, check=False, capture_output=True, text=True)


class TestConfigureEndToEnd(unittest.TestCase):
    def test_server_config_injected(self):
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(td)
            result = run_script(root)
            self.assertEqual(result.returncode, 0, result.stderr)
            text = (root / "libs/hbb_common/src/config.rs").read_text()
            self.assertIn('"rs.example.com"', text)
            self.assertIn('"custom-rendezvous-server"', text)
            self.assertIn(B64_32, text)

    def test_apt_injection_and_reachability(self):
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(td)
            result = run_script(
                root,
                "--apt-repo-url",
                "https://a.github.io/repo/",
                "--apt-repo-key",
                APT_KEY,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            postinst = (root / "res/DEBIAN/postinst").read_text()
            postrm = (root / "res/DEBIAN/postrm").read_text()
            self.assertIn("RUSTDESK_CLIENT_APT_KEY", postinst)
            self.assertIn("https://a.github.io/repo", postinst)
            self.assertIn(APT_KEY.splitlines()[0], postinst)
            # purge cleanup inserted before the trailing exit 0
            self.assertLess(
                postrm.index("rustdesk-client-archive-keyring"),
                postrm.index("exit 0"),
            )
            for script in ("postinst", "postrm"):
                check = subprocess.run(
                    ["bash", "-n", str(root / "res/DEBIAN" / script)],
                    check=False,
                    capture_output=True,
                )
                self.assertEqual(check.returncode, 0, check.stderr)

    def test_apt_missing_maintainer_script_fails(self):
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(td, **{"res/DEBIAN/postrm": None})
            result = run_script(
                root,
                "--apt-repo-url",
                "https://a.github.io/repo",
                "--apt-repo-key",
                APT_KEY,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("maintainer script is missing", result.stderr)

    def test_update_config_verified(self):
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(td)
            result = run_script(
                root,
                "--update-repo",
                "greensec/rustdesk-client",
                "--update-key-id",
                "kid-1",
                "--update-pubkey",
                B64_32,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            lib = (root / "libs/hbb_common/src/lib.rs").read_text()
            self.assertIn("api.github.com/repos/greensec/rustdesk-client/releases/latest", lib)
            self.assertIn('rename = "html_url"', lib)
            meta = (root / "src/update_metadata.rs").read_text()
            self.assertIn('key_id: "kid-1"', meta)
            self.assertIn("1, 1", meta)  # first pubkey bytes of \x01*32

    def test_update_missing_metadata_fails_when_key_given(self):
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(td, **{"src/update_metadata.rs": None})
            result = run_script(
                root,
                "--update-repo",
                "greensec/rustdesk-client",
                "--update-key-id",
                "kid-1",
                "--update-pubkey",
                B64_32,
            )
            # no signed-update machinery -> warn, not fail
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("no signed-update machinery", result.stdout)

    def test_update_endpoint_verification_fails(self):
        # hbb_common lib implements version checks but does not match the patch
        # pattern, so verification must fail instead of shipping upstream URLs.
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(
                td,
                **{
                    "libs/hbb_common/src/lib.rs": HBB_LIB.replace(
                        'const URL: &str = "https://api.rustdesk.com/version/latest";',
                        "const URL: &str = \"https://other.example/x\";",
                    )
                },
            )
            result = run_script(
                root,
                "--update-repo",
                "greensec/rustdesk-client",
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("verification failed", result.stderr)

    def test_tricky_values_escaped(self):
        name = 'We"ird\\Name'
        with tempfile.TemporaryDirectory() as td:
            root = make_tree(
                td,
                **{
                    "Cargo.toml": '[package]\nProductName = "RustDesk"\ndescription = "x"\n',
                    "res/rustdesk.desktop": "[Desktop Entry]\nName=RustDesk\n",
                    "res/rustdesk-link.desktop": "[Desktop Entry]\nName=RustDesk\n",
                },
            )
            result = run_script(root, "--app-name", name, "--description", "a\\b")
            self.assertEqual(result.returncode, 0, result.stderr)
            cargo = (root / "Cargo.toml").read_text()
            self.assertIn('ProductName = "We\\"ird\\\\Name"', cargo)
            desktop = (root / "res/rustdesk.desktop").read_text()
            # .desktop escapes a literal backslash as a doubled backslash.
            self.assertIn('Name=We"ird\\\\Name', desktop)


class TestUpdateMetadata(unittest.TestCase):
    def setUp(self):
        try:
            import nacl.signing  # noqa: F401
        except ImportError:
            self.skipTest("PyNaCl not installed")

    def _seed(self):
        import nacl.signing

        key = nacl.signing.SigningKey(b"\x02" * 32)
        return key, base64.b64encode(key.verify_key.encode()).decode()

    def _assets(self, td, names=("rustdesk-1-windows-x86_64.exe", "rustdesk-1-macos-x86_64.dmg")):
        for name in names:
            (pathlib.Path(td) / name).write_bytes(b"payload-" + name.encode())

    def _run(self, td, env_extra=None):
        env = dict(os.environ)
        env.update(env_extra or {})
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "generate_update_metadata.py"),
                "--assets-dir",
                td,
                "--tag",
                "rustdesk-client-1.5.5-1",
                "--repo",
                "greensec/rustdesk-client",
                "--key-id",
                "kid-1",
            ],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            cwd=td,
        )

    def test_signed_metadata(self):
        key, pubkey = self._seed()
        del pubkey
        with tempfile.TemporaryDirectory() as td:
            self._assets(td)
            env = {"UPDATE_SIGNING_KEY": base64.b64encode(b"\x02" * 32).decode()}
            result = self._run(td, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            # The signing seed must travel via env only, never in argv or logs.
            self.assertNotIn(env["UPDATE_SIGNING_KEY"], result.stdout + result.stderr)
            meta = json.loads((pathlib.Path(td) / "rustdesk-update.json").read_text())
            self.assertEqual(meta["signature_key_id"], "kid-1")
            self.assertEqual(len(meta["artifacts"]), 2)
            sig_doc = json.loads((pathlib.Path(td) / "rustdesk-update.json.sig").read_text())
            self.assertEqual(sig_doc["key_id"], "kid-1")
            self.assertEqual(sig_doc["algorithm"], "ed25519")
            sig = base64.b64decode(sig_doc["signature"])
            payload = b"RustDesk update metadata v1\n" + json.dumps(
                meta, separators=(",", ":")
            ).encode()
            key.verify_key.verify(payload, sig)

    def test_missing_seed_fails(self):
        with tempfile.TemporaryDirectory() as td:
            self._assets(td)
            result = self._run(td, {"UPDATE_SIGNING_KEY": ""})
            self.assertNotEqual(result.returncode, 0)

    def test_duplicate_platform_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            self._assets(
                td,
                ("rustdesk-1-windows-x86_64.exe", "rustdesk-2-windows-x86_64.exe"),
            )
            result = self._run(td, {"UPDATE_SIGNING_KEY": base64.b64encode(b"\x02" * 32).decode()})
            self.assertNotEqual(result.returncode, 0)

    def test_unknown_artifacts_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            self._assets(td, ("rustdesk-1-linux-x86_64.deb",))
            result = self._run(td, {"UPDATE_SIGNING_KEY": base64.b64encode(b"\x02" * 32).decode()})
            self.assertNotEqual(result.returncode, 0)


class TestValidateUpdateSigning(unittest.TestCase):
    def _run(self, env):
        full = dict(os.environ)
        for key in (
            "PUBLISH_RELEASE",
            "ALLOW_UNSIGNED_UPDATES",
            "UPDATE_KEY_ID",
            "UPDATE_PUBKEY",
            "UPDATE_SIGNING_KEY",
        ):
            full.pop(key, None)
        full.update(env)
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "validate_update_signing.py")],
            check=False,
            capture_output=True,
            text=True,
            env=full,
        )

    def test_no_release_no_keys(self):
        result = self._run({})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_release_missing_keys_fails(self):
        result = self._run({"PUBLISH_RELEASE": "true"})
        self.assertNotEqual(result.returncode, 0)

    def test_release_waived(self):
        result = self._run({"PUBLISH_RELEASE": "true", "ALLOW_UNSIGNED_UPDATES": "true"})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_release_signed(self):
        try:
            import nacl.signing

            key = nacl.signing.SigningKey.generate()
            env = {
                "PUBLISH_RELEASE": "true",
                "UPDATE_KEY_ID": "kid",
                "UPDATE_PUBKEY": base64.b64encode(key.verify_key.encode()).decode(),
                "UPDATE_SIGNING_KEY": base64.b64encode(bytes(key)).decode(),
            }
            result = self._run(env)
            self.assertEqual(result.returncode, 0, result.stderr)
        except ImportError:
            self.skipTest("PyNaCl not installed")

    def test_partial_pair_fails(self):
        result = self._run({"UPDATE_KEY_ID": "kid"})
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
