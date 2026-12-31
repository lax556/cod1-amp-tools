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
MANAGED_NATIVE_GUARD_SHA256 = "1ba2cdfbc2395198c74155a1d40d3bbd4afea41e59715f169e816c171ebe84c1"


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


def game_environment():
    """Load an explicitly selected, hash-pinned i386 extension only in CoD."""
    env = os.environ.copy()
    mode = env.pop("COD1_NATIVE_EXTENSION_ENABLED", "0")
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


def run(arguments):
    child = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=game_environment())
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
