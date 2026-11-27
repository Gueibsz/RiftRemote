#!/usr/bin/env python3
"""Empacota o Rift Remote num executável único com PyInstaller.

Uso: pip install -r requirements.txt pyinstaller && python build_exe.py
Saída: dist/RiftRemote.exe (Windows) ou dist/RiftRemote (macOS/Linux)
"""
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import rift_remote as lc  # noqa: E402


def write_ico(path, size=256):
    """ICO com um PNG embutido (formato aceito desde o Windows Vista)."""
    png = lc.make_icon_png(size)
    header = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 6 + 16)
    path.write_bytes(header + entry + png)


def main():
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    ico = build / "rift_remote.ico"
    write_ico(ico)
    extra = []
    apk = ROOT / "dist" / lc.APK_NAME
    if apk.exists():  # o PC entrega o APK para o celular baixar (página "Baixar app Android")
        extra += ["--add-data", f"{apk}{';' if sys.platform == 'win32' else ':'}."]
    else:
        print("aviso: dist/rift-remote.apk não existe; o .exe sai sem o app Android (rode android/build_apk.py)")
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile", "--windowed", "--clean", "--noconfirm",  # janela própria, sem console
        "--name", "RiftRemote",
        "--icon", str(ico),
        "--hidden-import", "qrcode",
        "--hidden-import", "qrcode.image.svg",
        "--collect-all", "webview",
        *extra,
        *sys.argv[1:],  # opções extras do PyInstaller, ex.: --distpath outra_pasta
        str(ROOT / "rift_remote.py"),
    ]
    print(" ".join(cmd))
    return subprocess.call(cmd, cwd=ROOT)


if __name__ == "__main__":
    sys.exit(main())
