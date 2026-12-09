# One immutable source and descriptor for the existing application tools.
# This package can be selected in a user Nix profile without a system switch.
{ lib, writeText, writeShellScriptBin, symlinkJoin, runCommand
, python3, podman, systemd, source, revision }:
assert builtins.match "[0-9a-f]{40}" revision != null;
let
  release = writeText "nabu-release.json" (builtins.toJSON {
    inherit revision;
    source = toString source;
  });
  deploy = writeShellScriptBin "nabu-deploy" ''
    export PATH=${lib.makeBinPath [ podman systemd ]}:$PATH
    exec ${python3}/bin/python3 -B ${source}/scripts/nabu_deploy.py "$@" --pinned-release ${release}
  '';
  sender = writeShellScriptBin "nabu-install-sender" ''
    if [ "$#" -ne 0 ]; then
      echo "Usage: nabu-install-sender" >&2
      exit 2
    fi
    exec ${python3}/bin/python3 -B ${source}/nixos/system/nabu/setup_chatgpt_sender.py
  '';
  evaluation = writeShellScriptBin "nabu-eval" ''
    exec ${python3}/bin/python3 -B ${source}/scripts/nabu_qwen_eval.py "$@"
  '';
  data = runCommand "nabu-release-data" { } ''
    mkdir -p "$out/share/nabu"
    ln -s ${release} "$out/share/nabu/release.json"
    ln -s ${source} "$out/share/nabu/source"
  '';
in symlinkJoin {
  name = "nabu-${builtins.substring 0 12 revision}";
  paths = [ deploy sender evaluation data ];
  meta = {
    description = "NABU immutable application release and existing deployment tools";
    platforms = lib.platforms.linux;
    mainProgram = "nabu-deploy";
  };
}
