{ pkgs ? import <nixpkgs> {}, url ? "http://127.0.0.1:8787" }:
let
  launcher = pkgs.writeShellScriptBin "logger-capture" ''
    exec ${pkgs.chromium}/bin/chromium --class=logger-capture \
      --user-data-dir="''${XDG_DATA_HOME:-$HOME/.local/share}/logger-capture/chromium" \
      --app=${pkgs.lib.escapeShellArg url} "$@"
  '';
  desktop = pkgs.makeDesktopItem {
    name = "logger-capture";
    desktopName = "Logger";
    exec = "logger-capture";
    icon = "logger-capture";
    startupWMClass = "logger-capture";
    categories = [ "Office" ];
  };
in pkgs.runCommand "logger-capture" {} ''
  mkdir -p "$out/bin" "$out/share"
  cp -r ${desktop}/share/applications "$out/share/"
  install -Dm644 ${./web/icon-192.png} "$out/share/icons/hicolor/192x192/apps/logger-capture.png"
  ln -s ${launcher}/bin/logger-capture "$out/bin/logger-capture"
''
