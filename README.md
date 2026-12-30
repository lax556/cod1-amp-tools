# Call of Duty 1 AMP Tools

Optional tools for managing the original Call of Duty (2003) Linux 1.5b dedicated server with CubeCoders AMP. Requires Python 3.11 or later and the legitimate game files installed locally.

## Features

- `nameprompt-builder.py` builds or removes a server-only PK3 from the installed stock 1.5 callback. When enabled, it prompts players using a stock default name to choose a custom name. A configurable grace period precedes control restriction. It rejects conflicting player callback modifications and never edits the stock archives.
- `name-sync-wrapper.py` launches the native server, passes through its console, and polls the server's Quake RCON status for client slot names. It emits an AMP leave/join pair when a name changes, allowing AMP to update the player list without a client reconnect. It relays shutdown signals to the child server.

These tools require the original game and dedicated server installation. The repository contains only helper source code. The server-only archive is generated on the server from the existing local installation.

## AMP integration

Download both scripts from a versioned release and verify them against the SHA-256 checksums published with that release. Install Python 3 inside the instance container. The original CoD 1.5b binary and its required i386 libraries must also be installed.

Run the builder before starting the game. Set the final argument to `1` to enable the name prompt or `0` to disable it:

```sh
python3 nameprompt-builder.py /path/to/cod1 1
```

The base directory passed to the builder must contain the game's `main` directory. The server configuration supplies `scr_amp_requireName` (0 or 1) and `scr_amp_nameGrace` (seconds).

To use name synchronization, invoke the native game through the wrapper, passing its usual startup arguments:

```sh
python3 -u name-sync-wrapper.py /path/to/cod1/cod_lnxded [server arguments]
```

The wrapper reads `+set net_port`, `+set net_ip` and `+set rconpassword` from the server arguments and polls via the configured local game address. It does not store the RCON password. Configure AMP to use Quake RCON and to parse the native and synthetic join/leave lines by client slot. The wrapper forwards the standard game console and the synthetic events only when the current name actually changes.

## Compatibility and validation

Tested on the original 1.5b Linux dedicated server in an AMP-managed Debian 12 x86-64 container. Verified native game startup, RCON, player connection, display of the name prompt, in-game name selection, and synchronization of a renamed player to AMP without reconnecting. The control-restriction grace-period behavior and all combinations of third-party mods require further testing.

The builder intentionally accepts the verified stock 1.5 callback and fails if a different callback overrides it. The server-only PK3 convention is documented in the [Call of Duty 1.5 patch notes](https://www.gamefront.com/games/call-of-duty/file/call-of-duty-v1-5-patch).

This is an independent community project for the original Call of Duty. It is not affiliated with Activision or CubeCoders.
