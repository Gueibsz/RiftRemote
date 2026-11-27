#!/usr/bin/env python3
"""Gera o instalador do Rift Remote para Windows: dist/RiftRemote-Setup-<versão>.exe

Uso: python build_installer.py      (gere antes o app com build_exe.py)

O instalador é um único .exe (PyInstaller) que leva o RiftRemote.exe dentro, mostra o aviso,
instala para o usuário atual sem pedir administrador e cria os atalhos. Nada é baixado.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main():
    if sys.platform != "win32":
        sys.exit("o instalador é só para Windows")
    exe = ROOT / "dist" / "RiftRemote.exe"
    if not exe.exists():
        sys.exit("dist/RiftRemote.exe não existe: rode antes python build_exe.py")
    ver = re.search(r'^VERSION = "([^"]+)"', (ROOT / "rift_remote.py").read_text(encoding="utf-8"), re.M).group(1)
    work = ROOT / "build" / "installer"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    (work / "build_info.json").write_text(json.dumps({"version": ver}), encoding="utf-8")
    ico = ROOT / "build" / "rift_remote.ico"
    if not ico.exists():
        sys.path.insert(0, str(ROOT))
        import build_exe
        build_exe.write_ico(ico)
    sep = ";"
    name = f"RiftRemote-Setup-{ver}"
    cmd = [
        sys.executable, "-m", "PyInstaller", "--onefile", "--windowed", "--clean", "--noconfirm",
        "--name", name, "--icon", str(ico),
        "--distpath", str(ROOT / "dist"), "--workpath", str(work / "work"), "--specpath", str(work),
        "--add-data", f"{exe}{sep}.",
        "--add-data", f"{work / 'build_info.json'}{sep}.",
        "--add-data", f"{ROOT / 'installer' / 'aviso.txt'}{sep}.",
        "--add-data", f"{ROOT / 'installer' / 'depois.txt'}{sep}.",
        "--add-data", f"{ico}{sep}.",
        str(ROOT / "installer" / "setup_rift_remote.py"),
    ]
    print(" ".join(cmd))
    subprocess.check_call(cmd, cwd=ROOT)
    out = ROOT / "dist" / f"{name}.exe"
    print(f"\ninstalador pronto: {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
