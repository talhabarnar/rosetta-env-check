"""Tests with synthetic Mach-O files. Run: python3 -m unittest discover -s tests"""

import io
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import rosetta_env_check as rec  # noqa: E402

X86 = 0x01000007
ARM = 0x0100000C


def thin(cpu):
    """A minimal thin 64-bit Mach-O header, padded to a realistic size."""
    return struct.pack("<IiiI", 0xFEEDFACF, cpu, 3, 2) + b"\0" * 2048


def fat(*cpus, wide=False):
    magic = 0xCAFEBABF if wide else 0xCAFEBABE
    data = struct.pack(">II", magic, len(cpus))
    for c in cpus:
        if wide:
            data += struct.pack(">iiQQII", c, 3, 4096, 4096, 12, 0)
        else:
            data += struct.pack(">iiIII", c, 3, 4096, 4096, 12)
    return data + b"\0" * 2048


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class MachOTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def test_thin(self):
        self.assertEqual(rec.macho_archs(write(self.d / "a", thin(X86))), {"x86_64"})
        self.assertEqual(rec.macho_archs(write(self.d / "b", thin(ARM))), {"arm64"})

    def test_fat(self):
        self.assertEqual(rec.macho_archs(write(self.d / "u", fat(X86, ARM))), {"x86_64", "arm64"})
        self.assertEqual(rec.macho_archs(write(self.d / "u64", fat(X86, ARM, wide=True))), {"x86_64", "arm64"})

    def test_not_macho(self):
        self.assertIsNone(rec.macho_archs(write(self.d / "t", b"#!/bin/sh\necho hi\n" * 100)))
        # Java class file shares the 0xCAFEBABE magic; version 52 must not be read as 52 architectures
        self.assertIsNone(rec.macho_archs(write(self.d / "J", struct.pack(">IHH", 0xCAFEBABE, 0, 52) + b"\0" * 1000)))
        self.assertIsNone(rec.macho_archs(write(self.d / "short", b"\xcf\xfa")))

    def test_intel_only(self):
        self.assertTrue(rec.is_intel_only({"x86_64"}))
        self.assertFalse(rec.is_intel_only({"x86_64", "arm64"}))
        self.assertFalse(rec.is_intel_only({"arm64"}))


class EnvTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def make_conda(self, name, subdir, cpu):
        env = self.d / name
        write(env / "bin" / "python3.12", thin(cpu))
        os.symlink("python3.12", env / "bin" / "python")
        write(env / "lib" / "libz.1.dylib", thin(cpu))
        write(env / "bin" / "samtools", thin(cpu))
        write(env / "lib" / "python3.12" / "site-packages" / "numpy" / "core.so", thin(cpu))
        write(env / "lib" / "python3.12" / "site-packages" / "foo.py", b"print('x')\n" * 100)
        meta = env / "conda-meta"
        meta.mkdir(parents=True)
        pkgs = [
            ("python", "3.12.1", "conda-forge", ["bin/python3.12"]),
            ("zlib", "1.3", "conda-forge", ["lib/libz.1.dylib"]),
            ("samtools", "1.17", "bioconda", ["bin/samtools"]),
        ]
        for n, v, ch, files in pkgs:
            (meta / (n + "-" + v + "-0.json")).write_text(json.dumps({
                "name": n, "version": v, "channel": "https://conda.anaconda.org/" + ch, "subdir": subdir, "files": files}))
        di = env / "lib" / "python3.12" / "site-packages" / "numpy-1.26.0.dist-info"
        di.mkdir(parents=True)
        (di / "RECORD").write_text("numpy/core.so,sha256=x,1\nnumpy-1.26.0.dist-info/RECORD,,\n")
        return env

    def test_intel_conda_env(self):
        env = self.make_conda("intel", "osx-64", X86)
        r = rec.scan_conda(env, 10000)
        self.assertEqual(r["verdict"], "INTEL")
        self.assertEqual(r["python"], "x86_64")
        self.assertEqual(r["stats"]["intel"], 4)
        self.assertEqual(r["osx64_packages"], 3)
        names = {k[1] for k in r["groups"]}
        self.assertTrue({"python", "zlib", "samtools", "numpy"} <= names)
        self.assertEqual(r["unknown"], [])

    def test_native_conda_env(self):
        env = self.make_conda("native", "osx-arm64", ARM)
        r = rec.scan_conda(env, 10000)
        self.assertEqual(r["verdict"], "OK")
        self.assertEqual(r["stats"]["intel"], 0)
        self.assertEqual(r["stats"]["arm64"], 4)

    def test_mixed_venv(self):
        env = self.d / "venv"
        write(env / "pyvenv.cfg", b"home = /opt/homebrew/bin\n")
        write(env / "bin" / "python3", fat(X86, ARM))
        sp = env / "lib" / "python3.12" / "site-packages"
        write(sp / "oldpkg" / "_ext.cpython-312-darwin.so", thin(X86))
        write(sp / "goodpkg" / "_ext.cpython-312-darwin.so", thin(ARM))
        (sp / "oldpkg-0.1.dist-info").mkdir(parents=True)
        (sp / "oldpkg-0.1.dist-info" / "RECORD").write_text("oldpkg/_ext.cpython-312-darwin.so,,\n")
        r = rec.scan_venv(env, 10000, "venv")
        self.assertEqual(r["verdict"], "MIXED")
        self.assertEqual(r["python"], "universal")
        self.assertIn(("pip", "oldpkg"), r["groups"])

    def test_pip_user_site(self):
        root = self.d / "Library" / "Python" / "3.9"
        sp = root / "lib" / "python" / "site-packages"
        write(sp / "pygame" / "base.cpython-39-darwin.so", thin(X86))
        write(sp / "numpy" / "_core.cpython-39-darwin.so", fat(X86, ARM))
        (sp / "pygame-2.5.0.dist-info").mkdir(parents=True)
        (sp / "pygame-2.5.0.dist-info" / "RECORD").write_text("pygame/base.cpython-39-darwin.so,,\n")
        r = rec.scan_global_python("pip-user", root, None, 10000)
        self.assertEqual(r["verdict"], "MIXED")
        self.assertEqual(r["stats"]["universal"], 1)
        self.assertIn(("pip", "pygame"), r["groups"])

    def test_site_packages_as_root(self):
        sp = self.d / "lib" / "python3.12" / "site-packages"
        write(sp / "mod" / "x.so", thin(ARM))
        (sp / "mod-1.0.dist-info").mkdir(parents=True)
        (sp / "mod-1.0.dist-info" / "RECORD").write_text("mod/x.so,,\n")
        r = rec.scan_global_python("brew-python", sp, None, 10000)
        self.assertEqual(r["verdict"], "OK")
        self.assertEqual(r["name"], "python3.12")

    def test_r_library(self):
        lib = self.d / "R" / "x86_64" / "4.3" / "library"
        write(lib / "Rcpp" / "libs" / "Rcpp.so", thin(X86))
        write(lib / "data.table" / "libs" / "data_table.so", thin(ARM))
        r = rec.scan_r(lib, 10000)
        self.assertEqual(r["verdict"], "MIXED")
        self.assertIn(("R", "Rcpp"), r["groups"])

    def test_suggestions(self):
        bioarm = {"samtools": {"n": "samtools", "s": "native", "arm": "1.25", "v": "1.25"},
                  "oligo-user": {"n": "oligo-user", "s": "blocked", "b": ["bioconductor-oligo"]}}
        s = rec.suggestion({"kind": "conda", "name": "samtools", "channel": "bioconda"}, bioarm)
        self.assertIn("native osx-arm64 build available", s)
        s = rec.suggestion({"kind": "conda", "name": "oligo-user", "channel": "bioconda"}, bioarm)
        self.assertIn("bioconductor-oligo", s)
        s = rec.suggestion({"kind": "conda", "name": "zlib", "channel": "conda-forge"}, bioarm)
        self.assertIn("conda search --platform osx-arm64 zlib", s)

    def test_report_and_json_run(self):
        env = self.make_conda("intel", "osx-64", X86)
        results = [rec.scan_conda(env, 10000)]
        sysinfo = {"macos": "27.2", "machine": "arm64", "rosetta_installed": True, "apple_silicon": True}
        buf = io.StringIO()
        rec.print_report(sysinfo, results, None, rec.Style(False), False, out=buf)
        text = buf.getvalue()
        self.assertIn("INTEL", text)
        self.assertIn("CONDA_SUBDIR=osx-arm64 conda env create", text)
        self.assertIn("1 need attention", text)
        json.dumps(rec.to_json(sysinfo, results), default=str)

    def test_cli_path(self):
        env = self.make_conda("intel", "osx-64", X86)
        self.assertEqual(rec.main(["--path", str(env), "--only", "conda", "--offline", "--json"]), 0)
        self.assertEqual(rec.main(["--path", str(env), "--only", "conda", "--offline", "--fail-on-intel", "--no-color"]), 1)


if __name__ == "__main__":
    unittest.main()
