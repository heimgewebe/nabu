"""Deploy only Nabu's allowlisted Home Assistant custom-component files.

Check an immutable Git revision before applying it. Review any differences first:
    python3 scripts/nabu_deploy.py --check --revision <merged-commit>
    python3 scripts/nabu_deploy.py --apply --revision <merged-commit> --expect-drift <fingerprint>

A managed NixOS generation may instead supply an immutable Nix store release
descriptor, containing the pinned revision and its source store path:
    nabu-deploy --check
    nabu-deploy --apply --expect-drift <fingerprint>
The host wrapper fixes --pinned-release to the generation's descriptor.

No private HA options, Chrome extension, credentials, or other services are modified.
A failed activation restores the changed package files from a private backup.
"""
from __future__ import annotations

import argparse
import ast
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import time
from urllib.request import urlopen

CORE_FILES = ("__init__.py", "manifest.json", "llm.py", "grabowski_client.py",
              "chatgpt_client.py", "radio.py")
MEMORY_FILES = ("conversation_memory.py", "assist_memory.py")
FAMILY_FILES = ("family_read.py",)
FILES = CORE_FILES + MEMORY_FILES + FAMILY_FILES
REPO = Path(__file__).resolve().parents[1]
TARGET = Path.home() / ".local/share/heimgewebe/home-assistant/custom_components/nabu_web"
BACKUPS = Path.home() / ".local/state/nabu-deploy"
UNIT = "heimgewebe-homeassistant.service"
CONTAINER = "heimgewebe-homeassistant"
HEALTH = "http://127.0.0.1:8123/"


def digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, sort_keys=True, ensure_ascii=False) + "\n").encode()


def read_file(path):
    if path.is_symlink():
        raise RuntimeError(f"refusing symlink: {path}")
    if not path.exists():
        return None
    if not stat.S_ISREG(path.stat().st_mode):
        raise RuntimeError(f"not a regular file: {path}")
    return path.read_bytes()


def snapshot(target):
    if target.is_symlink() or not target.is_dir():
        raise RuntimeError(f"Nabu component directory not found: {target}")
    return {name: read_file(target / name) for name in FILES}


def validate_release(files):
    for name in CORE_FILES:
        if not isinstance(files.get(name), bytes) or not files[name]:
            raise ValueError(f"missing or empty release file: {name}")
        if name.endswith(".py"):
            ast.parse(files[name].decode("utf-8"), filename=name)
    manifest = json.loads(files["manifest.json"])
    if not isinstance(manifest, dict) or manifest.get("domain") != "nabu_web":
        raise ValueError("manifest domain is not nabu_web")
    # Earlier releases remain legitimate rollback targets. A new release
    # requires its complete package, not a silently missing family module.
    family_present = files.get("family_read.py")
    if manifest.get("version") in ("0.1.0", "0.2.0"):
        if family_present is not None:
            raise ValueError("unexpected family module in legacy release")
    else:
        if not isinstance(family_present, bytes) or not family_present:
            raise ValueError("missing or empty family release module")
        ast.parse(family_present.decode("utf-8"), filename="family_read.py")
    present = [name for name in MEMORY_FILES if files.get(name) is not None]
    if not present and manifest.get("version") == "0.1.0":
        return  # Pre-memory releases remain valid rollback targets.
    if len(present) != len(MEMORY_FILES):
        raise ValueError("missing or partial conversation memory release")
    for name in MEMORY_FILES:
        if not isinstance(files[name], bytes) or not files[name]:
            raise ValueError(f"missing or empty release file: {name}")
        ast.parse(files[name].decode("utf-8"), filename=name)


def load_release(repo, revision):
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", revision + "^{commit}"],
        text=True, timeout=15).strip()
    paths = {name: f"nixos/system/nabu/{name}" for name in FILES}
    present = set(subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "--name-only", "-r", commit, "--", *paths.values()],
        text=True, timeout=15).splitlines())
    files = {name: (subprocess.check_output(
        ["git", "-C", str(repo), "show", f"{commit}:{path}"], timeout=15)
        if path in present else None) for name, path in paths.items()}
    validate_release(files)
    return commit, files


def load_pinned_release(manifest, *, store_root=Path("/nix/store")):
    """Read the source identity bound by the active Nix generation, never a worktree."""
    def store_object(value):
        if not isinstance(value, (str, Path)):
            raise ValueError("pinned release must name a Nix store object")
        path = Path(value)
        if (path.parent != store_root
                or not re.fullmatch(r"[0-9a-z]{32}-.+", path.name)
                or path.resolve(strict=True) != path):
            raise ValueError("pinned release must name an exact Nix store object")
        return path

    descriptor = read_file(store_object(manifest))
    if descriptor is None:
        raise ValueError("missing pinned release descriptor")
    data = json.loads(descriptor)
    if not isinstance(data, dict) or set(data) != {"revision", "source"}:
        raise ValueError("invalid pinned release descriptor")
    revision = data["revision"]
    if not isinstance(revision, str) or not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("pinned release requires an exact Git revision")
    source = store_object(data["source"]) / "nixos/system/nabu"
    if source.resolve(strict=True) != source or not source.is_dir():
        raise ValueError("invalid pinned NABU source directory")
    files = {name: read_file(source / name) for name in FILES}
    validate_release(files)
    return revision, files


def plan(target, commit, release, current):
    entries = {name: {"source": digest(release[name]), "installed": digest(current[name])}
               for name in FILES}
    data = {"revision": commit, "target": str(target),
            "files": entries, "changed": [name for name in FILES
                                          if current[name] != release[name]]}
    data["drift_fingerprint"] = digest(json_bytes(data))
    return data


def atomic_write(path, data):
    fd, tmp = tempfile.mkstemp(prefix=".nabu-deploy-", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def run(*argv):
    subprocess.run(argv, check=True, timeout=60)


def active():
    run("systemctl", "--user", "is-active", "--quiet", UNIT)


def smoke():
    # Import using the real HA Python and installed package, without calling tools.
    run("podman", "exec", CONTAINER, "python", "-B", "-X",
        "pycache_prefix=/tmp/nabu-deploy-import", "-c",
        "import sys; sys.path.insert(0, '/config'); "
        "import custom_components.nabu_web.llm as n; "
        "result=n.async_get_tools(None,None,n.LLM_API_ASSIST); "
        "names={t.name for t in result.tools}; "
        "assert {'nabu_web__search','nabu_web__read_page','nabu_web__browser',"
        "'nabu_web__play_music','nabu_web__grabowski','nabu_web__grabowski_request',"
        "'nabu_web__chatgpt','nabu_web__weather'} <= names")


def restart():
    run("systemctl", "--user", "restart", UNIT)


def health():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            with urlopen(HEALTH, timeout=3) as response:
                if response.status == 200:
                    active()
                    return
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(1)
    raise RuntimeError("Home Assistant did not become healthy after restart")


def deploy(target, backups, commit, release, expected, *,
           check_active=active, import_smoke=smoke, restart_service=restart,
           verify_health=health):
    validate_release(release)
    before = snapshot(target)
    planned = plan(target, commit, release, before)
    if planned["drift_fingerprint"] != expected:
        raise RuntimeError("drift changed; run --check again before applying")
    changed = planned["changed"]
    if not changed:
        return {"status": "already_current", **planned}
    check_active()
    backups.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=commit[:12] + "-", dir=backups))
    for name in changed:
        if before[name] is not None:
            atomic_write(backup / name, before[name])
    atomic_write(backup / "plan.json", json_bytes(planned))
    written = []
    restarted = False
    try:
        for name in changed:
            if read_file(target / name) != before[name]:
                raise RuntimeError(f"installed file changed during deploy: {name}")
            if release[name] is None:
                (target / name).unlink()
            else:
                atomic_write(target / name, release[name])
            written.append(name)
        import_smoke()
        restarted = True
        restart_service()
        verify_health()
        if snapshot(target) != release:
            raise RuntimeError("installed package differs after activation")
        return {"status": "applied", "backup": str(backup),
                "revision": commit, "changed": changed,
                "installed_sha256": {name: digest(release[name]) for name in FILES}}
    except (Exception, KeyboardInterrupt) as cause:
        try:
            for name in reversed(written):
                if read_file(target / name) != release[name]:
                    raise RuntimeError(f"concurrent change during rollback: {name}")
                if before[name] is None:
                    (target / name).unlink()
                else:
                    atomic_write(target / name, before[name])
            if restarted:
                restart_service()
                verify_health()
            if snapshot(target) != before:
                raise RuntimeError("rollback readback differs from original package")
        except Exception as failure:
            raise RuntimeError(f"deployment and rollback failed; backup {backup}: {failure}") from cause
        raise RuntimeError(f"deployment failed; original package restored; backup {backup}") from cause


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    origin = parser.add_mutually_exclusive_group()
    origin.add_argument("--revision", help="Git release revision; exact commit for --apply")
    origin.add_argument("--pinned-release", type=Path,
                        help="immutable release descriptor supplied by the NixOS generation")
    parser.add_argument("--expect-drift", help="fingerprint printed by --check for that release")
    args = parser.parse_args(argv)
    if args.apply and (not re.fullmatch("[0-9a-f]{64}", args.expect_drift or "")
                       or (args.pinned_release is None
                           and not re.fullmatch("[0-9a-f]{40}", args.revision or ""))):
        parser.error("--apply requires an exact Git commit or pinned release and --expect-drift from --check")
    try:
        if args.pinned_release is not None:
            commit, release = load_pinned_release(args.pinned_release)
        else:
            commit, release = load_release(REPO, args.revision or "HEAD")
        if args.check:
            result = plan(TARGET, commit, release, snapshot(TARGET))
            result["status"] = "drift" if result["changed"] else "current"
            print(json.dumps(result, indent=2))
            return 1 if result["changed"] else 0
        BACKUPS.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (BACKUPS / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = deploy(TARGET, BACKUPS, commit, release, args.expect_drift)
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError, SyntaxError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
