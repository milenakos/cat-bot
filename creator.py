# Cat Bot - A Discord bot about catching cats.
# Copyright (C) 2026 Lia Milenakos & Cat Bot Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import os
import random
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass

import requests

import config

CLUSTERS = 16
LAUNCH_STAGGER_SECONDS = 0.3
RESTART_BASE_DELAY_SECONDS = 2.0
RESTART_MAX_DELAY_SECONDS = 60.0
STABLE_RUN_SECONDS = 60.0
STOP_GRACE_SECONDS = 8.0

shutdown_event = threading.Event()


def handle_signal(signum, frame):
    shutdown_event.set()


signal.signal(signal.SIGTERM, handle_signal)
signal.signal(signal.SIGINT, handle_signal)

req = requests.get("https://discord.com/api/v10/gateway/bot", headers={"Authorization": f"Bot {config.TOKEN}"})
total = req.json()["shards"]


@dataclass
class Cluster:
    start: int
    end: int
    proc: subprocess.Popen | None = None
    started_at: float = 0.0
    restart_at: float = 0.0
    failures: int = 0


clusters: list[Cluster] = []


def start_cluster(cluster: Cluster) -> subprocess.Popen:
    args = [sys.executable, os.path.join(os.path.dirname(__file__), "bot.py"), str(cluster.start), str(cluster.end), str(total)]
    # this enherits env
    proc = subprocess.Popen(args)
    cluster.proc = proc
    cluster.started_at = time.monotonic()
    cluster.restart_at = 0.0
    print(f"Started cluster w/shards {cluster.start}-{cluster.end - 1} pid={proc.pid}")
    return proc


def shutdown_all() -> None:
    running: list[subprocess.Popen] = []
    for cluster in clusters:
        if cluster.proc is not None and cluster.proc.poll() is None:
            running.append(cluster.proc)
    if not running:
        return
    print("Shutting down clusters...")
    for proc in running:
        try:
            proc.terminate()
        except Exception:
            pass
    # give them a moment, then kill if needed
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    while time.monotonic() < deadline:
        if all(proc.poll() is not None for proc in running):
            break
        time.sleep(0.1)
    for proc in running:
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except Exception:
                pass


if total < CLUSTERS:
    print("no")
    sys.exit()

base, extra = divmod(total, CLUSTERS)
n = min(CLUSTERS, total)
start = 0
for i in range(n):
    size = base + (1 if i < extra else 0)
    clusters.append(Cluster(start, start + size))
    start += size

for i, cluster in enumerate(clusters):
    if shutdown_event.is_set():
        break
    start_cluster(cluster)
    if i < len(clusters) - 1 and shutdown_event.wait(LAUNCH_STAGGER_SECONDS):
        break

try:
    # monitor loop
    while not shutdown_event.is_set():
        now = time.monotonic()
        for cluster in clusters:
            if cluster.proc is not None:
                ret = cluster.proc.poll()
                if ret is None:
                    continue
                uptime = now - cluster.started_at
                print(f"Cluster shards {cluster.start}-{cluster.end - 1} (pid={cluster.proc.pid}) exited with code {ret} after {uptime:.1f}s")
                if uptime >= STABLE_RUN_SECONDS:
                    cluster.failures = 0
                cluster.failures += 1
                delay = min(RESTART_MAX_DELAY_SECONDS, RESTART_BASE_DELAY_SECONDS * (2 ** (cluster.failures - 1)))
                delay += random.uniform(0, min(5.0, delay * 0.5))
                cluster.restart_at = now + delay
                cluster.proc = None
                print(f"Restarting cluster shards {cluster.start}-{cluster.end - 1} in {delay:.1f}s (attempt {cluster.failures})")
            elif cluster.restart_at and now >= cluster.restart_at and not shutdown_event.is_set():
                start_cluster(cluster)
        shutdown_event.wait(0.5)
except KeyboardInterrupt:
    pass
finally:
    shutdown_all()
