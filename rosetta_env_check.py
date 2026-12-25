#!/usr/bin/env python3
"""rosetta-env-check: find Intel-only (x86_64) code in your Mac's conda, Python and R environments.

Rosetta 2 is fully supported only through macOS 27. Anything built only for Intel
(conda environments created with CONDA_SUBDIR=osx-64, x86_64 Python wheels, Intel R
packages, Intel Homebrew) will stop working once Rosetta is gone.

This tool only reads files. It never changes, moves or deletes anything.
Standard library only; works with the macOS system Python 3.9 and newer.
"""

import argparse
import json
import os
import platform
import struct
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

__version__ = "0.1.1"

BIOARM_URL = "https://talhabarnar.github.io/bioarm/data.json"
CACHE_DIR = Path.home() / "Library" / "Caches" / "rosetta-env-check"
CACHE_MAX_AGE = 7 * 24 * 3600

# ---------------------------------------------------------------------------
# Mach-O architecture reading
# ---------------------------------------------------------------------------

CPU_NAMES = {
    0x01000007: "x86_64",
    0x00000007: "i386",
    0x0100000C: "arm64",
    0x0200000C: "arm64_32",
    0x0000000C: "arm",
    0x00000012: "ppc",
    0x01000012: "ppc64",
}
INTEL = {"x86_64", "i386"}

# File name endings that are never Mach-O; skipping them keeps scans fast.
SKIP_SUFFIXES = (
    ".py", ".pyc", ".pyi", ".pyx", ".pxd", ".txt", ".md", ".rst", ".json", ".yml", ".yaml",
    ".toml", ".cfg", ".ini", ".h", ".hpp", ".c", ".cpp", ".R", ".r", ".Rd", ".rds", ".rdb",
    ".rdx", ".html", ".htm", ".css", ".js", ".ts", ".map", ".png", ".jpg", ".jpeg", ".gif",
    ".svg", ".ico", ".pdf", ".xml", ".csv", ".tsv", ".gz", ".bz2", ".xz", ".zip", ".whl",
    ".jar", ".tar", ".mo", ".po", ".pem", ".crt", ".sh", ".pl", ".pm", ".tcl", ".tm", ".a",
    ".la", ".pc", ".cmake", ".mat", ".npy", ".npz", ".ttf", ".otf", ".afm", ".typed",
    ".sql", ".lock", ".log", ".java", ".class", ".go", ".rs", ".lua", ".el", ".vim",
)
SKIP_DIRS = {
    "pkgs", "envs", ".git", "__pycache__", "include", "man", "doc", "docs", "locale",
    "terminfo", "conda-meta", "node_modules", "tests", "test", "testing", "help", "html",
}


def macho_archs(path):
    """Return the set of CPU architectures in a Mach-O file, or None if it isn't one."""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
            if len(head) < 8:
                return None
            magic_be = struct.unpack(">I", head[:4])[0]
            if magic_be in (0xCAFEBABE, 0xCAFEBABF):  # fat / universal (big-endian)
                nfat = struct.unpack(">I", head[4:8])[0]
                if nfat == 0 or nfat > 30:  # 0xCAFEBABE is also a Java class file
                    return None
                entry = 20 if magic_be == 0xCAFEBABE else 32
                data = f.read(nfat * entry)
                archs = set()
                for i in range(nfat):
                    chunk = data[i * entry:i * entry + 4]
                    if len(chunk) < 4:
                        break
                    cpu = struct.unpack(">i", chunk)[0] & 0xFFFFFFFF
                    archs.add(CPU_NAMES.get(cpu, hex(cpu)))
                return archs or None
            magic_le = struct.unpack("<I", head[:4])[0]
            if magic_le in (0xFEEDFACE, 0xFEEDFACF):
                cpu = struct.unpack("<i", head[4:8])[0] & 0xFFFFFFFF
                return {CPU_NAMES.get(cpu, hex(cpu))}
            if magic_be in (0xFEEDFACE, 0xFEEDFACF):
                cpu = struct.unpack(">i", head[4:8])[0] & 0xFFFFFFFF
                return {CPU_NAMES.get(cpu, hex(cpu))}
    except (OSError, struct.error):
        return None
    return None


def is_intel_only(archs):
    return bool(archs) and "arm64" not in archs and bool(archs & INTEL)


def iter_candidate_files(root, max_files):
    """Yield regular files under root that might be Mach-O. Does not follow symlinks."""
    count = 0
    stack = [root]
    while stack:
        d = stack.pop()
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_symlink():
                    continue
                if e.is_dir(follow_symlinks=False):
                    if e.name not in SKIP_DIRS:
                        stack.append(e.path)
                    continue
                if not e.is_file(follow_symlinks=False) or e.name.endswith(SKIP_SUFFIXES):
                    continue
                if e.stat(follow_symlinks=False).st_size < 512:
                    continue
            except OSError:
                continue
            count += 1
            if count > max_files:
                return
            yield e.path


# ---------------------------------------------------------------------------
# Environment discovery
# ---------------------------------------------------------------------------

HOME = Path.home()


def short(p):
    s = str(p)
    h = str(HOME)
    return "~" + s[len(h):] if s.startswith(h + os.sep) or s == h else s


def find_conda_envs():
    roots = [
        "miniforge3", "miniconda3", "anaconda3", "mambaforge", "micromamba", "miniconda",
        "anaconda", ".mamba", ".conda", "opt/miniconda3", "opt/anaconda3",
    ]
    candidates = {HOME / r for r in roots}
    candidates |= {Path("/opt/miniconda3"), Path("/opt/anaconda3"), Path("/opt/homebrew/Caskroom/miniforge/base"),
                   Path("/opt/homebrew/Caskroom/miniconda/base"), Path("/usr/local/Caskroom/miniforge/base"),
                   Path("/usr/local/Caskroom/miniconda/base"), Path("/usr/local/anaconda3"), Path("/usr/local/miniconda3")}
    prefix = os.environ.get("CONDA_PREFIX") or os.environ.get("MAMBA_ROOT_PREFIX")
    if prefix:
        candidates.add(Path(prefix))
    envs = set()
    txt = HOME / ".conda" / "environments.txt"
    if txt.is_file():
        for line in txt.read_text(errors="replace").splitlines():
            line = line.strip()
            if line:
                envs.add(Path(line))
    for base in candidates:
        if (base / "conda-meta").is_dir():
            envs.add(base)
        envs_dir = base / "envs"
        if envs_dir.is_dir():
            try:
                for e in envs_dir.iterdir():
                    if (e / "conda-meta").is_dir():
                        envs.add(e)
            except OSError:
                pass
    return sorted(p for p in envs if (p / "conda-meta").is_dir())


def find_python_envs(extra_roots):
    roots = [
        HOME / ".virtualenvs", HOME / ".venvs", HOME / "venvs", HOME / ".local" / "pipx" / "venvs",
        HOME / "Library" / "Caches" / "pypoetry" / "virtualenvs", HOME / ".cache" / "pypoetry" / "virtualenvs",
        HOME / ".local" / "share" / "virtualenvs",
    ]
    found = set()
    for r in roots + list(extra_roots):
        if not r.is_dir():
            continue
        if (r / "pyvenv.cfg").is_file():
            found.add(r)
            continue
        # look a few levels down for pyvenv.cfg
        for depth_root, dirs, files in _walk_limited(r, 3):
            if "pyvenv.cfg" in files:
                found.add(Path(depth_root))
                dirs[:] = []
    pyenv = HOME / ".pyenv" / "versions"
    pyenvs = []
    if pyenv.is_dir():
        pyenvs = sorted(p for p in pyenv.iterdir() if (p / "bin").is_dir() and not p.is_symlink())
    return sorted(found), pyenvs


def _walk_limited(root, max_depth):
    root = str(root)
    base_depth = root.rstrip(os.sep).count(os.sep)
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".") and d != "site-packages"]
        if dirpath.count(os.sep) - base_depth >= max_depth:
            dirs[:] = []
        yield dirpath, dirs, files


def find_global_pythons():
    """Python installs used without a venv: pip --user, python.org, Homebrew."""
    found = []
    for d in sorted((HOME / "Library" / "Python").glob("*")):
        if (d / "lib").is_dir():
            found.append(("pip-user", d, None))
    fw = Path("/Library/Frameworks/Python.framework/Versions")
    if fw.is_dir():
        for v in sorted(fw.iterdir()):
            if v.name != "Current" and not v.is_symlink() and (v / "bin").is_dir():
                found.append(("python.org", v, v / "bin" / "python3"))
    for prefix in (Path("/opt/homebrew"), Path("/usr/local")):
        for sp in sorted(prefix.glob("lib/python3*/site-packages")):
            ver = sp.parent.name.replace("python", "")
            found.append(("brew-python", sp, prefix / "bin" / ("python" + ver)))
    return found


def find_r_libraries():
    libs = []
    for p in sorted((HOME / "Library" / "R").glob("*/*/library")) + sorted((HOME / "Library" / "R").glob("*/library")):
        libs.append(p)
    fw = Path("/Library/Frameworks/R.framework/Versions")
    if fw.is_dir():
        for v in sorted(fw.iterdir()):
            if v.name != "Current" and (v / "Resources").is_dir():
                libs.append(v / "Resources")
    return libs


def find_intel_homebrew():
    cellar = Path("/usr/local/Cellar")
    return cellar if cellar.is_dir() and Path("/usr/local/bin/brew").exists() else None


# ---------------------------------------------------------------------------
# Ownership: which package does a file belong to?
# ---------------------------------------------------------------------------

def conda_packages(env):
    """Map relative file path -> package record, plus the list of package records."""
    owners, pkgs = {}, []
    meta = env / "conda-meta"
    try:
        files = sorted(meta.glob("*.json"))
    except OSError:
        files = []
    for f in files:
        try:
            rec = json.loads(f.read_text(errors="replace"))
        except (OSError, ValueError):
            continue
        info = {
            "name": rec.get("name", f.stem),
            "version": rec.get("version", ""),
            "channel": _channel_name(rec.get("channel") or rec.get("schannel") or ""),
            "subdir": rec.get("subdir") or _subdir_from_url(rec.get("url", "")),
            "kind": "conda",
        }
        pkgs.append(info)
        for rel in rec.get("files", []) or []:
            owners[rel] = info
    return owners, pkgs


def _channel_name(ch):
    ch = ch.rstrip("/")
    for part in reversed(ch.split("/")):
        if part and part not in ("osx-64", "osx-arm64", "noarch", "linux-64"):
            return part
    return ch


def _subdir_from_url(url):
    for s in ("osx-arm64", "osx-64", "noarch"):
        if "/" + s + "/" in url:
            return s
    return ""


def pip_owners(env):
    """Map path relative to env -> pip distribution, from *.dist-info/RECORD files."""
    owners = {}
    sps = [env] if env.name == "site-packages" else []
    sps += list(env.glob("lib/python*/site-packages")) + list(env.glob("lib/site-packages"))
    for sp in sps:
        try:
            infos = list(sp.glob("*.dist-info"))
        except OSError:
            continue
        for di in infos:
            name, _, version = di.name[:-len(".dist-info")].partition("-")
            info = {"name": name.replace("_", "-").lower(), "version": version, "kind": "pip"}
            rec = di / "RECORD"
            try:
                lines = rec.read_text(errors="replace").splitlines()
            except OSError:
                continue
            for line in lines:
                rel = line.split(",", 1)[0]
                if not rel:
                    continue
                full = os.path.normpath(os.path.join(str(sp), rel))
                try:
                    owners[os.path.relpath(full, str(env))] = info
                except ValueError:
                    pass
    return owners


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

def scan_tree(root, owners, max_files, owner_from_path=None):
    """Scan a directory. Returns (native, universal, intel_only list, other)."""
    stats = {"arm64": 0, "universal": 0, "intel": 0}
    intel_files = []
    for path in iter_candidate_files(str(root), max_files):
        archs = macho_archs(path)
        if not archs:
            continue
        if is_intel_only(archs):
            stats["intel"] += 1
            rel = os.path.relpath(path, str(root))
            owner = owners.get(rel)
            if owner is None and owner_from_path:
                owner = owner_from_path(rel)
            intel_files.append((rel, owner))
        elif "arm64" in archs and archs & INTEL:
            stats["universal"] += 1
        elif "arm64" in archs:
            stats["arm64"] += 1
    return stats, intel_files


def interpreter_arch(path):
    try:
        real = os.path.realpath(str(path))
    except OSError:
        return None
    archs = macho_archs(real)
    if not archs:
        return None
    if is_intel_only(archs):
        return "x86_64"
    if "arm64" in archs and archs & INTEL:
        return "universal"
    if "arm64" in archs:
        return "arm64"
    return ",".join(sorted(archs))


def verdict(stats, interp):
    total = stats["arm64"] + stats["universal"] + stats["intel"]
    if interp == "x86_64" or (total and stats["intel"] == total):
        return "INTEL"
    if stats["intel"]:
        return "MIXED"
    if total == 0:
        return "EMPTY"
    return "OK"


def group_owners(intel_files):
    groups = {}
    unknown = []
    for rel, owner in intel_files:
        if owner is None:
            unknown.append(rel)
            continue
        key = (owner.get("kind"), owner.get("name"))
        g = groups.setdefault(key, {"owner": owner, "files": []})
        g["files"].append(rel)
    return groups, unknown


def scan_conda(env, max_files):
    owners, pkgs = conda_packages(env)
    owners.update({k: v for k, v in pip_owners(env).items() if k not in owners})
    stats, intel_files = scan_tree(env, owners, max_files)
    interp = interpreter_arch(env / "bin" / "python")
    intel_pkgs = [p for p in pkgs if p["subdir"] == "osx-64"]
    groups, unknown = group_owners(intel_files)
    # packages that are osx-64 according to conda-meta, even if no binary was flagged
    for p in intel_pkgs:
        groups.setdefault(("conda", p["name"]), {"owner": p, "files": []})
    return {
        "type": "conda", "path": str(env), "name": env.name, "verdict": verdict(stats, interp) if not intel_pkgs or stats["intel"] else "MIXED",
        "python": interp, "stats": stats, "osx64_packages": len(intel_pkgs), "packages": len(pkgs),
        "groups": groups, "unknown": unknown,
    }


def scan_venv(env, max_files, kind):
    owners = pip_owners(env)
    stats, intel_files = scan_tree(env, owners, max_files)
    interp = interpreter_arch(env / "bin" / "python3") or interpreter_arch(env / "bin" / "python")
    groups, unknown = group_owners(intel_files)
    return {"type": kind, "path": str(env), "name": env.name, "verdict": verdict(stats, interp),
            "python": interp, "stats": stats, "groups": groups, "unknown": unknown}


def scan_global_python(kind, root, interpreter, max_files):
    owners = pip_owners(root)
    stats, intel_files = scan_tree(root, owners, max_files)
    interp = interpreter_arch(interpreter) if interpreter else None
    groups, unknown = group_owners(intel_files)
    name = root.name if kind != "brew-python" else root.parent.name
    return {"type": kind, "path": str(root), "name": name, "verdict": verdict(stats, interp),
            "python": interp, "stats": stats, "groups": groups, "unknown": unknown}


def scan_r(lib, max_files):
    def owner_from_path(rel):
        parts = Path(rel).parts
        if "library" in parts:
            i = parts.index("library")
            if i + 1 < len(parts):
                return {"name": parts[i + 1], "version": "", "kind": "R"}
        if lib.name == "library" and parts:
            return {"name": parts[0], "version": "", "kind": "R"}
        return None
    stats, intel_files = scan_tree(lib, {}, max_files, owner_from_path)
    interp = interpreter_arch(lib / "bin" / "exec" / "R") if lib.name == "Resources" else None
    groups, unknown = group_owners(intel_files)
    return {"type": "R", "path": str(lib), "name": lib.parent.name if lib.name == "Resources" else lib.parent.name,
            "verdict": verdict(stats, interp), "python": None, "r": interp, "stats": stats,
            "groups": groups, "unknown": unknown}


def scan_homebrew(cellar, max_files):
    def owner_from_path(rel):
        parts = Path(rel).parts
        return {"name": parts[0], "version": parts[1] if len(parts) > 1 else "", "kind": "brew"} if parts else None
    stats, intel_files = scan_tree(cellar, {}, max_files, owner_from_path)
    groups, unknown = group_owners(intel_files)
    return {"type": "homebrew", "path": str(cellar), "name": "Intel Homebrew (/usr/local)",
            "verdict": verdict(stats, None), "python": None, "stats": stats, "groups": groups, "unknown": unknown}


def scan_path(p, max_files):
    stats, intel_files = scan_tree(p, {}, max_files)
    groups, unknown = group_owners(intel_files)
    return {"type": "folder", "path": str(p), "name": p.name, "verdict": verdict(stats, None),
            "python": None, "stats": stats, "groups": groups, "unknown": unknown}


# ---------------------------------------------------------------------------
# Suggestions (BioArm data for Bioconda packages)
# ---------------------------------------------------------------------------

def load_bioarm(offline):
    if offline:
        return None
    cache = CACHE_DIR / "bioarm.json"
    try:
        if cache.is_file() and time.time() - cache.stat().st_mtime < CACHE_MAX_AGE:
            return _index_bioarm(json.loads(cache.read_text()))
    except (OSError, ValueError):
        pass
    try:
        req = urllib.request.Request(BIOARM_URL, headers={"User-Agent": "rosetta-env-check/" + __version__})
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
        data = json.loads(raw)
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            cache.write_bytes(raw)
        except OSError:
            pass
        return _index_bioarm(data)
    except Exception:
        try:
            if cache.is_file():
                return _index_bioarm(json.loads(cache.read_text()))
        except (OSError, ValueError):
            pass
        return None


def _index_bioarm(data):
    return {p["n"]: p for p in data.get("packages", [])}


def suggestion(owner, bioarm):
    kind = owner.get("kind")
    name = owner.get("name", "")
    if kind == "conda":
        if owner.get("channel") == "bioconda" or (bioarm and name in bioarm and owner.get("channel") != "conda-forge"):
            if bioarm is None:
                return "check https://talhabarnar.github.io/bioarm/?q=" + name
            rec = bioarm.get(name)
            if rec is None:
                return "not found in Bioconda's index"
            s = rec.get("s")
            if s == "native":
                return "native osx-arm64 build available (" + str(rec.get("arm")) + ")"
            if s == "noarch":
                return "platform-independent in Bioconda; reinstall natively"
            if s == "lagging":
                return "osx-arm64 build exists for " + str(rec.get("arm")) + " (latest is " + str(rec.get("v")) + ")"
            if s == "blocked":
                return "noarch, but needs " + ", ".join(rec.get("b", [])) + " which has no ARM build"
            if s == "rosetta":
                return "no ARM build in Bioconda yet; use Docker or a Linux VM after Rosetta ends"
            if s == "linux":
                return "Linux only in Bioconda; use Docker or a Linux VM"
        return "check: conda search --platform osx-arm64 " + name
    if kind == "pip":
        return "reinstall in a native (arm64) Python: pip install --force-reinstall " + name
    if kind == "R":
        return "reinstall with a native (arm64) R: install.packages(\"" + name + "\")"
    if kind == "brew":
        return "reinstall with native Homebrew in /opt/homebrew: brew install " + name
    return ""


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

class Style:
    def __init__(self, enabled):
        self.enabled = enabled

    def __call__(self, text, code):
        return "\033[" + code + "m" + text + "\033[0m" if self.enabled else text


VERDICT_STYLE = {"OK": "32", "INTEL": "31;1", "MIXED": "33;1", "EMPTY": "90"}


def system_info():
    info = {"macos": platform.mac_ver()[0] or platform.platform(), "machine": platform.machine()}
    info["rosetta_installed"] = Path("/Library/Apple/usr/libexec/oah/libRosettaRuntime").exists()
    try:
        out = subprocess.run(["sysctl", "-n", "sysctl.proc_translated"], capture_output=True, text=True, timeout=5)
        info["this_python_translated"] = out.stdout.strip() == "1"
    except Exception:
        info["this_python_translated"] = None
    try:
        out = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True, timeout=5)
        info["apple_silicon"] = out.stdout.strip() == "1"
    except Exception:
        info["apple_silicon"] = None
    return info


def rebuild_hint(env):
    n = env["name"]
    if env["type"] == "conda":
        return [
            "conda env export -p " + short(env["path"]) + " --from-history > " + n + ".yml",
            "CONDA_SUBDIR=osx-arm64 conda env create -n " + n + "-arm64 -f " + n + ".yml",
            "conda activate " + n + "-arm64 && conda config --env --set subdir osx-arm64",
        ]
    if env["type"] in ("pip-user", "python.org", "brew-python", "python"):
        return ["reinstall the listed packages with a native (arm64) Python: python3 -m pip install --force-reinstall <package>"]
    if env["type"] in ("venv", "pyenv"):
        return ["recreate it with a native Python: /opt/homebrew/bin/python3 -m venv <new-env>, then pip install -r requirements.txt"]
    return []


def print_report(sysinfo, results, bioarm, style, verbose, out=sys.stdout):
    w = out.write
    w(style("rosetta-env-check " + __version__, "1") + "  ·  macOS " + str(sysinfo["macos"]) + "  ·  "
      + ("Apple Silicon" if sysinfo.get("apple_silicon") else str(sysinfo["machine"])) + "  ·  Rosetta "
      + ("installed" if sysinfo["rosetta_installed"] else "not installed") + "\n")
    if sysinfo.get("this_python_translated"):
        w(style("Note: this Python itself is running under Rosetta (it is an Intel build).\n", "33"))
    needs_bioarm = any(r["type"] == "conda" and r["verdict"] in ("INTEL", "MIXED") for r in results)
    if bioarm is None and needs_bioarm:
        w(style("Bioconda suggestions unavailable (offline or BioArm unreachable).\n", "90"))
    w("\n")
    if not results:
        w("No conda, Python or R environments found in the usual places. Use --path to scan a folder.\n")
        return
    attention = 0
    for env in results:
        v = env["verdict"]
        if v in ("INTEL", "MIXED"):
            attention += 1
        st = env["stats"]
        native = st["arm64"] + st["universal"]
        head = "{:<11} {:<7} {}".format(env["type"], style("{:<5}".format(v), VERDICT_STYLE.get(v, "0")), short(env["path"]))
        w(head + "\n")
        detail = "            {} native/universal, {} Intel-only binaries".format(native, st["intel"])
        if env.get("python"):
            detail += " · python " + env["python"]
        if env.get("r"):
            detail += " · R " + env["r"]
        if env.get("osx64_packages"):
            detail += " · {} of {} conda packages are osx-64".format(env["osx64_packages"], env["packages"])
        w(style(detail, "90") + "\n")
        if v in ("INTEL", "MIXED"):
            groups = sorted(env["groups"].values(), key=lambda g: (-len(g["files"]), g["owner"].get("name", "")))
            limit = len(groups) if verbose else 12
            for g in groups[:limit]:
                o = g["owner"]
                label = o.get("name", "?") + (" " + o["version"] if o.get("version") else "")
                if o.get("channel"):
                    label += " (" + o["channel"] + ")"
                s = suggestion(o, bioarm)
                w("          - {:<38} {}\n".format(label[:38], style(s, "36")))
            if len(groups) > limit:
                w(style("          ... and {} more (use --verbose)\n".format(len(groups) - limit), "90"))
            if env["unknown"]:
                shown = env["unknown"][: (len(env["unknown"]) if verbose else 3)]
                w(style("          {} Intel-only files not owned by a package, e.g. {}\n".format(
                    len(env["unknown"]), ", ".join(shown)), "90"))
            hint = rebuild_hint(env)
            if hint:
                w("          Rebuild natively (the old environment is left untouched):\n")
                for line in hint:
                    w("            " + style(line, "1") + "\n")
        w("\n")
    total = len(results)
    w(style("{} environment(s) scanned, {} need attention before Rosetta ends (after macOS 27).".format(total, attention),
            "1") + "\n")


def to_json(sysinfo, results):
    out = []
    for env in results:
        e = {k: v for k, v in env.items() if k not in ("groups", "unknown")}
        e["intel_only"] = [
            {"package": g["owner"].get("name"), "version": g["owner"].get("version"), "kind": g["owner"].get("kind"),
             "channel": g["owner"].get("channel"), "subdir": g["owner"].get("subdir"), "files": g["files"]}
            for g in env["groups"].values()
        ]
        e["intel_only_unowned"] = env["unknown"]
        out.append(e)
    return {"tool": "rosetta-env-check", "version": __version__, "system": sysinfo, "environments": out}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="rosetta-env-check",
        description="Find Intel-only (x86_64) code in conda, Python and R environments on a Mac. Read-only.")
    ap.add_argument("--path", action="append", default=[], metavar="DIR",
                    help="also scan this folder (repeatable); a folder that is a conda env or venv is treated as one")
    ap.add_argument("--only", choices=["conda", "python", "r", "homebrew"], action="append",
                    help="limit the scan to these kinds (repeatable)")
    ap.add_argument("--json", action="store_true", help="print machine-readable JSON")
    ap.add_argument("--offline", action="store_true", help="don't download Bioconda (BioArm) data")
    ap.add_argument("--verbose", "-v", action="store_true", help="list every package and file")
    ap.add_argument("--max-files", type=int, default=400000, help="safety limit per environment (default 400000)")
    ap.add_argument("--fail-on-intel", action="store_true", help="exit with status 1 if anything Intel-only is found")
    ap.add_argument("--no-color", action="store_true", help="plain output")
    ap.add_argument("--version", action="version", version="%(prog)s " + __version__)
    args = ap.parse_args(argv)

    kinds = set(args.only or ["conda", "python", "r", "homebrew"])
    extra = [Path(p).expanduser().resolve() for p in args.path]
    results = []
    seen = set()

    def add(res):
        if res["path"] not in seen:
            seen.add(res["path"])
            results.append(res)

    for p in extra:
        if (p / "conda-meta").is_dir():
            add(scan_conda(p, args.max_files))
        elif (p / "pyvenv.cfg").is_file():
            add(scan_venv(p, args.max_files, "venv"))
        elif p.name == "site-packages" or list(p.glob("lib/python*/site-packages")):
            add(scan_global_python("python", p, None, args.max_files))
    if "conda" in kinds:
        for env in find_conda_envs():
            add(scan_conda(env, args.max_files))
    if "python" in kinds:
        venvs, pyenvs = find_python_envs([p for p in extra if not (p / "conda-meta").is_dir()])
        for v in venvs:
            add(scan_venv(v, args.max_files, "venv"))
        for v in pyenvs:
            add(scan_venv(v, args.max_files, "pyenv"))
        for kind, root, interp in find_global_pythons():
            add(scan_global_python(kind, root, interp, args.max_files))
    if "r" in kinds:
        for lib in find_r_libraries():
            add(scan_r(lib, args.max_files))
    if "homebrew" in kinds:
        cellar = find_intel_homebrew()
        if cellar:
            add(scan_homebrew(cellar, args.max_files))
    for p in extra:
        if str(p) not in seen and p.is_dir():
            add(scan_path(p, args.max_files))

    sysinfo = system_info()
    bioarm = None
    if any(r["type"] == "conda" and r["verdict"] in ("INTEL", "MIXED") for r in results):
        bioarm = load_bioarm(args.offline)
    if args.json:
        json.dump(to_json(sysinfo, results), sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
    else:
        color = sys.stdout.isatty() and not args.no_color and os.environ.get("NO_COLOR") is None
        print_report(sysinfo, results, bioarm, Style(color), args.verbose)
    if args.fail_on_intel and any(r["verdict"] in ("INTEL", "MIXED") for r in results):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
