"""Build a self-contained Windows x64 portable SongForge directory.

Produces ``dist/SongForge/`` containing:
- ``SongForge.exe`` (windowed PySide6 GUI)
- ``SongForgeWorker.exe`` (hidden helper sharing ``_internal/`` for --worker / --whisper-child)
- ``Runtime/ffmpeg/bin/{ffmpeg.exe,ffprobe.exe,LICENSE.txt}`` (official BtbN LGPL static build)
- Clean portable folders (Input, Output, Review, Vocals, Models, Config, Cache, Work, Archive, Logs)
- ``README.md`` and ``THIRD_PARTY_LICENSES.md``
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx

from songforge.adapters.catalog import MDX
from songforge.adapters.models import verify_model
from songforge.domain.workspace import PortableWorkspace, is_link

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "packaging" / "songforge.spec"
PACKAGING_LICENSES = ROOT / "packaging" / "licenses"
FFMPEG_FILENAME = "ffmpeg-n8.1.4-43-gfc652537fd-win64-lgpl-8.1.zip"
FFMPEG_LGPL_URL = (
    "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/"
    f"autobuild-2026-12-22-12-44/{FFMPEG_FILENAME}"
)
FFMPEG_CACHE = ROOT / "build" / "downloads" / FFMPEG_FILENAME
# The original v0.1.0 cache has a different top-level ZIP directory.
# ffmpeg.exe, ffprobe.exe and LICENSE.txt are byte-identical in both archives.
FFMPEG_ARCHIVE_HASHES = frozenset({
    "e4abfdfd628137c9ac3fd34b828883e781ad25483ede5aa63139de30a0d9b9a4",
    "9be27c74d6418de09cd89cd728aabe0232867310d30d6211897a5ce5d48e889e",
})
BUNDLED_PYTHON_PACKAGES = (
    "anyio",
    "certifi",
    "cffi",
    "colorama",
    "flatbuffers",
    "h11",
    "httpcore",
    "httpx",
    "idna",
    "mpmath",
    "numpy",
    "packaging",
    "protobuf",
    "pycparser",
    "scipy",
    "soundfile",
    "sympy",
    "typing_extensions",
)
DISALLOWED_GPL_QT_PREFIXES = (
    "qt6virtualkeyboard",
    "qtvirtualkeyboard",
    "qt6webengine",
    "qt6charts",
    "qt6datavisualization",
)


def check_model_distribution(bundle_dir: Path) -> None:
    """Exclude managed model caches and the optional Voc FT weight from shipping."""
    names = {MDX.filename.casefold(), Path(MDX.urls[0]).name.casefold()}
    for path in bundle_dir.rglob("*"):
        if not path.is_file():
            continue
        if path.relative_to(bundle_dir).parts[0].casefold() == "models":
            raise RuntimeError("发布包 Models 目录必须为空，请在干净目录中构建")
        if path.name.casefold() in names or (
            path.stat().st_size == MDX.size_bytes and verify_model(path, MDX)
        ):
            raise RuntimeError("MDX Voc FT 权重仅支持按需获取，禁止随便携包分发")


def check_license_distribution(bundle_dir: Path) -> None:
    """Ensure GPL-only modules are absent and required third-party notices exist."""
    for path in bundle_dir.rglob("*"):
        rel_parts = tuple(part.casefold() for part in path.relative_to(bundle_dir).parts)
        if any(part == "mutagen" or part.startswith("mutagen-") for part in rel_parts):
            raise RuntimeError(f"检测到 GPL 组件 mutagen，禁止打入便携包：{path.name}")
        if path.is_file():
            lower_name = path.name.casefold()
            if lower_name.startswith(DISALLOWED_GPL_QT_PREFIXES):
                raise RuntimeError(f"检测到 GPL-only Qt 组件，禁止打入便携包：{path.name}")

    required_notices = (
        bundle_dir / "THIRD_PARTY_LICENSES.md",
        bundle_dir / "Runtime" / "ffmpeg" / "bin" / "LICENSE.txt",
        bundle_dir / "LICENSES" / "LGPL-3.0.txt",
        bundle_dir / "LICENSES" / "GPL-3.0.txt",
    )
    missing = [str(p.relative_to(bundle_dir)) for p in required_notices if not p.is_file()]
    if missing:
        raise RuntimeError(f"发布包缺少必要第三方许可文本：{missing}")


def install_third_party_licenses(bundle_dir: Path) -> None:
    """Collect third-party license texts into ``LICENSES/`` inside the portable bundle."""
    licenses_dir = bundle_dir / "LICENSES"
    licenses_dir.mkdir(parents=True, exist_ok=True)

    for name in ("LGPL-3.0.txt", "GPL-3.0.txt"):
        src = PACKAGING_LICENSES / name
        if not src.is_file():
            raise RuntimeError(f"缺少打包许可文件：{src}")
        shutil.copy2(src, licenses_dir / name)

    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    if python_license.is_file():
        shutil.copy2(python_license, licenses_dir / "Python-3.12-LICENSE.txt")

    internal = bundle_dir / "_internal"
    libsndfile_copying = internal / "_soundfile_data" / "COPYING"
    if not libsndfile_copying.is_file():
        libsndfile_copying = (
            Path(sys.prefix) / "Lib" / "site-packages" / "_soundfile_data" / "COPYING"
        )
    if libsndfile_copying.is_file():
        shutil.copy2(libsndfile_copying, licenses_dir / "libsndfile-LGPL-2.1-COPYING.txt")

    ort_root = Path(sys.prefix) / "Lib" / "site-packages" / "onnxruntime"
    for src_name, dst_name in (
        ("LICENSE", "onnxruntime-LICENSE.txt"),
        ("ThirdPartyNotices.txt", "onnxruntime-ThirdPartyNotices.txt"),
    ):
        src = ort_root / src_name
        if src.is_file():
            shutil.copy2(src, licenses_dir / dst_name)

    py_dir = licenses_dir / "python"
    py_dir.mkdir(parents=True, exist_ok=True)
    for pkg_name in BUNDLED_PYTHON_PACKAGES:
        try:
            dist = importlib.metadata.distribution(pkg_name)
        except importlib.metadata.PackageNotFoundError:
            continue
        files = dist.files or []
        copied = 0
        for rel in files:
            rel_str = str(rel).replace("\\", "/")
            if ".dist-info/" not in rel_str:
                continue
            low = rel.name.casefold()
            if not any(tok in low for tok in ("licen", "copying", "notice")):
                continue
            src = Path(dist.locate_file(rel))
            if not src.is_file():
                continue
            suffix = "" if copied == 0 else f"-{copied}"
            dest = py_dir / f"{pkg_name}{suffix}-{rel.name}"
            shutil.copy2(src, dest)
            copied += 1


def _verified_archive(path: Path) -> bool:
    with path.open("rb") as archive:
        return hashlib.file_digest(archive, "sha256").hexdigest() in FFMPEG_ARCHIVE_HASHES


def _download_ffmpeg_lgpl(cache_zip: Path, *, proxy: str | None = None) -> Path:
    cache_zip.parent.mkdir(parents=True, exist_ok=True)
    legacy = cache_zip.with_name("ffmpeg-n8.1-latest-win64-lgpl-8.1.zip")
    for candidate in (cache_zip, legacy):
        if candidate.is_file() and _verified_archive(candidate):
            return candidate
    print(f"[packaging] Downloading BtbN static LGPL FFmpeg 8.1 -> {cache_zip}", flush=True)
    with tempfile.TemporaryDirectory(dir=cache_zip.parent) as tmp:
        part = Path(tmp) / "ffmpeg.zip"
        with httpx.stream(
            "GET", FFMPEG_LGPL_URL, timeout=60, follow_redirects=True, proxy=proxy, trust_env=False
        ) as resp:
            resp.raise_for_status()
            with part.open("xb") as out:
                for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                    out.write(chunk)
        if not _verified_archive(part):
            raise RuntimeError("下载的 FFmpeg 压缩包 SHA-256 校验失败")
        part.replace(cache_zip)
    return cache_zip


def install_lgpl_ffmpeg(zip_path: Path, target_bin: Path) -> None:
    if not _verified_archive(zip_path):
        raise RuntimeError("FFmpeg 压缩包 SHA-256 校验失败，请使用指定版本")
    target_bin.mkdir(parents=True, exist_ok=True)
    wanted = {"ffmpeg.exe", "ffprobe.exe", "LICENSE.txt"}
    extracted: set[str] = set()
    with zipfile.ZipFile(zip_path) as zf:
        for member in zf.namelist():
            base = Path(member).name
            if base not in wanted or member.endswith("/"):
                continue
            if base.endswith(".exe") and "/bin/" not in member.replace("\\", "/"):
                continue
            dest = target_bin / base
            with zf.open(member) as src, dest.open("wb") as dst:
                shutil.copyfileobj(src, dst)
            extracted.add(base)

    missing = {"ffmpeg.exe", "ffprobe.exe"} - extracted
    if missing:
        raise RuntimeError(f"FFmpeg 压缩包缺少必要文件：{sorted(missing)}")

    # Verify non-GPL static build & required codecs
    ver = subprocess.run(
        [str(target_bin / "ffmpeg.exe"), "-version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if "--enable-gpl" in ver:
        raise RuntimeError("检测到 GPL FFmpeg 构建，已阻止打包，请使用 LGPL 静态构建")
    encoders = subprocess.run(
        [str(target_bin / "ffmpeg.exe"), "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    for codec in ("libmp3lame", "flac"):
        if codec not in encoders:
            raise RuntimeError(f"FFmpeg 构建缺少必需编码器：{codec}")
    print(f"[packaging] Verified LGPL static FFmpeg:\n{ver.splitlines()[0]}", flush=True)


def _check_destination(bundle_dir: Path) -> None:
    """PyInstaller --noconfirm removes the whole existing COLLECT directory."""
    if is_link(bundle_dir):
        raise RuntimeError("便携包目标为链接或目录联接，请用 --dist 指定新目录")
    if not bundle_dir.exists():
        return
    workspace = PortableWorkspace(bundle_dir)
    for folder in workspace.all_directories():
        if is_link(folder) or (
            folder != workspace.runtime_dir
            and folder.exists()
            and (not folder.is_dir() or any(folder.iterdir()))
        ):
            raise RuntimeError(f"目标 {folder.name}/ 含用户数据或链接，请用 --dist 指定新目录")
    if any(bundle_dir.iterdir()) and not (bundle_dir / "SongForge.exe").is_file():
        raise RuntimeError("目标目录非空且无法识别为旧便携包，请用 --dist 指定新目录")


def build_portable(
    *,
    output_dir: Path,
    ffmpeg_zip: Path | None = None,
    proxy: str | None = None,
    skip_pyinstaller: bool = False,
) -> Path:
    dist_root = output_dir.resolve()
    bundle_dir = dist_root / "SongForge"
    _check_destination(bundle_dir)

    if not skip_pyinstaller:
        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(dist_root),
            "--workpath",
            str(ROOT / "build" / "pyinstaller"),
            str(SPEC),
        ]
        print(f"[packaging] Running: {' '.join(cmd)}", flush=True)
        subprocess.run(cmd, cwd=str(ROOT), check=True)

    if not (bundle_dir / "SongForge.exe").is_file():
        raise RuntimeError(f"未生成 {bundle_dir / 'SongForge.exe'}")
    if not (bundle_dir / "SongForgeWorker.exe").is_file():
        raise RuntimeError(f"未生成 {bundle_dir / 'SongForgeWorker.exe'}")

    # Guard against PATH DLL pollution (e.g. stale OpenSSL 3.0 from MySQL/Anaconda)
    base_dlls = Path(sys.base_prefix) / "DLLs"
    internal = bundle_dir / "_internal"
    for dll_name in ("libssl-3-x64.dll", "libcrypto-3-x64.dll"):
        expected = base_dlls / dll_name
        bundled = internal / dll_name
        if expected.is_file() and (
            not bundled.is_file() or bundled.stat().st_size != expected.stat().st_size
        ):
            shutil.copy2(expected, bundled)
            print(f"[packaging] Replaced stale {dll_name} with CPython base DLL", flush=True)

    # Install static LGPL FFmpeg into Runtime/ffmpeg/bin
    archive = (
        ffmpeg_zip.resolve()
        if ffmpeg_zip is not None
        else _download_ffmpeg_lgpl(FFMPEG_CACHE, proxy=proxy)
    )
    install_lgpl_ffmpeg(archive, bundle_dir / "Runtime" / "ffmpeg" / "bin")

    # Initialize clean portable folders & copy documentation + license texts
    PortableWorkspace(bundle_dir).ensure_directories()
    for doc_name in ("README.md", "THIRD_PARTY_LICENSES.md"):
        src = ROOT / doc_name
        if src.is_file():
            shutil.copy2(src, bundle_dir / doc_name)
    install_third_party_licenses(bundle_dir)

    check_model_distribution(bundle_dir)
    check_license_distribution(bundle_dir)
    total_bytes = sum(p.stat().st_size for p in bundle_dir.rglob("*") if p.is_file())
    print(
        f"[packaging] Portable directory ready: {bundle_dir} "
        f"({total_bytes / (1024 * 1024):.1f} MiB)",
        flush=True,
    )
    return bundle_dir


def main() -> int:
    parser = argparse.ArgumentParser(description="Build SongForge Windows x64 portable directory")
    parser.add_argument("--dist", type=Path, default=ROOT / "dist")
    parser.add_argument("--ffmpeg-zip", type=Path, default=None)
    parser.add_argument("--proxy", type=str, default=None)
    parser.add_argument("--skip-pyinstaller", action="store_true")
    parser.add_argument("--download-ffmpeg-only", action="store_true")
    args = parser.parse_args()
    if args.download_ffmpeg_only:
        path = _download_ffmpeg_lgpl(FFMPEG_CACHE, proxy=args.proxy)
        print(f"[packaging] Cached LGPL FFmpeg zip: {path} ({path.stat().st_size} B)")
        return 0
    build_portable(
        output_dir=args.dist,
        ffmpeg_zip=args.ffmpeg_zip,
        proxy=args.proxy,
        skip_pyinstaller=args.skip_pyinstaller,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
