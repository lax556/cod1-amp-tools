"""Run the CoD dedicated server and synchronize name changes from status output.

This wrapper forwards the original game console and polls Quake RCON for
the current slot names. It emits a leave/join pair only when an existing
slot changes name.
"""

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


def run(arguments):
    child = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def relay(signum, _frame):
        if child.poll() is None:
            child.send_signal(signum)

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, relay)

    players = {}
    lock = threading.Lock()
    stopped = threading.Event()

    def poll_names():
        password = cvar(arguments, "rconpassword")
        if not password:
            return
        host = cvar(arguments, "net_ip", "127.0.0.1")
        address = ("127.0.0.1" if host == "0.0.0.0" else host,
                   int(cvar(arguments, "net_port", "28960")))
        while not stopped.wait(10):
            try:
                for line in status_rows(address, password):
                    with lock:
                        for event in name_events(line, players):
                            sys.stdout.buffer.write(event)
                        sys.stdout.buffer.flush()
            except OSError:
                # A stopped or restarting game need not answer every poll.
                continue

    threading.Thread(target=poll_names, daemon=True).start()
    with child.stdout:
        for raw_line in iter(child.stdout.readline, b""):
            with lock:
                sys.stdout.buffer.write(raw_line)
                for event in name_events(raw_line.rstrip(b"\r\n"), players):
                    sys.stdout.buffer.write(event)
                sys.stdout.buffer.flush()

    stopped.set()
    return child.wait()


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
