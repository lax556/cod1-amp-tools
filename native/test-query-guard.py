"""Bounded loopback regression probe for the stock native server and query guard."""
import argparse
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time


QUERY = b'\xff\xff\xff\xffgetstatus guard-test\n'


def query(sock, target, packet=QUERY):
    sock.sendto(packet, target)
    return sock.recvfrom(65535)[0]


def run_server(game_dir, work, target, label, library=None, mod='main', hidden=False):
    home = work / f'home-{label}'
    home.mkdir()
    env = os.environ.copy()
    if library:
        env['LD_PRELOAD'] = str(library)
    if hidden:
        env['COD1_HIDE_DISCOVERY'] = '1'
    command = [str(game_dir / 'cod_lnxded'), '+set', 'fs_basepath', str(game_dir),
               '+set', 'fs_homepath', str(home), '+set', 'fs_game', mod,
               '+set', 'dedicated', '1', '+set', 'net_ip', target[0],
               '+set', 'net_port', str(target[1]), '+set', 'sv_pure', '1',
               '+set', 'sv_allowDownload', '0', '+set', 'g_allowVote', '0',
               '+set', 'rconpassword', 'guard-test', '+set', 'g_gametype', 'sd',
               '+map', 'mp_harbor']
    log = work / f'{label}.log'
    with log.open('wb') as output, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        server = subprocess.Popen(command, cwd=home, env=env, stdin=subprocess.PIPE,
                                  stdout=output, stderr=subprocess.STDOUT)
        try:
            sock.settimeout(0.5)
            for attempt in range(40):
                if server.poll() is not None:
                    raise RuntimeError(f'{label} exited before readiness: {server.returncode}')
                try:
                    reply = query(sock, target, b'\xff\xff\xff\xffgetchallenge' if hidden else QUERY)
                    if hidden and reply.startswith(b'\xff\xff\xff\xffchallengeResponse'):
                        break
                    if reply.startswith(b'\xff\xff\xff\xffstatusResponse\n') and b'\\mapname\\mp_harbor' in reply:
                        break
                except socket.timeout:
                    pass
                time.sleep(0.25)
            else:
                raise RuntimeError(f'{label} failed to respond on loopback')
            if hidden:
                for packet in (QUERY, b'\xff\xff\xff\xffgetinfo test\n'):
                    try:
                        query(sock, target, packet)
                    except socket.timeout:
                        pass
                    else:
                        raise AssertionError('Hidden server answered discovery query')
                assert query(sock, target, b'\xff\xff\xff\xffgetchallenge').startswith(b'\xff\xff\xff\xffchallengeResponse')
                assert query(sock, target, b'\xff\xff\xff\xffrcon guard-test status\n').startswith(b'\xff\xff\xff\xffprint\n')
                assert b'AMP query guard: server-browser discovery disabled.' in log.read_bytes()
                print(f'{label}: hidden from discovery; challenge and RCON passed', flush=True)
                return
            time.sleep(2)
            # A small finite batch, only against this throwaway loopback server.
            for _ in range(30):
                sock.sendto(QUERY, target)
            count = 0
            deadline = time.monotonic() + 0.8
            while time.monotonic() < deadline:
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                try:
                    response, _ = sock.recvfrom(65535)
                    if response.startswith(b'\xff\xff\xff\xffstatusResponse\n'):
                        count += 1
                except socket.timeout:
                    break
            time.sleep(2)
            sock.settimeout(1)
            assert query(sock, target).startswith(b'\xff\xff\xff\xffstatusResponse\n')
            assert query(sock, target, b'\xff\xff\xff\xffrcon guard-test status\n').startswith(b'\xff\xff\xff\xffprint\n')
            assert server.poll() is None
            if library:
                assert b'AMP download guard: verified 1.5b handler installed.' in log.read_bytes()
            print(f'{label}: Ready, browser query and RCON passed; batch responses {count}/30', flush=True)
            return count
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('game_directory', type=Path, help='Owned Linux 1.5b installation')
    parser.add_argument('library', type=Path, help='Built server-extension.so')
    parser.add_argument('--work-dir', type=Path, default=Path('native/build'), help='Directory for test logs and homes')
    parser.add_argument('--with-rpam', action='store_true', help='Also test an installed, corrected rPAM 1.11 mod')
    args = parser.parse_args()
    game_dir = args.game_directory.resolve()
    library = args.library.resolve()
    if not (game_dir / 'cod_lnxded').is_file() or not library.is_file():
        parser.error('The game executable and built extension must exist.')
    if args.with_rpam and not (game_dir / 'rpam111').is_dir():
        parser.error('--with-rpam requires the installed rPAM 1.11 mod.')
    args.work_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='guard-test-', dir=args.work_dir.resolve()))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as reserve:
        reserve.bind(('127.0.0.1', 0))
        target = reserve.getsockname()
    print(f'Test logs: {work}', flush=True)
    baseline = run_server(game_dir, work, target, 'stock-baseline')
    guarded = run_server(game_dir, work, target, 'stock-guarded', library)
    assert 0 < guarded < baseline, 'Guard did not reduce the small query burst'
    run_server(game_dir, work, target, 'stock-hidden', library, hidden=True)
    if args.with_rpam:
        run_server(game_dir, work, target, 'rpam-guarded', library, mod='rpam111')


if __name__ == '__main__':
    main()
