"""Build a deterministic, allowlisted source ZIP and optional portable Windows ZIP."""

import argparse
import ast
import hashlib
import json
import os
import re
import sys
import tempfile
import zipfile
from importlib.metadata import files
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ASSETS = "index.html app.css app.js charts.js costs.js daily.js providers.js quota.js sessions.js ui.js quotahawk.ico quotahawk.svg"
MODULES = """__init__ access account allowance daily desktop index local_usage notifications preferences pricing
             providers quota reports server session_time startup telemetry tray"""
TESTS = """access account_source archives concurrent daily desktop five_hours http monitor providers
           quota_notifications release session_costs"""
DOCUMENTS = "README.md LICENSE PRIVACY.md SECURITY.md CHANGELOG.md CONTRIBUTING.md"
SOURCE = [
    *DOCUMENTS.split(), ".gitignore", ".gitattributes", "monitor.py", "requirements.txt",
    "scripts/build-windows.ps1", "scripts/release.py", "windows/QuotaHawk.cs", "windows/QuotaHawk.manifest",
    "windows/version-info.in", "docs/overview.png", "docs/analytics.png", "docs/other-tools.png", "docs/daily.png",
    *(f"quotahawk/{name}.py" for name in MODULES.split()),
    *(f"quotahawk/static/{name}" for name in ASSETS.split()),
    *(f"tests/test_{name}.py" for name in TESTS.split()),
]


def version():
    tree = ast.parse((ROOT / "quotahawk/__init__.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "__version__":
            value = ast.literal_eval(node.value)
            if re.fullmatch(r"\d+\.\d+\.\d+(?:-rc\.\d+)?", value):
                return value
    raise ValueError("Set a valid release version in quotahawk/__init__.py")


def source_files():
    result = {}
    for name in SOURCE:
        path = ROOT / name
        if path.is_symlink() or not path.resolve(strict=True).is_relative_to(ROOT):
            raise ValueError(f"Unexpected release source: {name}")
        data = path.read_bytes()
        result[name] = data if path.suffix in (".png", ".ico") else data.replace(b"\r\n", b"\n")
    return result


def windows_notices():
    desktop = ROOT / "build/desktop"
    notices = {
        "Python.txt": Path(sys.base_prefix) / "LICENSE.txt",
        "WebView2.txt": desktop / "LICENSE.txt",
        "WebView2-NOTICE.txt": desktop / "NOTICE.txt",
    }
    for distribution, expected in [
        ("pyinstaller", {"COPYING.txt": "PyInstaller.txt"}),
        ("backports.zstd", {"LICENSE.txt": "backports.zstd.txt", "LICENSE_zstd.txt": "Zstandard.txt"}),
    ]:
        if distribution == "backports.zstd" and sys.version_info >= (3, 14):
            continue
        entries = files(distribution) or []
        for original, target in expected.items():
            notice = next((entry.locate() for entry in entries if entry.name == original), None)
            if not notice:
                raise FileNotFoundError(f"Missing notice for {distribution}: {original}")
            notices[target] = notice
    return {name: source.read_bytes() for name, source in notices.items()}


def prepare_windows():
    """Put the exact bundled notices and version resource in the build directory."""
    dest = ROOT / "build/notices"
    dest.mkdir(parents=True, exist_ok=True)
    notices = windows_notices()
    for name, data in notices.items():
        (dest / name).write_bytes(data)
    semver = version()
    base, _, rc = semver.partition("-rc.")
    parts = tuple(int(n) for n in [*base.split("."), rc or "0"])
    template = (ROOT / "windows/version-info.in").read_text(encoding="utf-8")
    resource = template.replace("@VERSION@", semver).replace("@PARTS@", str(parts)).replace("@FLAGS@", "2" if rc else "0")
    (ROOT / "build/windows-version.txt").write_text(resource, encoding="utf-8")
    print(json.dumps({"version":semver, "notices":list(notices), "assets":ASSETS.split()}))


def archive(dest, suffix, contents):
    folder = f"QuotaHawk-{version()}"
    path = dest / f"{folder}-{suffix}.zip"
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        staged = Path(tmp) / path.name
        with zipfile.ZipFile(staged, "w") as z:
            for name, data in sorted(contents.items()):
                info = zipfile.ZipInfo(f"{folder}/{name}", (2026,12,30,0,0,0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                z.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
        with zipfile.ZipFile(staged) as z:
            if z.testzip() is not None or len(z.namelist()) != len(contents):
                raise ValueError("Release archive verification failed.")
        os.replace(staged, path)
    return path


def checksum(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prepare-windows", action="store_true")
    parser.add_argument("--exe", type=Path, help="Also package a Windows build")
    parser.add_argument("--dest", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if args.prepare_windows:
        prepare_windows()
        return
    dest = args.dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    source = source_files()
    built = [archive(dest,"source",source)]
    if args.exe:
        exe = args.exe.resolve(strict=True)
        digest = checksum(exe)
        if exe.name != "QuotaHawk.exe" or Path(str(exe)+".sha256").read_text().split()[0] != digest:
            raise ValueError("Windows executable name or checksum does not match.")
        portable = {k:v for k,v in source.items() if k in DOCUMENTS.split() or k.startswith("docs/")}
        portable["quotahawk/static/quotahawk.svg"] = source["quotahawk/static/quotahawk.svg"]
        portable["QuotaHawk.exe"] = exe.read_bytes()
        portable["QuotaHawk.exe.sha256"] = f"{digest}  QuotaHawk.exe\n".encode()
        for name, data in windows_notices().items():
            portable["notices/"+name] = data
        built.append(archive(dest,"windows-x64",portable))
        built.append(exe)
    sums = "".join(f"{checksum(path)}  {path.name}\n" for path in built)
    (dest / "SHA256SUMS.txt").write_bytes(sums.encode("ascii"))
    print(sums, end="")


if __name__ == "__main__":
    main()
