"""Run the CoD dedicated server and synchronize name changes from status output.

This wrapper forwards the original game console and polls Quake RCON for
the current slot names. It emits a leave/join pair only when an existing
slot changes name.
"""

import hashlib
import os
from pathlib import Path
import re
import signal
import socket
import shutil
import tempfile
import zipfile
import subprocess
import sys
import threading

JOIN = re.compile(rb"Going from CS_FREE to CS_CONNECTED for (.+?) \(num (\d+) guid \d+\)")
LEAVE = re.compile(rb"(\d+):(.+?) EXE_(?:DISCONNECTED|PLAYERKICKED|TIMEDOUT|LOSTRELIABLECOMMANDS)")
STATUS = re.compile(
    rb"\s*(\d+)\s+-?\d+\s+\d+\s+\d+\s+(.+?)\^7\s+"
    rb"\d+\s+(?:\d{1,3}\.){3}\d{1,3}:\d+\s+\d+\s+\d+\s*"
)
READY = re.compile(rb"\d+ teams with \d+ entities")
ERROR_BANNER = re.compile(rb"\*{20,}")
STARTUP_TIMEOUT = 120
POLL_INTERVAL = 10
MANAGED_NATIVE_GUARD_SHA256 = "31e4725ae699f1fa4c42a7ec2015a8a4931a926f18c19fc590fed8e919cdf865"


def name_events(line, players):
    """Return any synthetic console events for a genuine slot-name change."""
    match = JOIN.fullmatch(line)
    if match:
        name, slot = match.groups()
        players[slot] = name
        return ()

    match = LEAVE.fullmatch(line)
    if match:
        players.pop(match.group(1), None)
        return ()

    match = STATUS.fullmatch(line)
    if not match:
        return ()

    slot, name = match.groups()
    previous = players.get(slot)
    if previous is None or previous == name:
        return ()

    players[slot] = name
    return (
        slot + b":" + previous + b" AMP_NAME_CHANGED\n",
        b"AMP player joined with updated name: " + name + b" (num " + slot + b")\n",
    )


def cvar(arguments, name, default=None):
    for index, argument in enumerate(arguments[:-2]):
        if argument == "+set" and arguments[index + 1].lower() == name.lower():
            return arguments[index + 2]
    return default


def status_rows(address, password):
    packet = b"\xff\xff\xff\xffrcon " + password.encode("utf-8") + b" status"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        connection.settimeout(1)
        connection.connect(address)
        connection.send(packet)
        while True:
            try:
                response = connection.recv(65535)
            except socket.timeout:
                return
            if response.startswith(b"\xff\xff\xff\xffprint\n"):
                yield from response[10:].splitlines()


def status_player_count(address):
    """Confirm a status response contains a complete game player list."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as connection:
        connection.settimeout(1)
        connection.connect(address)
        connection.send(b"\xff\xff\xff\xffgetstatus")
        response = connection.recv(65535)
    prefix = b"\xff\xff\xff\xffstatusResponse\n"
    if not response.startswith(prefix):
        return None
    lines = response[len(prefix):].splitlines()
    if not lines or not lines[0].startswith(b"\\") or b"\\mapname\\" not in lines[0]:
        return None
    return len([line for line in lines[1:] if line.strip()])


def game_environment(force_managed=False):
    """Load an explicitly selected, hash-pinned i386 extension only in CoD."""
    env = os.environ.copy()
    mode = env.pop("COD1_NATIVE_EXTENSION_ENABLED", "0")
    env.pop("COD1_HIDE_DISCOVERY", None)
    if force_managed:
        mode = "managed"
    expected = env.pop("COD1_NATIVE_EXTENSION_SHA256", "").lower()
    if mode not in ("1", "managed"):
        return env

    if mode == "managed":
        expected = MANAGED_NATIVE_GUARD_SHA256
        filename = "amp-native-guard.so"
        missing_message = "Run AMP Update to install the selected verified native guard."
        mismatch_message = "The managed native guard checksum does not match. Run AMP Update to repair it."
    else:
        filename = "server-extension.so"
        missing_message = "Upload the verified native extension as tools/server-extension.so."
        mismatch_message = "The uploaded native extension does not match its configured SHA-256 checksum."
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise RuntimeError("Specify the native extension's SHA-256 checksum before enabling it.")
    path = Path(__file__).resolve().parent / filename
    if not path.is_file() or path.is_symlink():
        raise RuntimeError(missing_message)
    if env.get("LD_PRELOAD"):
        raise RuntimeError("An LD_PRELOAD value is already configured; remove the conflicting setting.")
    with path.open("rb") as extension:
        header = extension.read(20)
        if (len(header) != 20 or header[:6] != b"\x7fELF\x01\x01"
                or int.from_bytes(header[16:18], "little") != 3
                or int.from_bytes(header[18:20], "little") != 3):
            raise RuntimeError("The native extension must be a 32-bit little-endian x86 ELF shared library.")
        extension.seek(0)
        actual = hashlib.file_digest(extension, "sha256").hexdigest()
    if actual != expected:
        raise RuntimeError(mismatch_message)
    env["LD_PRELOAD"] = str(path)
    return env


class FastDownloadBootstrap:
    """A separate, small UDP-only CoD listener with an explicit HTTP opt-in."""

    def __init__(self, arguments):
        self.arguments = arguments
        self.workspace = None
        self.process = None

    def start(self):
        if os.environ.get("COD1_FASTDL_BOOTSTRAP_ENABLED") != "1":
            return
        target = os.environ.get("COD1_FASTDL_BOOTSTRAP_TARGET", "")
        if not re.fullmatch(r"[A-Za-z0-9.-]+:[0-9]{1,5}", target) or not 1 <= int(target.rsplit(":", 1)[1]) <= 65535:
            raise ValueError("Set a reachable main game address (hostname:port) for the fast-download bootstrap.")
        port = int(cvar(self.arguments, "amp_fastdl_bootstrap_port", os.environ.get("COD1_FASTDL_BOOTSTRAP_PORT", "0")))
        main_port = int(cvar(self.arguments, "net_port", "28960"))
        if not 1 <= port <= 65535 or port == main_port:
            raise ValueError("Assign a separate UDP port to the fast-download bootstrap.")
        host = cvar(self.arguments, "net_ip", "0.0.0.0")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((host, port))
        source = Path(cvar(self.arguments, "fs_basepath", str(Path(self.arguments[0]).resolve().parent))).resolve()
        mod = cvar(self.arguments, "fs_game", "main") or "main"
        if not re.fullmatch(r"[A-Za-z0-9_-]+", mod):
            raise ValueError("The bootstrap requires a single mod folder name.")
        self.workspace = tempfile.TemporaryDirectory(prefix="cod1-fastdl-", dir=source.parent)
        root = Path(self.workspace.name)
        stock = root / "main"
        stock.mkdir()
        for pak in (source / "main").glob("*.pk3"):
            if re.fullmatch(r"(?:localized_[A-Za-z_]+_)?pak[0-9a-f]\.pk3", pak.name, re.IGNORECASE):
                (stock / pak.name).symlink_to(pak.resolve())
        game_dir = root / mod
        game_dir.mkdir(exist_ok=True)
        (game_dir / "game.mp.i386.so").symlink_to((source / "main/game.mp.i386.so").resolve())
        binary = root / "cod1-bootstrap"
        shutil.copy2(self.arguments[0], binary)
        localization = source / "localization.txt"
        if localization.is_file():
            (root / localization.name).symlink_to(localization.resolve())
        self.build_menu(source / "main/pak8.pk3", game_dir, target)
        child_env = game_environment(force_managed=True)
        child_env["COD1_HIDE_DISCOVERY"] = "1"
        child_env["HOME"] = str(root)
        command = [str(binary), "+set", "fs_basepath", str(root), "+set", "fs_homepath", str(root),
                   "+set", "fs_game", mod, "+set", "dedicated", "1", "+set", "net_ip", host,
                   "+set", "net_port", str(port), "+set", "sv_pure", "1", "+set", "sv_allowDownload", "1",
                   "+set", "sv_wwwDownload", "0", "+set", "sv_hostname", "Fast Download Setup",
                   "+set", "sv_maxclients", "8", "+set", "g_gametype", "sd", "+map", "mp_harbor"]
        self.process = subprocess.Popen(command, cwd=root, env=child_env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        threading.Thread(target=self.forward_log, args=(port,), daemon=True).start()

    @staticmethod
    def build_menu(stock_pak, directory, target):
        name = "ui_mp/scriptmenus/serverinfo_sd.menu"
        with zipfile.ZipFile(stock_pak) as stock:
            menu = stock.read(name).decode("latin-1")
        pattern = r"// CLICK TO CONTINUE.*?(?=\r?\n\s*\}\s*\}\s*$)"
        if len(re.findall(pattern, menu, re.DOTALL)) != 1:
            raise ValueError("Unexpected stock 1.5 server information menu.")
        buttons = []
        for name_id, label, x, width, color, command in (
            ("fastdl_enable", "Enable fast downloads and join", 8, 254, ".10 .32 .12 .95", f"seta cl_wwwDownload 1; connect {target}"),
            ("fastdl_skip", "Join without changing", 270, 170, ".20 .20 .20 .95", f"connect {target}"),
        ):
            buttons.append(f'''itemDef
        {{
            name "{name_id}"
            visible 1
            rect {x} 289 {width} 16
            origin ORIGIN_MENUWINDOW
            type ITEM_TYPE_BUTTON
            style WINDOW_STYLE_FILLED
            backcolor {color}
            forecolor 1 1 1 1
            text "{label}"
            textfont UI_FONT_NORMAL
            textscale .21
            textalign ITEM_ALIGN_CENTER
            textalignx {width // 2}
            textaligny 12
            action
            {{
                exec "{command}\\n";
                scriptMenuResponse "close";
                close serverinfo_sd;
            }}
        }}''')
        data = re.sub(pattern, lambda _: "\n".join(buttons), menu, flags=re.DOTALL).encode("latin-1")
        digest = hashlib.sha256(data).hexdigest()[:16]
        path = directory / f"zz_amp_fastdl_{digest}.pk3"
        entry = zipfile.ZipInfo(name)
        entry.compress_type = zipfile.ZIP_DEFLATED
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr(entry, data)
        return path

    def forward_log(self, port):
        with self.process.stdout:
            for line in self.process.stdout:
                line = line.rstrip(b"\r\n")
                if READY.fullmatch(line):
                    print(f"AMP fast-download bootstrap ready on UDP port {port}.", flush=True)
                elif b"clientDownload:" in line or b"ERROR:" in line or b"Sys_Error:" in line or b"server-browser discovery disabled" in line:
                    print("AMP fast-download bootstrap: " + line.decode("latin-1"), flush=True)
        result = self.process.wait()
        if result:
            print(f"AMP fast-download bootstrap exited ({result}).", flush=True)

    def close(self):
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        if self.workspace is not None:
            self.workspace.cleanup()


def run(arguments):
    env = game_environment()
    bootstrap = FastDownloadBootstrap(arguments)
    try:
        game_arguments = arguments.copy()
        for index in range(len(game_arguments) - 2):
            if game_arguments[index:index + 2] == ["+set", "amp_fastdl_bootstrap_port"]:
                del game_arguments[index:index + 3]
                break
        return run_game(game_arguments, env, bootstrap)
    finally:
        bootstrap.close()


def run_game(arguments, env, bootstrap):
    child = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
    players = {}
    missing = set()
    lock = threading.Lock()
    stopped = threading.Event()
    failed = threading.Event()

    def terminate_failed_game():
        # Let the game's own error handler finish printing its diagnostics.
        try:
            child.wait(timeout=2)
        except subprocess.TimeoutExpired:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()

    def abort(reason):
        with lock:
            if stopped.is_set() or failed.is_set():
                return
            failed.set()
            stopped.set()
            sys.stdout.buffer.write(b"AMP startup/game failure: " + reason + b"\n")
            sys.stdout.buffer.flush()
        threading.Thread(target=terminate_failed_game, daemon=True).start()

    startup_timer = threading.Timer(
        STARTUP_TIMEOUT, abort, args=(b"No map readiness message within 120 seconds.",)
    )
    startup_timer.daemon = True

    def relay(signum, _frame):
        startup_timer.cancel()
        stopped.set()
        if child.poll() is None:
            child.send_signal(signum)

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, relay)

    def poll_names():
        password = cvar(arguments, "rconpassword")
        if not password:
            return
        host = cvar(arguments, "net_ip", "127.0.0.1")
        address = ("127.0.0.1" if host == "0.0.0.0" else host,
                   int(cvar(arguments, "net_port", "28960")))
        while not stopped.wait(POLL_INTERVAL):
            try:
                with lock:
                    known = players.copy()
                if not known:
                    continue
                rows = list(status_rows(address, password))
                slots = {match.group(1) for line in rows if (match := STATUS.fullmatch(line))}
                complete = any(line.strip().startswith(b"num score ping guid") for line in rows)
                # A lost or truncated RCON reply must never remove a player.
                if complete and set(known) - slots:
                    complete = status_player_count(address) == len(slots)
                with lock:
                    for line in rows:
                        match = STATUS.fullmatch(line)
                        if not match or known.get(match.group(1)) != players.get(match.group(1)):
                            continue
                        for event in name_events(line, players):
                            sys.stdout.buffer.write(event)
                    absent = set()
                    if complete:
                        absent = {slot for slot, name in known.items()
                                  if slot not in slots and players.get(slot) == name}
                    for slot in missing & absent:
                        name = players.pop(slot)
                        sys.stdout.buffer.write(slot + b":" + name + b" AMP_PLAYER_MISSING\n")
                    missing.clear()
                    missing.update(absent & players.keys())
                    sys.stdout.buffer.flush()
            except OSError:
                # A stopped or restarting game need not answer every poll.
                with lock:
                    missing.clear()
                continue

    threading.Thread(target=poll_names, daemon=True).start()
    startup_timer.start()
    previous_banner = False
    bootstrap_started = False
    with child.stdout:
        for raw_line in iter(child.stdout.readline, b""):
            line = raw_line.rstrip(b"\r\n")
            with lock:
                sys.stdout.buffer.write(raw_line)
                join = JOIN.fullmatch(line)
                leave = LEAVE.fullmatch(line)
                if join:
                    missing.discard(join.group(2))
                elif leave:
                    missing.discard(leave.group(1))
                for event in name_events(line, players):
                    sys.stdout.buffer.write(event)
                sys.stdout.buffer.flush()
            if READY.fullmatch(line):
                startup_timer.cancel()
                if not bootstrap_started:
                    bootstrap_started = True
                    try:
                        bootstrap.start()
                    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, KeyError) as exc:
                        print(f"AMP fast-download bootstrap could not start: {exc}", flush=True)
                        bootstrap.close()
            if previous_banner and line.startswith(b"ERROR:"):
                startup_timer.cancel()
                abort(line)
            previous_banner = ERROR_BANNER.fullmatch(line) is not None

    return_code = child.wait()
    stopped.set()
    startup_timer.cancel()
    return 1 if failed.is_set() else return_code


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
