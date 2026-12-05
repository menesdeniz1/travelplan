"""Set up a local MOTIS server for a region and measure what the import costs.

MOTIS (https://github.com/motis-project/motis, MIT) is the router behind Transitous. TravelPlan's
``TransitousProvider`` talks to any MOTIS server: point ``TRAVELPLAN_TRANSITOUS_URL`` at it. The provider
sends coordinates and uses ``/api/v1/geocode``, so the server needs street routing and geocoding, which
need an OpenStreetMap extract; a timetable-only server answers stop-id requests but returns no journey
for coordinates (measured, see docs/MOTIS_KURULUM.md).

Steps (each can be run alone, ``all`` runs the first three):

    python scripts/motis/motis_setup.py fetch   --region tr   # MOTIS binary, OSM extract, GTFS feeds
    python scripts/motis/motis_setup.py config  --region tr   # writes <workdir>/<region>/config.yml
    python scripts/motis/motis_setup.py import  --region tr   # runs "motis import", prints time/RAM/disk
    python scripts/motis/motis_setup.py serve   --region tr   # runs "motis server" on 127.0.0.1:8080

Everything is kept under ``--workdir`` (default ``.motis`` in the repository root, git-ignored). Nothing
is downloaded twice: an existing file is kept unless ``--refresh`` is given. Regions and their feeds are
listed in ``regions.json`` next to this script; each feed has its own licence, read it before any use
beyond a private trial.

Only the standard library is used. This script is never run by the tests or by CI.
"""

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from typing import Dict, List, Optional

MOTIS_VERSION = "v2.11.4"
RELEASE_API = "https://api.github.com/repos/motis-project/motis/releases/tags/" + MOTIS_VERSION
USER_AGENT = "TravelPlan-motis-setup/1.0 (+https://github.com/menesdeniz1/travelplan)"
HOST = "127.0.0.1"  # MOTIS listens on 0.0.0.0 by default; a trial server must not be reachable from the network
DEFAULT_PORT = 8080
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REGIONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "regions.json")
CHUNK = 1 << 20


def release_asset_name() -> str:
    """The release archive for this machine."""
    system, machine = platform.system(), platform.machine().lower()
    if system == "Windows":
        return "motis-windows.zip"
    if system == "Darwin":
        return "motis-macos-arm64.tar.bz2"
    if system == "Linux":
        return "motis-linux-arm64.tar.bz2" if machine in ("aarch64", "arm64") else "motis-linux-amd64.tar.bz2"
    raise SystemExit(f"no MOTIS release for {system} {machine}")


def load_regions(path: str = REGIONS_FILE) -> Dict[str, dict]:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)["regions"]


def _open(url: str):
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=60)


def download(url: str, target: str, refresh: bool = False) -> bool:
    """Download ``url`` to ``target`` (through a ``.part`` file). Returns False when the file was kept."""
    if os.path.exists(target) and not refresh:
        print(f"  kept     {os.path.basename(target)} ({os.path.getsize(target) / 1e6:.1f} MB)")
        return False
    os.makedirs(os.path.dirname(target), exist_ok=True)
    part = target + ".part"
    started = time.monotonic()
    with _open(url) as response, open(part, "wb") as out:
        shutil.copyfileobj(response, out, CHUNK)
    os.replace(part, target)
    print(f"  fetched  {os.path.basename(target)} ({os.path.getsize(target) / 1e6:.1f} MB, "
          f"{time.monotonic() - started:.0f} s)")
    return True


def sha256_of(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def motis_binary(workdir: str) -> str:
    return os.path.join(workdir, "bin", "motis.exe" if platform.system() == "Windows" else "motis")


def fetch_motis(workdir: str, refresh: bool = False) -> str:
    """Download the pinned MOTIS release, check its SHA-256 against the GitHub release, unpack it."""
    binary = motis_binary(workdir)
    if os.path.exists(binary) and not refresh:
        print(f"  kept     {os.path.relpath(binary, workdir)}")
        return binary
    name = release_asset_name()
    with _open(RELEASE_API) as response:
        assets = {asset["name"]: asset for asset in json.load(response)["assets"]}
    if name not in assets:
        raise SystemExit(f"{name} is not in MOTIS release {MOTIS_VERSION}")
    archive = os.path.join(workdir, name)
    download(assets[name]["browser_download_url"], archive, refresh=True)
    expected = str(assets[name].get("digest") or "")
    if not expected.startswith("sha256:"):
        raise SystemExit(f"GitHub gives no SHA-256 for {name}; not unpacking an unchecked binary")
    actual = sha256_of(archive)
    if actual != expected.split(":", 1)[1]:
        os.remove(archive)
        raise SystemExit(f"SHA-256 mismatch for {name}: {actual}")
    bin_dir = os.path.join(workdir, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(bin_dir)
    else:
        with tarfile.open(archive) as bundle:
            bundle.extractall(bin_dir, filter="data")
    if not os.path.exists(binary):
        raise SystemExit(f"{name} did not contain {os.path.basename(binary)}")
    print(f"  MOTIS {MOTIS_VERSION} ready, sha256 checked")
    return binary


def region_paths(workdir: str, region: str) -> Dict[str, str]:
    base = os.path.join(workdir, region)
    return {"base": base, "input": os.path.join(base, "input"), "data": os.path.join(base, "data"),
            "config": os.path.join(base, "config.yml"), "osm": os.path.join(base, "input", region + ".osm.pbf")}


def feed_path(paths: Dict[str, str], tag: str) -> str:
    return os.path.join(paths["input"], tag + ".gtfs.zip")


def fetch_region(workdir: str, region: str, spec: dict, refresh: bool = False) -> None:
    paths = region_paths(workdir, region)
    download(spec["osm"], paths["osm"], refresh)
    for tag, feed in spec["feeds"].items():
        download(feed["url"], feed_path(paths, tag), refresh)


def _yaml_path(path: str) -> str:
    return '"' + path.replace("\\", "/") + '"'


def build_config(workdir: str, region: str, spec: dict, port: int = DEFAULT_PORT) -> str:
    """The config.yml text: timetable + street routing + geocoding, no map tiles, localhost only."""
    paths = region_paths(workdir, region)
    lines: List[str] = [
        "server:",
        f"  host: {HOST}",
        f"  port: {int(port)}",
        f"osm: {_yaml_path(paths['osm'])}",
        "timetable:",
        "  first_day: TODAY",
        f"  num_days: {int(spec.get('num_days', 180))}",
        "  railviz: false",
        "  with_shapes: false",
        "  datasets:",
    ]
    for tag in spec["feeds"]:
        if "_" in tag:
            raise SystemExit(f"feed tag {tag!r}: MOTIS does not allow '_' in a dataset tag")
        lines += [f"    {tag}:", f"      path: {_yaml_path(feed_path(paths, tag))}"]
    lines += ["street_routing: true", "geocoding: true", "reverse_geocoding: false", "osr_footpath: false", ""]
    return "\n".join(lines)


def write_config(workdir: str, region: str, spec: dict, port: int = DEFAULT_PORT) -> str:
    paths = region_paths(workdir, region)
    os.makedirs(paths["base"], exist_ok=True)
    with open(paths["config"], "w", encoding="utf-8", newline="\n") as handle:
        handle.write(build_config(workdir, region, spec, port))
    print(f"  wrote    {paths['config']}")
    return paths["config"]


def _peak_rss_bytes(process: subprocess.Popen) -> Optional[int]:
    """Peak resident memory of a finished child process, or None when the platform does not tell."""
    if platform.system() == "Windows":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        get_info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        if get_info(int(process._handle), ctypes.byref(counters), counters.cb):
            return int(counters.PeakWorkingSetSize)
        return None
    try:
        import resource
    except ImportError:
        return None
    peak = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return int(peak) if platform.system() == "Darwin" else int(peak) * 1024


def dir_size_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def run_import(workdir: str, region: str, spec: dict) -> dict:
    """Run ``motis import`` for the region and return the measurements (also written to measure.json)."""
    paths = region_paths(workdir, region)
    binary = motis_binary(workdir)
    for needed in (binary, paths["config"], paths["osm"]):
        if not os.path.exists(needed):
            raise SystemExit(f"missing {needed}; run the fetch and config steps first")
    log_path = os.path.join(paths["base"], "import.log")
    started = time.monotonic()
    with open(log_path, "wb") as log:
        process = subprocess.Popen([binary, "import", "-c", paths["config"], "-d", paths["data"]],
                                   cwd=paths["base"], stdout=log, stderr=subprocess.STDOUT)
        code = process.wait()
        peak = _peak_rss_bytes(process)
    result = {
        "region": region,
        "motis": MOTIS_VERSION,
        "exit_code": code,
        "import_seconds": round(time.monotonic() - started, 1),
        "peak_rss_mb": round(peak / 1e6) if peak else None,
        "data_dir_mb": round(dir_size_bytes(paths["data"]) / 1e6),
        "osm_mb": round(os.path.getsize(paths["osm"]) / 1e6),
        "feeds_mb": {tag: round(os.path.getsize(feed_path(paths, tag)) / 1e6, 1) for tag in spec["feeds"]},
        "cpu_count": os.cpu_count(),
        "platform": platform.platform(),
    }
    with open(os.path.join(paths["base"], "measure.json"), "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=1)
    print(json.dumps(result, indent=1))
    if code != 0:
        raise SystemExit(f"motis import failed (exit {code}); see {log_path}")
    return result


def serve(workdir: str, region: str) -> int:
    paths = region_paths(workdir, region)
    if not os.path.isdir(paths["data"]):
        raise SystemExit("no imported data; run the import step first")
    print(f"MOTIS on http://{HOST}:… (see config.yml); set TRAVELPLAN_TRANSITOUS_URL=http://{HOST}:<port>/api "
          "and TRAVELPLAN_TRANSITOUS=1. Ctrl+C stops it.")
    return subprocess.call([motis_binary(workdir), "server", "-d", paths["data"]], cwd=paths["base"])


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("step", choices=("fetch", "config", "import", "serve", "all"))
    parser.add_argument("--region", default="tr")
    parser.add_argument("--workdir", default=os.path.join(REPO_ROOT, ".motis"))
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--refresh", action="store_true", help="download again even when the file exists")
    args = parser.parse_args(argv)

    regions = load_regions()
    if args.region not in regions:
        raise SystemExit(f"unknown region {args.region!r}; known: {', '.join(sorted(regions))}")
    spec = regions[args.region]
    workdir = os.path.abspath(args.workdir)

    if args.step in ("fetch", "all"):
        fetch_motis(workdir, args.refresh)
        fetch_region(workdir, args.region, spec, args.refresh)
    if args.step in ("config", "all"):
        write_config(workdir, args.region, spec, args.port)
    if args.step in ("import", "all"):
        run_import(workdir, args.region, spec)
    if args.step == "serve":
        return serve(workdir, args.region)
    return 0


if __name__ == "__main__":
    sys.exit(main())
