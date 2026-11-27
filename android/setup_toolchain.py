#!/usr/bin/env python3
"""Baixa as ferramentas para compilar o APK, sem instalar nada no sistema.

Tudo vai para %LOCALAPPDATA%\\RiftRemoteBuild (ou ~/.rift_remote_build fora do Windows):
  - JDK 17 (Eclipse Temurin, api.adoptium.net)
  - Android SDK command-line tools (dl.google.com) + platform 35 + build-tools 35
  - Gradle 8.9 (services.gradle.org)

Ao rodar, você aceita as licenças do Temurin (GPLv2 + Classpath Exception) e do Android SDK.
Uso: python android/setup_toolchain.py
"""
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

WIN = sys.platform == "win32"
BASE = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "RiftRemoteBuild" if WIN else Path.home() / ".rift_remote_build"
JDK_URL = "https://api.adoptium.net/v3/binary/latest/17/ga/{os}/x64/jdk/hotspot/normal/eclipse"
CMDLINE_URL = "https://dl.google.com/android/repository/commandlinetools-{os}-11076708_latest.zip"
GRADLE_VERSION = "8.9"
GRADLE_URL = f"https://services.gradle.org/distributions/gradle-{GRADLE_VERSION}-bin.zip"
SDK_PACKAGES = ["platform-tools", "platforms;android-35", "build-tools;35.0.0"]


def log(*a):
    print("[toolchain]", *a, flush=True)


def download(url, dest):
    if dest.exists() and dest.stat().st_size > 0:
        return dest
    log("baixando", url)
    tmp = dest.with_suffix(".part")
    req = urllib.request.Request(url, headers={"User-Agent": "rift-remote-build"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    tmp.replace(dest)
    log("ok", dest.name, f"{dest.stat().st_size // (1 << 20)} MB")
    return dest


def extract(zip_path, target):
    log("extraindo", zip_path.name)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(target)


def ensure_jdk():
    jdk_root = BASE / "jdk"
    found = next(jdk_root.glob("*/bin/java*"), None) if jdk_root.exists() else None
    if not found:
        osname = "windows" if WIN else ("mac" if sys.platform == "darwin" else "linux")
        if not WIN:
            raise SystemExit("Fora do Windows instale um JDK 17 e defina JAVA_HOME.")
        z = download(JDK_URL.format(os=osname), BASE / "downloads" / "jdk17.zip")
        extract(z, jdk_root)
        found = next(jdk_root.glob("*/bin/java*"))
    return found.parent.parent


def ensure_gradle():
    home = BASE / f"gradle-{GRADLE_VERSION}"
    if not home.exists():
        z = download(GRADLE_URL, BASE / "downloads" / f"gradle-{GRADLE_VERSION}.zip")
        extract(z, BASE)
    return home


def ensure_sdk(java_home):
    sdk = BASE / "android-sdk"
    latest = sdk / "cmdline-tools" / "latest"
    if not latest.exists():
        z = download(CMDLINE_URL.format(os="win" if WIN else "linux"), BASE / "downloads" / "cmdline-tools.zip")
        tmp = BASE / "cmdline-tmp"
        extract(z, tmp)
        latest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(tmp / "cmdline-tools"), str(latest))
        shutil.rmtree(tmp, ignore_errors=True)
    sdkmanager = latest / "bin" / ("sdkmanager.bat" if WIN else "sdkmanager")
    env = dict(os.environ, JAVA_HOME=str(java_home))
    missing = [p for p in SDK_PACKAGES if not (sdk / p.replace(";", os.sep)).exists()]
    if missing:
        log("aceitando licenças do Android SDK")
        subprocess.run([str(sdkmanager), f"--sdk_root={sdk}", "--licenses"], input="y\n" * 30,
                       text=True, env=env, capture_output=True, check=False)
        log("instalando", ", ".join(missing))
        r = subprocess.run([str(sdkmanager), f"--sdk_root={sdk}", *missing], input="y\n" * 30,
                           text=True, env=env, capture_output=True)
        if r.returncode != 0:
            print(r.stdout[-2000:], r.stderr[-2000:])
            raise SystemExit("sdkmanager falhou")
    return sdk


def main():
    BASE.mkdir(parents=True, exist_ok=True)
    (BASE / "downloads").mkdir(exist_ok=True)
    java_home = ensure_jdk()
    log("JDK:", java_home)
    gradle = ensure_gradle()
    log("Gradle:", gradle)
    sdk = ensure_sdk(java_home)
    log("SDK:", sdk)
    env = {"JAVA_HOME": str(java_home), "ANDROID_HOME": str(sdk), "GRADLE_HOME": str(gradle)}
    (BASE / "env.json").write_text(json.dumps(env, indent=2), encoding="utf-8")
    log("pronto:", BASE / "env.json")


if __name__ == "__main__":
    main()
