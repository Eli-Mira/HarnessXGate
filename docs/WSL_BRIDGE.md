# WSL <-> Windows bridge (`hxg bridge`)

HarnessXGate runs on both sides of the WSL boundary. `harnessxgate/wsl_bridge.py`
centralises path translation, environment diagnosis, and single-command
execution so the router and the CLI never hand-roll string munging.

## Commands

```text
hxg bridge doctor [--json] [--distro NAME] [--binary NAME]...
                   [--port [LABEL=]HOST:PORT]... [--cmd "command line"]...
hxg bridge path <path> [--to windows|linux] [--distro NAME]
hxg bridge exec --side windows|linux [--cwd DIR] [--distro NAME] [--timeout SEC] -- <cmd...>
```

### `bridge path`

Converts between the two path worlds. The direction is auto-detected from the
path shape unless `--to` is given.

| Input | Output |
|---|---|
| `C:\Users\Eli\my project` | `/mnt/c/Users/Eli/my project` |
| `\\wsl.localhost\Debian\home\eli` | `/home/eli` |
| `/mnt/d/Work` | `D:\Work` |
| `/home/eli` | `\\wsl.localhost\Debian\home\eli` (needs `--distro`) |

Rules:

- Drive paths map to `/mnt/<drive>` (lowercase drive on Linux, uppercase on Windows).
- `\\wsl.localhost\<distro>\...` and the legacy `\\wsl$\<distro>\...` map to that
  distro's root. A UNC path for a different distro is rejected when `--distro` is
  given instead of silently dropping the distro.
- Other UNC shares (`\\server\share`) cannot be mapped to Linux and raise an error.
- Spaces, surrounding quotes, mixed separators, `\\?\` prefixes, and trailing
  separators are normalised; drive-relative paths like `C:foo` are rejected as
  ambiguous; relative paths resolve against the current directory first.
- Translation is textual: it does not check that the mount or share actually
  exists. `bridge doctor` performs that check.

### `bridge doctor`

Prints a `PASS` / `WARN` / `FAIL` / `SKIP` table (or JSON with `--json`) covering:

- platform: WSL guest, Windows host, or plain Linux;
- WSL distro name and version;
- interop: can WSL invoke `cmd.exe` / `powershell.exe`, can Windows invoke `wsl.exe`;
- path translation in both directions plus a round-trip;
- `/mnt/<drive>` mounts;
- Linux home and Windows home mapping (probed through interop when possible);
- configured binaries (`opencode`, `python`, `node`, `adb` by default) on each
  side, plus what the router would pick;
- reachability of the configured service ports, with the WSL2 NAT caveat;
- quoting / line-ending hazards for `--cmd` samples.

The exit code is `1` only when a row is `FAIL`; `WARN` rows are informational.

### `bridge exec`

Runs one command on the chosen side.

Trust boundary:

- argv lists only: never `shell=True`, never a concatenated command string.
- No allowlist: the bridge runs exactly what you pass, with the same authority as
  running that command directly. Treat untrusted input accordingly.
- Arguments are passed verbatim; only the working directory is translated.
  Convert path arguments explicitly with `hxg bridge path`.
- Crossing Windows -> Linux wraps the argv in
  `wsl -d <distro> --cd <linux cwd> -e ...`. Crossing WSL -> Windows relies on WSL
  interop and passes the argv unchanged.
- Exit codes propagate; POSIX signals become `128 + signal`.
- Quoting hazards are printed to stderr before running, but never block.
- For the Windows side, prefer a `--cwd` under `/mnt/<drive>`: `cmd.exe` cannot
  use a UNC working directory.

Examples:

```bash
hxg bridge exec --side linux -- python3 -V
hxg bridge exec --side windows -- cmd.exe /d /c echo hello
hxg bridge exec --side linux --cwd "C:\Users\Eli\proj" -- git status --short
```

## Networking caveat (WSL2)

With WSL2 NAT networking, Windows reaches WSL services on `localhost` only while
`localhostForwarding` is enabled, and WSL should reach Windows services through
the host IP rather than `127.0.0.1` (or enable mirrored networking). `bridge
doctor` reports unreachable ports as `WARN` and prints this caveat.

## Testing and what needs a real machine

Unit tests inject every probe, so `pytest` needs no Windows or WSL. The following
still need a real Windows + WSL host to verify:

- interop enabled and disabled states;
- `wsl.exe --status` output parsing;
- real Windows binary resolution through `where`;
- localhost forwarding under NAT versus mirrored networking;
- `cmd.exe` working-directory behaviour for UNC paths;
- running `hxg` itself on the Windows side.
