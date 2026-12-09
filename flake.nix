{
  description = "NABU: independently selectable native application release";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { self, nixpkgs }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs { inherit system; };
      revision = self.rev or (throw "NABU release requires a clean Git revision");
      package = pkgs.callPackage ./package.nix {
        source = self.outPath;
        inherit revision;
      };
    in {
      packages.${system} = {
        nabu = package;
        default = package;
      };
      checks.${system}.release = pkgs.runCommand "nabu-native-release-check" {
        nativeBuildInputs = [ pkgs.python3 ];
      } ''
        export NABU_NATIVE_PACKAGE=${package}
        export NABU_NATIVE_REVISION=${revision}
        ${pkgs.python3}/bin/python3 -B ${self.outPath}/nixos/system/tests/test_nabu_native_release.py
        touch "$out"
      '';
    };
}
