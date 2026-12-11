"""Deploy only Nabu's allowlisted Home Assistant custom-component files.

Check an immutable Git revision before applying it. Review any differences first:
    python3 scripts/nabu_deploy.py --check --revision <merged-commit>
    python3 scripts/nabu_deploy.py --apply --revision <merged-commit> --expect-drift <fingerprint>

A managed NixOS generation may instead supply an immutable Nix store release
descriptor, containing the pinned revision and its source store path:
    nabu-deploy --check
    nabu-deploy --apply --expect-drift <fingerprint>
The host wrapper fixes --pinned-release to the generation's descriptor.

Use --check-all to additionally inspect the installed native Assist grammar,
intent handlers, and public ChatGPT sender files without changing anything.
Neither check establishes an authenticated dialogue, browser activation or
actual device effects. No private HA options, Chrome extension, credentials,
or other services are modified by package deployment. A failed activation
restores the changed package files from a private backup.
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
SERVICE_FILES = ("services.yaml",)
FILES = CORE_FILES + MEMORY_FILES + FAMILY_FILES + SERVICE_FILES
GRAMMAR = "assist_profile/native_commands.yaml"
HANDLERS = "assist_profile/native_intent_scripts.yaml"
SENDER_FILES = {
    "manifest.json": "chatgpt_sender.manifest.json",
    "background.js": "chatgpt_sender.background.js",
    "maintenance.html": "chatgpt_sender.maintenance.html",
    "maintenance.js": "chatgpt_sender.maintenance.js",
    "receipt_host.py": "chatgpt_sender_receipt.py",
}
SURFACE_FILES = (GRAMMAR, HANDLERS, *SENDER_FILES.values())
SENDER_DIR = Path.home() / ".local/share/heimgewebe/nabu-chatgpt-autosend-extension"
NATIVE_HOST = Path.home() / ".config/google-chrome/NativeMessagingHosts/net.heimgewebe.nabu_receipt.json"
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
    # Earlier releases remain legitimate rollback targets. The current
    # component includes native HA service descriptions in its package.
    services = files.get("services.yaml")
    if manifest.get("version") not in ("0.1.0", "0.2.0", "0.3.0"):
        if not isinstance(services, bytes) or not services.strip():
            raise ValueError("missing or empty service descriptions")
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


def load_release(repo, revision, *, additional_files=()):
    commit = subprocess.check_output(
        ["git", "-C", str(repo), "rev-parse", "--verify", revision + "^{commit}"],
        text=True, timeout=15).strip()
    paths = {name: f"nixos/system/nabu/{name}" for name in (*FILES, *additional_files)}
    present = set(subprocess.check_output(
        ["git", "-C", str(repo), "ls-tree", "--name-only", "-r", commit, "--", *paths.values()],
        text=True, timeout=15).splitlines())
    files = {name: (subprocess.check_output(
        ["git", "-C", str(repo), "show", f"{commit}:{path}"], timeout=15)
        if path in present else None) for name, path in paths.items()}
    validate_release(files)
    return commit, files


def load_pinned_release(manifest, *, store_root=Path("/nix/store"), additional_files=()):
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
    for name in additional_files:
        path = source / name
        if not path.is_relative_to(source) or ".." in path.relative_to(source).parts:
            raise ValueError("invalid additional release path")
        for parent in path.parents:
            if parent == source:
                break
            if parent.is_symlink():
                raise ValueError("symlink in additional release path")
        files[name] = read_file(path)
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


# Use the installed HA Python/PyYAML. Compose nodes without resolving !include,
# !secret or executing constructors from the private configuration. Only the
# versioned intent names and comparison states cross the container boundary.
INTENT_PROBE = r"""
import json
from pathlib import Path
import re
import sys
import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

TAG = "tag:yaml.org,2002:"

def mapping(node):
    if not isinstance(node, MappingNode) or node.tag != TAG + "map":
        raise ValueError("unsupported mapping")
    result = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode) or key.tag != TAG + "str" or key.value in result:
            raise ValueError("ambiguous mapping")
        result[key.value] = value
    return result

def normalized(node, depth=0):
    if depth > 64:
        raise ValueError("unsupported nested node")
    if isinstance(node, ScalarNode) and node.tag in {
        TAG + t for t in ("str", "null", "bool", "int", "float")
    }:
        return (node.tag, node.value)
    if isinstance(node, SequenceNode) and node.tag == TAG + "seq":
        return [normalized(value, depth + 1) for value in node.value]
    if isinstance(node, MappingNode):
        return {key: normalized(value, depth + 1) for key, value in mapping(node).items()}
    raise ValueError("unsupported node")

try:
    expected = mapping(yaml.compose(sys.stdin.read(), Loader=yaml.SafeLoader))
    if not expected or any(not re.fullmatch(r"Nabu[A-Za-z0-9]+", name) for name in expected):
        raise ValueError("unexpected source intent names")
    path = Path(sys.argv[1])
    if path.is_symlink():
        raise ValueError("unexpected configuration path")
    root = mapping(yaml.compose(path.read_text(encoding="utf-8"), Loader=yaml.SafeLoader))
    actual = mapping(root["intent_script"]) if "intent_script" in root else {}
    states = {}
    for name, value in expected.items():
        try:
            wanted = normalized(value)
            states[name] = ("missing" if name not in actual else
                            "current" if normalized(actual[name]) == wanted else "drift")
        except Exception:
            states[name] = "unavailable"
    print(json.dumps({"handlers": states}))
except Exception:
    # Exceptions from YAML may contain private configuration text.
    print(json.dumps({"reason": "unreadable_or_unsupported_intent_mapping"}))
"""


def compare_handlers(expected):
    if not expected:
        return {"source": "unavailable"}
    try:
        result = subprocess.run(
            ["podman", "exec", "-i", CONTAINER, "python", "-B", "-c",
             INTENT_PROBE, "/config/configuration.yaml"],
            input=expected, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=30, check=False,
        )
        data = json.loads(result.stdout) if result.returncode == 0 else {}
        handlers = data.get("handlers")
        if (isinstance(handlers, dict) and handlers
                and all(re.fullmatch(r"Nabu[A-Za-z0-9]+", key)
                        and state in ("current", "missing", "drift", "unavailable")
                        for key, state in handlers.items())):
            return handlers
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        pass
    return {"intent_mapping": "unavailable"}


def public_file_state(path, expected):
    if not expected:
        return "unavailable"
    try:
        actual = read_file(path)
        return "missing" if actual is None else "current" if actual == expected else "drift"
    except (OSError, RuntimeError):
        return "unavailable"


def private_metadata_state(path, *, executable=False):
    """Check only file identity/permissions; never read key or content bytes."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unavailable"
    needed = 0o500 if executable else 0o400
    if not stat.S_ISREG(info.st_mode):
        return "unavailable"
    return ("current" if info.st_uid == os.getuid()
            and info.st_mode & 0o077 == 0
            and info.st_mode & needed == needed else "drift")


def native_host_state(path, extension):
    try:
        raw = read_file(path)
        if raw is None:
            return "missing"
        actual = json.loads(raw)
        extension_id = hashlib.sha256(str(extension.resolve()).encode()).hexdigest()[:32].translate(
            str.maketrans("0123456789abcdef", "abcdefghijklmnop"))
        expected = {
            "name": "net.heimgewebe.nabu_receipt",
            "type": "stdio",
            "path": str((extension / "receipt_host.py").resolve()),
            "allowed_origins": ["chrome-extension://" + extension_id + "/"],
        }
        return "current" if all(actual.get(k) == v for k, v in expected.items()) else "drift"
    except (OSError, RuntimeError, ValueError, AttributeError):
        return "unavailable"


def check_surfaces(release, *, ha_root, extension, native_host, handler_probe=compare_handlers):
    grammar = public_file_state(
        ha_root / "custom_sentences/de/nabu_native_commands.yaml", release.get(GRAMMAR))
    handlers = handler_probe(release.get(HANDLERS))
    if extension.is_symlink() or (extension.exists() and not extension.is_dir()):
        sender = {"extension_directory": "unavailable"}
    else:
        sender = {name: public_file_state(extension / name, release.get(source))
                  for name, source in SENDER_FILES.items()}
        sender.update({
            "generated_content_metadata": private_metadata_state(extension / "content.js"),
            "native_receipt_host_metadata": private_metadata_state(
                extension / "receipt_host.py", executable=True),
            "native_host_binding": native_host_state(native_host, extension),
        })
    sender.update({
        "sender_key_metadata": private_metadata_state(ha_root / ".nabu-chatgpt-autosend.key"),
        "receipt_store_metadata": private_metadata_state(ha_root / ".nabu-chatgpt-send-receipts.json"),
    })
    return {"native_grammar": grammar, "native_handlers": handlers, "sender": sender}


def all_surface_status(component_changed, surfaces):
    states = [surfaces["native_grammar"], *surfaces["native_handlers"].values(),
              *surfaces["sender"].values()]
    if "unavailable" in states:
        return "unavailable", 2
    if component_changed or any(state != "current" for state in states):
        return "drift", 1
    return "current", 0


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
        "from pathlib import Path; import yaml; "
        "meta=Path('/config/custom_components/nabu_web/services.yaml'); "
        "assert not meta.exists() or isinstance(yaml.safe_load(meta.read_text()), dict); "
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
    mode.add_argument("--check", action="store_true", help="check the deployable component only")
    mode.add_argument("--check-all", action="store_true",
                      help="also check native grammar/handlers and public sender installation")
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
        extra = {"additional_files": SURFACE_FILES} if args.check_all else {}
        if args.pinned_release is not None:
            commit, release = load_pinned_release(args.pinned_release, **extra)
        else:
            commit, release = load_release(REPO, args.revision or "HEAD", **extra)
        if args.check or args.check_all:
            result = plan(TARGET, commit, release, snapshot(TARGET))
            result["status"] = "drift" if result["changed"] else "current"
            exit_code = 1 if result["changed"] else 0
            if args.check_all:
                result["component_status"] = result["status"]
                result["surface_checks"] = check_surfaces(
                    release, ha_root=TARGET.parent.parent, extension=SENDER_DIR, native_host=NATIVE_HOST)
                result["status"], exit_code = all_surface_status(
                    result["changed"], result["surface_checks"])
                result["scope"] = "component files, native grammar/handlers, public sender files and private file metadata"
                result["drift_fingerprint_scope"] = "component only"
                result["not_checked"] = [
                    "private key/content/receipt bytes", "resolved YAML includes",
                    "model and pipeline configuration", "loaded Chrome extension",
                    "authenticated dialogue, actual audio or device effects",
                ]
            print(json.dumps(result, indent=2))
            return exit_code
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
