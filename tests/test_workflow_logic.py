"""Regression tests for logic embedded in the GitHub workflow files.

The Python and bash bodies are extracted verbatim from the workflow YAML so
the tests exercise the real code paths. GitHub API access is provided by a
fake ``gh`` executable on PATH, driven by per-test scenario directories.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BUILD_YML = ROOT / ".github" / "workflows" / "build.yml"
MONITOR_YML = ROOT / ".github" / "workflows" / "upstream-monitor.yml"
PAGES_YML = ROOT / ".github" / "workflows" / "pages.yml"


def _job_region(text: str, job: str) -> list[str]:
    """Return the lines of a job block (two-space indent) from a workflow."""
    lines = text.splitlines()
    start = next(
        i for i, line in enumerate(lines) if re.fullmatch(rf"  {re.escape(job)}:\s*", line)
    )
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if re.fullmatch(r"  [A-Za-z_][A-Za-z0-9_]*:\s*", lines[i]):
            end = i
            break
    return lines[start:end]


def extract_run(workflow: pathlib.Path, job: str, step_name: str) -> str:
    """Extract the dedented body of a ``run: |`` block inside a named step."""
    lines = _job_region(workflow.read_text(encoding="utf-8"), job)
    step_idx = next(
        i
        for i, line in enumerate(lines)
        if re.fullmatch(rf"\s+- name: {re.escape(step_name)}\s*", line)
    )
    run_idx = next(
        i
        for i in range(step_idx + 1, len(lines))
        if re.fullmatch(r"\s+run: \|", lines[i])
        or re.fullmatch(r"- name: .*", lines[i].strip())
    )
    assert re.fullmatch(r"\s+run: \|", lines[run_idx]), (
        f"step {step_name!r} in {job} has no run: | block"
    )
    body: list[str] = []
    for line in lines[run_idx + 1 :]:
        if line.strip() and not line.startswith("          "):
            break
        body.append(line)
    return "\n".join(line.removeprefix("          ") for line in body)


def extract_python_heredoc(run_block: str) -> str:
    match = re.search(r"python3 -? ?<<'PY'\n(?P<body>.*?)\nPY\n", run_block, re.DOTALL)
    assert match, "no python heredoc found"
    return match.group("body")


FAKE_GH = """#!/usr/bin/env bash
# Fake gh driven by a scenario directory:
#   $GH_SCENARIO/get_<sanitized-path>      -> JSON for GET calls
#   $GH_SCENARIO/jq_output                 -> text emitted for --jq calls
#   $GH_SCENARIO/tag_status                -> "ok" or "notfound" for tag lookups
# Every invocation is appended to $GH_CALLS; request bodies go to $GH_CALLS.body
echo "CALL $*" >> "$GH_CALLS"
if [ "$1" = "workflow" ]; then exit 0; fi
if [ "$1" = "release" ] && [ "$2" = "download" ]; then
  shift 2
  tag="$1"; shift
  dir="."; pattern=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --repo) shift ;;
      --pattern) shift; pattern="$1" ;;
      --dir) shift; dir="$1" ;;
      --clobber) ;;
    esac
    shift
  done
  mkdir -p "$dir"
  cp "$GH_SCENARIO/deb/$pattern" "$dir/$pattern"
  exit 0
fi
if [ "$1" = "api" ]; then shift; fi
slurp=0
method="GET"
path=""
while [ $# -gt 0 ]; do
  case "$1" in
    --paginate) ;;
    --slurp) slurp=1 ;;
    --method) shift; method="$1" ;;
    --jq) shift; cat "$GH_SCENARIO/jq_output"; exit 0 ;;
    --input) shift; cat >> "$GH_CALLS.body" ;;
    -F|-f|--field|--raw-field) shift ;;
    *) path="$1" ;;
  esac
  shift
done
key="$(printf '%s' "$path" | tr '/?&=.' '_____')"
if [ "$method" = "GET" ]; then
  file="$GH_SCENARIO/get_$key"
  if [ -n "$GH_TAG_STATUS" ] && [ "$GH_TAG_STATUS" = "notfound" ] \
      && printf '%s' "$path" | grep -q "releases/tags/"; then
    echo "gh: Not Found (HTTP 404)" >&2
    exit 1
  fi
  if [ ! -f "$file" ]; then
    echo "gh: no canned response for $path" >&2
    exit 1
  fi
  if [ "$slurp" -eq 1 ]; then
    printf '[%s]\\n' "$(cat "$file")"
  else
    cat "$file"
  fi
  exit 0
fi
# writes just succeed; the payload already landed in $GH_CALLS.body
echo "WRITE $method $path" >> "$GH_CALLS"
echo '{}'
"""

FAKE_GIT = """#!/usr/bin/env bash
if [ "$1" = "check-ref-format" ]; then
  case "$2" in
    *..*|*' '*|*'~'*|*'^'*|*':'*|*'?'*|*'*'*|*'['*) exit 1 ;;
  esac
  exit 0
fi
if [ "$1" = "ls-remote" ]; then
  pattern="${!#}"
  case "$pattern" in
    refs/tags/*) cat "$GIT_SCENARIO/tags" ;;
    refs/heads/*) cat "$GIT_SCENARIO/heads" ;;
    *) exit 1 ;;
  esac
  exit 0
fi
if [ "$1" = "-C" ]; then
  exit 0
fi
echo "unexpected git call: $*" >&2
exit 2
"""


def make_tool(tmpdir: pathlib.Path, name: str, content: str) -> None:
    tool = tmpdir / name
    tool.write_text(content)
    tool.chmod(tool.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def needs_json(**results: str) -> str:
    return json.dumps({job: {"result": res} for job, res in results.items()})


class TestBuildStatusIssue(unittest.TestCase):
    """Exercises the embedded python of the build_status_issue job."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="issue-job-"))
        self.scenario = self.tmp / "scenario"
        self.scenario.mkdir()
        self.calls = self.tmp / "calls"
        self.body = self.tmp / "calls.body"
        make_tool(self.tmp, "gh", FAKE_GH)

        script = extract_python_heredoc(
            extract_run(BUILD_YML, "build_status_issue", "Update build status issue")
        )
        self.script = self.tmp / "issue.py"
        self.script.write_text(script)

    def env(self, needs: str, run_id: str = "42", ref: str = "1.5.5", **platforms) -> dict:
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{self.tmp}:{os.environ['PATH']}",
                "GITHUB_REPOSITORY": "greensec/rustdesk-client",
                "GITHUB_RUN_ID": run_id,
                "RUN_URL": f"https://github.com/greensec/rustdesk-client/actions/runs/{run_id}",
                "RUN_ATTEMPT": "1",
                "RUSTDESK_REF": ref,
                "NEEDS_JSON": needs,
                "GH_CALLS": str(self.calls),
                "GH_SCENARIO": str(self.scenario),
                "GH_TOKEN": "fake",
            }
        )
        for name in ("LINUX", "WINDOWS", "MACOS_X64", "MACOS_ARM64", "ANDROID"):
            env[f"BUILD_{name}"] = "true" if platforms.get(name.lower(), False) else "false"
        return env

    def issues(self, *items: dict) -> None:
        (self.scenario / "get_repos_greensec_rustdesk-client_issues_state_open_per_page_100").write_text(
            json.dumps(list(items))
        )

    def comments(self, number: int, *bodies: str) -> None:
        key = f"get_repos_greensec_rustdesk-client_issues_{number}_comments_per_page_100"
        (self.scenario / key).write_text(json.dumps([{"body": b} for b in bodies]))

    def run_script(self, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["python3", str(self.script)],
            env=env,
            capture_output=True,
            text=True,
            cwd=self.tmp,
            check=False,
        )

    def calls_text(self) -> str:
        return self.calls.read_text() if self.calls.exists() else ""

    def test_failure_creates_issue(self):
        self.issues()
        needs = needs_json(
            preflight="success",
            generate_bridge="success",
            linux="failure",
            linux_appimage="skipped",
            linux_flatpak="skipped",
            publish_release="skipped",
        )
        proc = self.run_script(self.env(needs, linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = self.calls_text()
        self.assertIn("POST repos/greensec/rustdesk-client/issues ", calls + " ")
        body = self.body.read_text()
        self.assertIn("Build failing for RustDesk 1.5.5", body)
        self.assertIn("rustdesk-client-build-status:", body)
        self.assertIn("`linux`: `failure`", body)

    def test_failure_comments_on_existing_issue(self):
        self.issues(
            {
                "number": 7,
                "title": "Build failing for RustDesk 1.5.5",
                "body": "<!-- rustdesk-client-build-status:{} -->",
            },
            {"number": 8, "title": "Unrelated issue", "body": "nothing"},
        )
        self.comments(7)
        needs = needs_json(preflight="success", generate_bridge="success", linux="failure",
                           publish_release="skipped")
        proc = self.run_script(self.env(needs, linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = self.calls_text()
        self.assertIn("POST repos/greensec/rustdesk-client/issues/7/comments", calls)
        self.assertNotIn("POST repos/greensec/rustdesk-client/issues ", calls.replace("issues/7", "issuesX"))

    def test_same_run_not_reported_twice(self):
        self.issues(
            {
                "number": 7,
                "title": "Build failing for RustDesk 1.5.5",
                "body": "<!-- rustdesk-client-build-status:{} -->",
            }
        )
        self.comments(7, "<!-- rustdesk-client-build-run:42 --> earlier failure")
        needs = needs_json(preflight="success", generate_bridge="success", linux="failure",
                           publish_release="skipped")
        proc = self.run_script(self.env(needs, run_id="42", linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("WRITE POST", self.calls_text())

    def test_recovery_closes_issue_when_all_failures_covered(self):
        self.issues(
            {
                "number": 9,
                "title": "Build failing for RustDesk 1.5.5",
                "body": (
                    "<!-- rustdesk-client-build-status:{} -->\n"
                    '<!-- rustdesk-client-build-failure:{"ref":"1.5.5","failed_jobs":["linux"]} -->'
                ),
            }
        )
        self.comments(9)
        needs = needs_json(preflight="success", generate_bridge="success", linux="success",
                           linux_appimage="success", linux_flatpak="success",
                           publish_release="success")
        proc = self.run_script(self.env(needs, linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        calls = self.calls_text()
        self.assertIn("WRITE POST repos/greensec/rustdesk-client/issues/9/comments", calls)
        self.assertIn("WRITE PATCH repos/greensec/rustdesk-client/issues/9", calls)

    def test_partial_recovery_leaves_issue_open(self):
        self.issues(
            {
                "number": 9,
                "title": "Build failing for RustDesk 1.5.5",
                "body": (
                    '<!-- rustdesk-client-build-failure:{"ref":"1.5.5","failed_jobs":["linux","windows"]} -->'
                ),
            }
        )
        self.comments(9)
        needs = needs_json(preflight="success", generate_bridge="success", linux="success",
                           linux_appimage="success", linux_flatpak="success",
                           publish_release="success")
        proc = self.run_script(self.env(needs, linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("WRITE PATCH", self.calls_text())

    def test_success_without_issue_is_noop(self):
        self.issues()
        needs = needs_json(preflight="success", generate_bridge="success", linux="success",
                           linux_appimage="success", linux_flatpak="success",
                           publish_release="success")
        proc = self.run_script(self.env(needs, linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("WRITE", self.calls_text())

    def test_skipped_required_job_counts_as_failure(self):
        self.issues()
        needs = needs_json(preflight="success", generate_bridge="success", windows="skipped",
                           publish_release="success")
        proc = self.run_script(self.env(needs, windows=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("POST repos/greensec/rustdesk-client/issues", self.calls_text())


class TestUpstreamMonitor(unittest.TestCase):
    """Exercises the embedded bash steps of upstream-monitor.yml."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="monitor-"))
        self.scenario = self.tmp / "scenario"
        self.scenario.mkdir()
        self.calls = self.tmp / "calls"
        self.body = self.tmp / "calls.body"
        make_tool(self.tmp, "gh", FAKE_GH)
        self.out_file = self.tmp / "ghout"

        self.step1 = extract_run(
            MONITOR_YML, "check-and-trigger", "Check latest stable upstream RustDesk release"
        )
        self.step2 = extract_run(
            MONITOR_YML, "check-and-trigger", "Check if that release already exists in this repo"
        )
        self.step3 = extract_run(
            MONITOR_YML, "check-and-trigger", "Trigger build if stable release is missing"
        )

    def env(self, **extra) -> dict:
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{self.tmp}:{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(self.out_file),
                "GH_CALLS": str(self.calls),
                "GH_SCENARIO": str(self.scenario),
                "GH_TOKEN": "fake",
                "TARGET_REPO": "greensec/rustdesk-client",
            }
        )
        env.update(extra)
        return env

    def outputs(self) -> str:
        return self.out_file.read_text() if self.out_file.exists() else ""

    def step1_tag(self, tag: str) -> str:
        (self.scenario / "jq_output").write_text(tag + "\n")
        return tag

    def test_missing_release_triggers_dispatch(self):
        tag = self.step1_tag("1.5.5")
        proc = subprocess.run(["bash", "-c", self.step1], env=self.env(), capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"tag={tag}", self.outputs())

        env = self.env(UPSTREAM_TAG=tag, GH_TAG_STATUS="notfound")
        proc = subprocess.run(["bash", "-c", self.step2], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("exists=false", self.outputs())

        proc = subprocess.run(
            ["bash", "-c", self.step3], env=self.env(UPSTREAM_TAG=tag), capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("CALL workflow run build.yml", self.calls.read_text())
        self.assertIn(f"-f release_tag={tag}", self.calls.read_text())

    def test_existing_stable_release_skips_dispatch(self):
        tag = self.step1_tag("1.5.5")
        (self.scenario / "get_repos_greensec_rustdesk-client_releases_tags_1_5_5").write_text(
            json.dumps({"tag_name": tag, "draft": False, "prerelease": False})
        )
        proc = subprocess.run(
            ["bash", "-c", self.step2], env=self.env(UPSTREAM_TAG=tag), capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("exists=true", self.outputs())

    def test_draft_release_counts_as_missing(self):
        tag = "1.5.5"
        (self.scenario / "get_repos_greensec_rustdesk-client_releases_tags_1_5_5").write_text(
            json.dumps({"tag_name": tag, "draft": True, "prerelease": False})
        )
        proc = subprocess.run(
            ["bash", "-c", self.step2], env=self.env(UPSTREAM_TAG=tag), capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("exists=false", self.outputs())

    def test_non_semver_upstream_tag_fails(self):
        self.step1_tag("nightly")
        proc = subprocess.run(["bash", "-c", self.step1], env=self.env(), capture_output=True, text=True, check=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("not a stable semver tag", proc.stderr)

    def test_lookup_api_error_fails(self):
        proc = subprocess.run(
            ["bash", "-c", self.step2],
            env=self.env(UPSTREAM_TAG="1.5.5"),  # no canned response, no notfound flag
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)


class TestPreflight(unittest.TestCase):
    """Exercises the input-validation half of the preflight resolve step.

    Fake git answers ls-remote from scenario files so no network is needed.
    """

    SHA = "c8fcee54fa301850cbe22190e0c2dc38ba4f67bf"

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="preflight-"))
        self.scenario = self.tmp / "scenario"
        self.scenario.mkdir()
        (self.scenario / "tags").write_text("")
        (self.scenario / "heads").write_text("")
        self.calls = self.tmp / "calls"
        self.body = self.tmp / "calls.body"
        make_tool(self.tmp, "gh", FAKE_GH)
        make_tool(self.tmp, "git", FAKE_GIT)
        self.out_file = self.tmp / "ghout"
        self.script = extract_run(
            BUILD_YML, "preflight", "Validate inputs and resolve upstream ref"
        )

    def env(self, ref: str = "1.5.5", tag: str = "", **platforms) -> dict:
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{self.tmp}:{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(self.out_file),
                "GH_CALLS": str(self.calls),
                "GH_SCENARIO": str(self.scenario),
                "GIT_SCENARIO": str(self.scenario),
                "RUSTDESK_REF": ref,
                "RELEASE_TAG": tag,
            }
        )
        for name in ("LINUX", "WINDOWS", "MACOS_X64", "MACOS_ARM64", "ANDROID"):
            env[f"BUILD_{name}"] = "true" if platforms.get(name.lower(), False) else "false"
        return env

    def run_step(self, env: dict) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", "-c", self.script], env=env, capture_output=True, text=True, cwd=self.tmp, check=False
        )

    def test_no_platform_selected_fails(self):
        proc = self.run_step(self.env())
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("At least one platform", proc.stderr)

    def test_empty_ref_fails(self):
        proc = self.run_step(self.env(ref=""))
        self.assertNotEqual(proc.returncode, 0)

    def test_ref_with_whitespace_fails(self):
        proc = self.run_step(self.env(ref="1.5.5 ; rm -rf /", linux=True))
        self.assertNotEqual(proc.returncode, 0)

    def test_tag_resolution(self):
        (self.scenario / "tags").write_text(f"{self.SHA}\trefs/tags/1.5.5\n")
        proc = self.run_step(self.env(ref="1.5.5", tag="1.5.5", linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"resolved_ref={self.SHA}", self.out_file.read_text())

    def test_annotated_tag_prefers_deref(self):
        (self.scenario / "tags").write_text(
            f"aaaabbbb{'0' * 32}\trefs/tags/1.5.5\n{self.SHA}\trefs/tags/1.5.5^{{}}\n"
        )
        proc = self.run_step(self.env(ref="1.5.5", linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"resolved_ref={self.SHA}", self.out_file.read_text())

    def test_ambiguous_ref_fails(self):
        (self.scenario / "tags").write_text(f"{self.SHA}\trefs/tags/main\n")
        (self.scenario / "heads").write_text(f"{self.SHA}\trefs/heads/main\n")
        proc = self.run_step(self.env(ref="main", linux=True))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("ambiguous", proc.stderr)

    def test_release_tag_requires_exact_tag(self):
        (self.scenario / "heads").write_text(f"{self.SHA}\trefs/heads/feature\n")
        proc = self.run_step(self.env(ref="feature", tag="feature", linux=True))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("exact upstream tag", proc.stderr)

    def test_branch_ref_resolves(self):
        (self.scenario / "heads").write_text(f"{self.SHA}\trefs/heads/master\n")
        proc = self.run_step(self.env(ref="master", tag="", linux=True))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"resolved_ref={self.SHA}", self.out_file.read_text())


class TestAptRepoResolution(unittest.TestCase):
    """Exercises the "Resolve APT repository URL" python heredoc from preflight.

    The key gate keeps forks without APT keys from failing validation: no
    APT_PUBLIC_KEY means an empty apt_repo_url output, unless the user
    explicitly asked for a repo URL (a misconfiguration worth failing on).
    """

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="apt-resolve-"))
        self.out_file = self.tmp / "ghout"
        run_block = extract_run(BUILD_YML, "preflight", "Resolve APT repository URL")
        self.script = extract_python_heredoc(run_block)

    def env(self, **values) -> dict:
        env = os.environ.copy()
        env.update(
            {
                "GITHUB_OUTPUT": str(self.out_file),
                "APT_REPO_URL": "",
                "APT_PUBLIC_KEY": "",
                "PAGES_URL": "",
                "PAGES_BASEURL": "",
                "REPO_OWNER": "greensec",
                "REPO_NAME": "rustdesk-client",
            }
        )
        env.update(values)
        return env

    def run_step(self, env: dict) -> subprocess.CompletedProcess:
        self.out_file.unlink(missing_ok=True)
        return subprocess.run(
            ["python3", "-c", self.script], env=env, capture_output=True, text=True, check=False
        )

    def output_url(self) -> str:
        for line in self.out_file.read_text().splitlines():
            if line.startswith("apt_repo_url="):
                return line.split("=", 1)[1]
        raise AssertionError("no apt_repo_url output written")

    def test_key_and_explicit_url_wins(self):
        proc = self.run_step(
            self.env(APT_PUBLIC_KEY="key", APT_REPO_URL="https://apt.example.com/repo")
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.output_url(), "https://apt.example.com/repo")

    def test_key_and_pages_url_appends_repo(self):
        proc = self.run_step(self.env(APT_PUBLIC_KEY="key", PAGES_URL="https://dl.example.com/clients"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.output_url(), "https://dl.example.com/clients/repo")

    def test_key_only_default_project_site(self):
        proc = self.run_step(self.env(APT_PUBLIC_KEY="key"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.output_url(), "https://greensec.github.io/rustdesk-client/repo")

    def test_key_only_owner_site_skips_repo_name(self):
        proc = self.run_step(self.env(APT_PUBLIC_KEY="key", REPO_NAME="greensec.github.io"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.output_url(), "https://greensec.github.io/repo")

    def test_no_key_outputs_empty_url(self):
        proc = self.run_step(self.env())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.output_url(), "")
        self.assertIn("injection disabled", proc.stdout)

    def test_no_key_with_explicit_url_fails(self):
        proc = self.run_step(self.env(APT_REPO_URL="https://apt.example.com/repo"))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("configure both or neither", proc.stderr)

    def test_http_url_rejected(self):
        proc = self.run_step(self.env(APT_PUBLIC_KEY="key", APT_REPO_URL="http://apt.example.com/repo"))
        self.assertNotEqual(proc.returncode, 0)

    def test_url_with_credentials_rejected(self):
        proc = self.run_step(
            self.env(APT_PUBLIC_KEY="key", APT_REPO_URL="https://user@apt.example.com/repo")
        )
        self.assertNotEqual(proc.returncode, 0)


class TestAptDebVerification(unittest.TestCase):
    """Runs the real "Select latest stable release deb" step from pages.yml
    against a generated DEB and throwaway GPG keys."""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="apt-deb-"))
        self.scenario = self.tmp / "scenario"
        (self.scenario / "deb").mkdir(parents=True)
        self.calls = self.tmp / "calls"
        self.body = self.tmp / "calls.body"
        make_tool(self.tmp, "gh", FAKE_GH)
        self.step = extract_run(
            PAGES_YML, "build", "Select latest stable release deb"
        )
        self.key = self._make_key("apt-main")

    def _make_key(self, uid: str) -> str:
        home = self.tmp / f"gnupg-{uid}"
        home.mkdir(mode=0o700)
        env = dict(os.environ, GNUPGHOME=str(home))
        subprocess.run(
            [
                "gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                "--quick-gen-key", f"{uid} <{uid}@test>", "rsa2048", "sign", "0",
            ],
            env=env, check=True, capture_output=True,
        )
        out = subprocess.run(
            ["gpg", "--batch", "--armor", "--export", f"{uid} <{uid}@test>"],
            env=env, check=True, capture_output=True, text=True,
        )
        return out.stdout

    def _make_deb(self, name: str, package: str = "rustdesk",
                  version: str = "1.5.3", embedded_key: str | None = None) -> pathlib.Path:
        key = embedded_key if embedded_key is not None else self.key
        src = self.tmp / f"src-{name}"
        debian = src / "DEBIAN"
        debian.mkdir(parents=True)
        (debian / "control").write_text(
            f"Package: {package}\nVersion: {version}\nSection: net\n"
            f"Priority: optional\nArchitecture: amd64\n"
            f"Maintainer: t <t@t>\nDescription: test\n"
        )
        (debian / "postinst").write_text(
            "#!/bin/sh\nset -e\n"
            "cat > /tmp/x.asc <<'RUSTDESK_CLIENT_APT_KEY'\n"
            f"{key}RUSTDESK_CLIENT_APT_KEY\n"
            "exit 0\n"
        )
        (debian / "postinst").chmod(0o755)
        out = self.scenario / "deb" / name
        subprocess.run(
            ["dpkg-deb", "--build", str(src), str(out)],
            check=True, capture_output=True,
        )
        return out

    def releases(self, *releases: dict) -> None:
        key = "get_repos_greensec_rustdesk-client_releases_per_page_100"
        (self.scenario / key).write_text(json.dumps(list(releases)))

    def run_step(self, apt_public_key: str) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env.update(
            {
                "PATH": f"{self.tmp}:{os.environ['PATH']}",
                "GH_TOKEN": "fake",
                "REPO": "greensec/rustdesk-client",
                "APT_PUBLIC_KEY": apt_public_key,
                "GH_CALLS": str(self.calls),
                "GH_SCENARIO": str(self.scenario),
            }
        )
        workdir = self.tmp / "work"
        workdir.mkdir(exist_ok=True)
        return subprocess.run(
            ["bash", "-c", self.step], env=env, cwd=workdir, capture_output=True, text=True, check=False
        )

    def _release(self, tag: str, assets: list[dict], **flags) -> dict:
        return {
            "tag_name": tag,
            "draft": flags.get("draft", False),
            "prerelease": flags.get("prerelease", False),
            "assets": assets,
        }

    def test_matching_key_succeeds(self):
        import hashlib

        deb = self._make_deb("rustdesk-client-1.5.3-linux-x86_64.deb")
        digest = "sha256:" + hashlib.sha256(deb.read_bytes()).hexdigest()
        self.releases(
            self._release(
                "1.5.3",
                [{"name": deb.name, "digest": digest}],
            )
        )
        proc = self.run_step(self.key)
        self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
        normalized = self.tmp / "work" / "apt-input" / "rustdesk_1.5.3_amd64.deb"
        self.assertTrue(normalized.exists())

    def test_key_mismatch_fails(self):
        other_key = self._make_key("apt-other")
        deb = self._make_deb("rustdesk-client-1.5.3-linux-x86_64.deb", embedded_key=other_key)
        self.releases(self._release("1.5.3", [{"name": deb.name}]))
        proc = self.run_step(self.key)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("does not match the key embedded", proc.stderr)

    def test_wrong_package_name_fails(self):
        deb = self._make_deb(
            "rustdesk-client-1.5.3-linux-x86_64.deb", package="notrustdesk"
        )
        self.releases(self._release("1.5.3", [{"name": deb.name}]))
        proc = self.run_step(self.key)
        self.assertNotEqual(proc.returncode, 0)

    def test_digest_mismatch_fails(self):
        deb = self._make_deb("rustdesk-client-1.5.3-linux-x86_64.deb")
        bad = "sha256:" + "0" * 64
        self.releases(self._release("1.5.3", [{"name": deb.name, "digest": bad}]))
        proc = self.run_step(self.key)
        self.assertNotEqual(proc.returncode, 0)

    def test_no_deb_release_fails(self):
        self.releases(
            self._release("1.5.3", [{"name": "rustdesk-client-1.5.3-windows-x86_64.msi"}])
        )
        proc = self.run_step(self.key)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("No published stable release", proc.stderr)

    def test_prerelease_never_substituted(self):
        deb = self._make_deb("rustdesk-client-1.5.4-linux-x86_64.deb", version="1.5.4")
        self.releases(
            self._release("1.5.4", [{"name": deb.name}], prerelease=True),
            self._release("1.5.3", [{"name": "rustdesk-client-1.5.3-windows-x86_64.msi"}]),
        )
        proc = self.run_step(self.key)
        self.assertNotEqual(proc.returncode, 0)


class TestPublishGuards(unittest.TestCase):
    """Static checks that non-release runs cannot publish anything."""

    def test_release_jobs_gated_on_publish_release(self):
        text = BUILD_YML.read_text()
        for job in ("publish_release", "build_status_issue"):
            region = "\n".join(_job_region(text, job))
            self.assertIn("inputs.publish_release", region, f"{job} is not gated")
        region = "\n".join(_job_region(text, "update_pages"))
        self.assertIn("needs.publish_release.result == 'success'", region)

    def test_publish_release_requires_flag(self):
        region = "\n".join(_job_region(BUILD_YML.read_text(), "publish_release"))
        self.assertRegex(region, r"if:\s*\$?\{?\{?\s*.*publish_release")


if __name__ == "__main__":
    unittest.main()
