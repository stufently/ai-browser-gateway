"""Compose healthcheck of the api container, with Docker socket self-heal.

Exit 0 when GET /health answers {"ok": true}, otherwise exit 1 (unhealthy).

The container bind-mounts the host Docker socket file. When dockerd restarts
under live-restore, the host socket is recreated with a new inode while this
container keeps the old, dead one: every Docker call fails and /health stays
503 provider_images_unknown until the container is started again. A restart
policy does not act on "unhealthy", so this check acts itself: after STRIKES
consecutive probes where /health fails AND `docker version` from inside the
container fails, it sends SIGTERM to PID 1. The service drains and exits,
`restart: unless-stopped` starts the container again, and the fresh start
binds the current socket. Missing provider images or a slow page keep Docker
reachable and never trigger a restart. The strike counter lives in the
container's /tmp tmpfs, so a restart resets it.
"""
import json
import os
import signal
import subprocess
import sys
import urllib.request

HEALTH_URL = 'http://127.0.0.1:8765/health'
STATE_FILE = '/tmp/abg-docker-strikes'
STRIKES = 3


def health_ok(url=HEALTH_URL, timeout=4.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read())
    except Exception:  # 503, refused, timeout, bad JSON: all mean unhealthy
        return False
    return isinstance(data, dict) and data.get('ok') is True


def docker_ok(run=subprocess.run, timeout=3.0):
    try:
        result = run(['docker', 'version', '--format', '{{.Server.Version}}'],
                     capture_output=True, text=True, timeout=timeout,
                     stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _read(path):
    try:
        with open(path, encoding='ascii') as handle:
            return max(int(handle.read().strip() or 0), 0)
    except (OSError, ValueError):
        return 0


def _write(path, value):
    try:
        with open(path, 'w', encoding='ascii') as handle:
            handle.write(str(value))
    except OSError:
        pass


def check(*, health=health_ok, docker=docker_ok, kill=os.kill,
          state=STATE_FILE, strikes=STRIKES):
    if health():
        _write(state, 0)
        return 0
    if docker():
        _write(state, 0)
        return 1
    count = _read(state) + 1
    _write(state, count)
    if count >= strikes:
        print(f'docker API unreachable {count} probes in a row; SIGTERM to PID 1',
              file=sys.stderr)
        kill(1, signal.SIGTERM)
    return 1


if __name__ == '__main__':
    sys.exit(check())
