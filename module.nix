{ config, lib, pkgs, utils, ... }:
let
  cfg = config.services.loggerCapture;
  app = pkgs.runCommand "logger-server" {} ''
    mkdir -p "$out"
    cp ${./server.py} "$out/server.py"
    cp ${./logger_notes.py} "$out/logger_notes.py"
    cp -r ${./web} "$out/web"
  '';
in {
  options.services.loggerCapture = {
    enable = lib.mkEnableOption "Logger web capture";
    user = lib.mkOption { type = lib.types.str; description = "Existing account with write access to the vault."; };
    vault = lib.mkOption { type = lib.types.str; description = "Absolute path to an existing Markdown folder or vault."; };
    localChooser = lib.mkOption { type = lib.types.bool; default = false; description = "Opt in to arbitrary folder selection through direct localhost only. Restricted by allowRoots when set."; };
    allowRoots = lib.mkOption { type = lib.types.listOf lib.types.str; default = []; description = "Existing absolute roots available to the local folder chooser. Remote clients remain confined to vault."; };
    editOrigins = lib.mkOption { type = lib.types.listOf lib.types.str; default = []; description = "Exact HTTPS origins allowed only for edits to the configured vault. Invalid origins prevent server startup. Requires an authenticated proxy with a permitted backend Host; does not enable CORS or folder selection."; };
    port = lib.mkOption { type = lib.types.port; default = 8787; };
    desktop.enable = lib.mkEnableOption "the Logger desktop application" // { default = true; };
  };
  config = lib.mkIf cfg.enable {
    assertions = [{ assertion = lib.all (lib.hasPrefix "/") ([ cfg.vault ] ++ cfg.allowRoots); message = "Logger requires absolute vault and chooser root paths."; }];
    systemd.services.logger-capture = {
      description = "Logger vault capture";
      wantedBy = [ "multi-user.target" ];
      unitConfig.RequiresMountsFor = [ cfg.vault ] ++ cfg.allowRoots;
      serviceConfig = {
        User = cfg.user;
        ExecStart = utils.escapeSystemdExecArgs ([ "${pkgs.python3}/bin/python3" "-B" "${app}/server.py" "--vault" cfg.vault "--port" (toString cfg.port) ]
          ++ lib.optional cfg.localChooser "--local-chooser"
          ++ lib.concatMap (root: [ "--allow-root" root ]) cfg.allowRoots
          ++ lib.concatMap (origin: [ "--edit-origin" origin ]) cfg.editOrigins);
        Restart = "on-failure";
        RestartSec = 3;
        NoNewPrivileges = true;
      };
    };
    environment.systemPackages = lib.optional cfg.desktop.enable (import ./default.nix {
      inherit pkgs;
      url = "http://127.0.0.1:${toString cfg.port}";
    });
  };
}
