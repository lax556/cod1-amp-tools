# Call of Duty 1 AMP Tools

Optional tools for managing the original Call of Duty (2003) Linux 1.5b dedicated server with CubeCoders AMP. Requires Python 3.11 or later and the legitimate game files installed locally.

## Features

- `nameprompt-builder.py` builds or removes a server-only PK3 from the installed stock 1.5 callback. When enabled, it prompts players using a stock default name to choose a custom name. A configurable grace period precedes restriction to the stock spectator team. Renaming opens the team selection menu. The earlier freeze-controls method was ineffective during live testing. It rejects conflicting player callback modifications and never edits the stock archives.
- `name-sync-wrapper.py` launches the native server, passes through its console, and polls the server's Quake RCON status for client slot names. It emits an AMP leave/join pair when a name changes, allowing AMP to update the player list without a client reconnect. It relays shutdown signals to the child server.
- Mod directory validation prevents an invalid `fs_game` selection or a mod from silently overriding AMP's configuration or enabled name-prompt callback.
- Optional native extension loading checks the administrator-supplied shared library's SHA-256 and 32-bit x86 ELF format before preloading it into the game child process.
- The optional [native guard](native/README.md) limits connectionless requests and validates client download paths on the verified Linux 1.5b executable.

These tools require the original game and dedicated server installation. The repository contains helper source code and regression tests. The server-only archive is generated on the server from the existing local installation, and the optional compiled native guard is available as a versioned release asset.

## AMP integration

Download both scripts from a versioned release and verify them against the SHA-256 checksums published with that release. Install Python 3 inside the instance container. The original CoD 1.5b binary and its required i386 libraries must also be installed.

Run the builder before starting the game. Set the final argument to `1` to enable the name prompt or `0` to disable it:

```sh
python3 nameprompt-builder.py /path/to/cod1 1 main
```

The base directory passed to the builder must contain the game's `main` directory. The server configuration supplies `scr_amp_requireName` (0 or 1) and `scr_amp_nameGrace` (seconds). The optional final argument is the selected mod directory, corresponding to the game's `fs_game` setting. It defaults to `main`. Upload a custom mod into a direct child directory of the game base, with a name containing letters, numbers, underscores or hyphens. The original server expects its native game module in the selected mod directory. If the mod supplies no module, the builder creates a relative link to the stock `main/game.mp.i386.so`. Existing mod-provided modules are preserved. A mod which overrides the player callback requires disabling the name prompt or integrating the two mods manually.

To use name synchronization, invoke the native game through the wrapper, passing its usual startup arguments:

```sh
python3 -u name-sync-wrapper.py /path/to/cod1/cod_lnxded [server arguments]
```

The wrapper reads `+set net_port`, `+set net_ip` and `+set rconpassword` from the server arguments and polls via the configured local game address. It does not store the RCON password. Configure AMP to use Quake RCON and to parse the native and synthetic join/leave lines by client slot. The wrapper forwards the standard game console and the synthetic events only when the current name actually changes. Version 1.1.2 also monitors map readiness and engine error banners. If no map readiness line appears within 120 seconds, or the engine prints a fatal ERROR line after its asterisk banner, the wrapper logs the failure and terminates the remaining native process. It allows two seconds for error diagnostics and five seconds for termination before forcing an exit. This prevents AMP waiting indefinitely for a map that never loaded. Normal readiness cancels the startup timeout. Version 1.1.4 reconciles a disappeared player slot after two consecutive RCON status snapshots with matching connectionless player counts. It emits an AMP_PLAYER_MISSING leave event when a native kick was returned only in an RCON response. Failed or truncated status responses do not remove players. Name polling skips requests while there are no tracked players.

### Optional native extensions

The wrapper also supports an explicitly administrator-provided native extension. Place a verified 32-bit Linux x86 shared library named `server-extension.so` beside the wrapper, set `COD1_NATIVE_EXTENSION_ENABLED=1`, and set `COD1_NATIVE_EXTENSION_SHA256` to its expected SHA-256 checksum. The wrapper validates the binary format and digest and supplies `LD_PRELOAD` solely to the native game child. The default is disabled. This feature provides a loading mechanism for extensions whose compatibility and provenance the administrator has independently verified. No third-party extension is bundled, automatically downloaded, or certified as a security patch.

Version 1.1.8 introduced the optional [native guard](native/README.md) release asset, with its source, build script, and regression tests in `native/`. It is tested on the original Linux 1.5b server with stock and corrected rPAM, including actual native UDP and HTTP client downloads and rejection of an unadvertised file request. Version 1.1.9 supports AMP's managed native guard option (`COD1_NATIVE_EXTENSION_ENABLED=managed`), loads `amp-native-guard.so` using its pinned checksum, and preserves the separate uploaded-extension workflow. AMP downloads and verifies the managed guard during Update.

## Compatibility and validation

Tested on the original 1.5b Linux dedicated server in an AMP-managed Debian 12 x86-64 container. Verified native game startup, RCON, player connection, display of the name prompt, in-game name selection, and synchronization of a renamed player to AMP without reconnecting. An original test-only content mod successfully loaded using the selected `fs_game` directory, a stock game-module link, and AMP's stock configuration. Mod directory validation and native extension format/checksum guards have been tested using synthetic files; no third-party library was executed. The control-restriction grace-period behavior and all combinations of third-party mods require further testing.

The builder intentionally accepts the verified stock 1.5 callback and fails if a different callback overrides it. The server-only PK3 convention is documented in the [Call of Duty 1.5 patch notes](https://www.gamefront.com/games/call-of-duty/file/call-of-duty-v1-5-patch).

This is an independent community project for the original Call of Duty. It is not affiliated with Activision or CubeCoders.

## Optional map playlist and PAM installation

The builder can also prepare an AMP-managed `main/amp_rotation.cfg` during pre-start. Pass `--rotation-style` with `custom`, `classic`, `all`, `single` or `playlist`, together with `--rotation-game-type` and `--rotation-single-map`. Custom leaves the existing `sv_mapRotation` in effect. Playlist reads `amp-map-playlist.txt` inside the game base, one friendly map name or BSP code per line. An entry may override the mode using `sd: Harbor` or `Search and Destroy: Harbor`. The builder validates custom map locations, stock Search and Destroy compatibility, and rotation length. It creates a three-map starting playlist if the file is missing.

rPAM 1.11 can be installed on demand with `python3 nameprompt-builder.py /path/to/cod1 --install-pam --pam-url https://example.org/rPAMv111_RELEASE.7z`. Install 7-Zip (`p7zip-full` on Debian) first. The URL is supplied by the administrator and must point to the exact verified release archive. Alternatively upload the original `rPAMv111_RELEASE.7z` to the game root (parent of the game base), and omit the URL. The installer verifies the archive SHA-256 and both extracted PK3s, preserves existing custom files and installs only the two required packages into `rpam111`. Select rPAM 1.11 and Search and Destroy in AMP. Existing verified packages are reused. Version 1.1.7 also corrects the rPAM 1.11 Search and Destroy spawn-script variable error that caused the dedicated server to crash when a player selected a team and weapon. The correction is applied locally to the verified original package, including existing installations at startup. The corrected archive contents are verified before reuse. A real 1.5 client confirmed gameplay after the correction. The stock name prompt is automatically disabled when rPAM is active. The mod itself is not distributed in this repository.

## Optional fast-download setup listener

Set `COD1_FASTDL_BOOTSTRAP_ENABLED=1`, `COD1_FASTDL_BOOTSTRAP_PORT` to a reserved UDP port distinct from the game port, and `COD1_FASTDL_BOOTSTRAP_TARGET` to the reachable main game hostname/IP and port. Enable downloads and HTTP redirection on the main server. The wrapper starts a second stock CoD listener after the main map loads, using a separate generated game directory and the same client mod folder name. The tiny menu package is generated from the locally installed verified 1.5 menu, and its filename depends on the menu contents. Joining the setup port transfers the package over UDP. Players choose to enable HTTP downloads or join with their current preferences, then the menu connects to the configured main server. The main game continues running. The setup server inherits the selected native guard and shuts down with the main wrapper. Its log messages have a separate prefix so AMP tracks only the main game players. If the optional listener cannot start, the main server remains available and the error is logged. The AMP template reserves a separate setup port; existing instances may require a manually assigned port in Network and Ports. Public hosting requires forwarding that UDP port and using a public main game address.

The initial two-endpoint real-client test verified UDP bootstrap transfer, explicit opt-in, automatic connection to the main server, HTTP artwork transfer, and matching artwork checksum. The automatic wrapper launched a separate guarded listener on port 28962 and released both test ports on shutdown. AMP template v27 started both the primary game and reserved bootstrap port using the command-line parameter `+set amp_fastdl_bootstrap_port <port>` (the wrapper removes it before launching the main game). The environment variable remains supported for standalone use. Existing AMP instances affected by a port-list migration issue may need their stored application port list updated to include the new reservation. The real client then downloaded the generated 1480-byte generic menu over UDP, explicitly opted in and automatically connected to the main server. The HTTP host returned 200 for the fresh 4.37 MB artwork download.