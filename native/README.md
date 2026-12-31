# Optional native guard for CoD 1.5b

This 32-bit Linux extension provides two narrowly scoped protections for the original 1.5b dedicated server.

- Connectionless IPv4 requests are limited to 10 per second per source-address bucket, with a burst of 20, and 80 per second globally, with a burst of 160. Sources that collide in the fixed-size table share a bucket. Sequenced gameplay packets pass through normally.
- Client download requests must match a PK3 advertised by the original engine, use a valid relative game-folder path, and exclude server-only `_svr_` packages. Accepted requests use the original engine's transfer implementation, including HTTP redirection and its stock-package restrictions.

The extension supports the original 32-bit Linux 1.5b executable with SHA-256 `3263112b262fa63066f03fc3a864a3c20fcf83ef0c88874496cbe7c6ef57497a`. It verifies the executable size and compatibility fingerprint and the original writable download-command table entry before replacing that entry. An incompatible executable fails startup. Keep voting disabled on the original binary, and restrict HTTP fast-download hosting to the custom files intended for clients. The guard does not repair the known map-vote vulnerability or provide comprehensive Internet-facing protection.

## Installation in AMP

1. In Call of Duty → Advanced, select **Verified native guard (automatic install)** under **Native Server Protection**.
2. Stop the game and run **Update**. AMP downloads the pinned release asset, verifies its SHA-256, and installs it as `call-of-duty1/tools/amp-native-guard.so`. Both Python companion tools are also downloaded and verified during Update.
3. Start the server. The console should report `AMP download guard: verified 1.5b handler installed.` The normal server status and RCON connection should follow. The managed guard checksum is checked again at startup.

To supply your own extension, select **Uploaded custom extension**, place the library in `call-of-duty1/tools/server-extension.so`, and enter its verified SHA-256 under **Native Extension SHA-256**. The custom library is stored separately from the managed guard. Earlier AMP templates expose this workflow as **Enable Uploaded Native Extension**.

The optional `server-extension.so` is also available for manual installation from the [v1.1.9 release](https://github.com/lax556/cod1-amp-tools/releases/tag/v1.1.9). Verify the asset with `sha256sum -c NATIVE-SHA256SUMS`. Its SHA-256 is `1ba2cdfbc2395198c74155a1d40d3bbd4afea41e59715f169e816c171ebe84c1`.

For standalone wrapper use, set `COD1_NATIVE_EXTENSION_ENABLED=managed` with a verified `amp-native-guard.so` beside the wrapper, or set `COD1_NATIVE_EXTENSION_ENABLED=1` and `COD1_NATIVE_EXTENSION_SHA256` to the actual digest of `server-extension.so`. Select Disabled and restart to return to the original native server without the extension.

## Build and regression tests

Build on Debian 12 x86-64 with `gcc-multilib` and `libc6-dev-i386` installed. The build script creates the extension and runs the bounded download allow-list tests and the incompatible-executable rejection test.

```sh
sh native/build.sh
```

The result is `native/build/server-extension.so`. An optional argument specifies another output directory. A different compiler or toolchain may produce a different SHA-256, so use the actual digest printed by the build.

The integration test requires a legitimate installed Linux 1.5b game, its 32-bit runtime libraries and Python 3.11. Run the test in an isolated container with the installed game directory mounted read-only. It opens an ephemeral loopback UDP port, uses fresh temporary game home directories, launches the baseline and guarded server, compares a small 30-query batch, checks RCON and normal browser responses, and shuts down its own subprocesses. It saves logs under `native/build/` for inspection.

```sh
python3 native/test-query-guard.py /path/to/game native/build/server-extension.so
```

Add `--with-rpam` to also test a locally installed, corrected rPAM 1.11 mod. Game files and mod packages are supplied by the administrator. They are not included in this repository or its release assets.

Run the native-extension selection regression tests independently of the game using `python3 native/test_extension_selection.py`.

## Verified results

- A stock baseline answered 30 of 30 loopback queries; the guarded stock and rPAM servers answered 20 of 30. Normal queries and RCON worked after each batch.
- A real client joined and played on the guarded rPAM server.
- A real client downloaded the same custom test PK3 over native UDP and HTTP fast download. Both client copies matched the original file's SHA-256.
- An existing harmless, unadvertised text file was requested by a connected test player. The request was rejected, no client file was created, and the player remained connected.

The native source is original to this project. The underlying engine addresses and download command layout were checked against the locally installed 1.5b executable, informed by the community [VCODLIB 1.5](https://github.com/strfejump/vcodlib-1.5) and [BMX Server](https://github.com/bo7med-x/BMX-Server) projects.

## Bootstrap discovery suppression (v1.1.12)

The wrapper sets `COD1_HIDE_DISCOVERY=1` exclusively for the bootstrap process. This makes it ignore complete connectionless `getinfo` and `getstatus` commands. `getchallenge`, direct connection, RCON, sequenced gameplay and download handling remain available. The ordinary game process continues answering browser queries. The updated guard has SHA-256 `31e4725ae699f1fa4c42a7ec2015a8a4931a926f18c19fc590fed8e919cdf865`. Its unit and loopback integration tests passed, including the hidden listener's direct challenge and RCON. The AMP wrapper supplies the managed guard for the bootstrap independently of the main-game extension selection.