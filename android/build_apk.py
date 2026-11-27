#!/usr/bin/env python3
"""Gera o APK do Rift Remote e copia para dist/rift-remote.apk.

Antes, uma vez: python android/setup_toolchain.py   (baixa JDK 17, Android SDK e Gradle)
Uso:            python android/build_apk.py

Na primeira vez cria uma chave de assinatura em android/keystore/. Guarde essa pasta:
sem ela, versões novas do APK não instalam por cima da antiga (precisaria desinstalar).
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
import rift_remote  # noqa: E402
from setup_toolchain import BASE  # noqa: E402

WIN = sys.platform == "win32"
ICON_SIZES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}


def load_env():
    f = BASE / "env.json"
    if not f.exists():
        raise SystemExit("Rode antes: python android/setup_toolchain.py")
    env = json.loads(f.read_text(encoding="utf-8"))
    out = dict(os.environ, **env)
    out["PATH"] = str(Path(env["JAVA_HOME"]) / "bin") + os.pathsep + out.get("PATH", "")
    # O Java 17 no Windows cria um socket AF_UNIX na pasta temporária. Em algumas máquinas isso
    # falha dentro de AppData ("Unable to establish loopback connection"), então usamos uma pasta
    # do próprio projeto.
    tmp = HERE / ".tmp"
    tmp.mkdir(exist_ok=True)
    opt = f'"-Djdk.net.unixdomain.tmpdir={tmp.as_posix()}" "-Djava.io.tmpdir={tmp.as_posix()}"'
    out["JAVA_TOOL_OPTIONS"] = (out.get("JAVA_TOOL_OPTIONS", "") + " " + opt).strip()
    out["GRADLE_OPTS"] = (out.get("GRADLE_OPTS", "") + " " + opt).strip()
    return env, out


def write_icons():
    res = HERE / "app" / "src" / "main" / "res"
    for density, size in ICON_SIZES.items():
        d = res / f"mipmap-{density}"
        d.mkdir(parents=True, exist_ok=True)
        (d / "ic_launcher.png").write_bytes(rift_remote.make_icon_png(size))


def ensure_keystore(env_vars):
    ks_dir = HERE / "keystore"
    props = ks_dir / "keystore.properties"
    if props.exists():
        return
    ks_dir.mkdir(exist_ok=True)
    pw = secrets.token_urlsafe(18)
    keytool = Path(env_vars["JAVA_HOME"]) / "bin" / ("keytool.exe" if WIN else "keytool")
    subprocess.run([
        str(keytool), "-genkeypair", "-keystore", str(ks_dir / "release.jks"), "-storetype", "PKCS12",
        "-alias", "riftremote", "-keyalg", "RSA", "-keysize", "2048", "-validity", "10000",
        "-storepass", pw, "-keypass", pw, "-dname", "CN=Rift Remote, O=Rift Remote, C=BR",
    ], check=True, capture_output=True)
    props.write_text(
        f"storeFile=release.jks\nstorePassword={pw}\nkeyAlias=riftremote\nkeyPassword={pw}\n", encoding="utf-8")
    print("chave de assinatura criada em", ks_dir, "(guarde esta pasta)")


def main():
    env_vars, env = load_env()
    sdk = Path(env_vars["ANDROID_HOME"]).as_posix()
    (HERE / "local.properties").write_text(f"sdk.dir={sdk}\n", encoding="utf-8")
    write_icons()
    ensure_keystore(env_vars)
    gradle = Path(env_vars["GRADLE_HOME"]) / "bin" / ("gradle.bat" if WIN else "gradle")
    cmd = [str(gradle), "-p", str(HERE), "--console=plain", "assembleRelease", *sys.argv[1:]]
    print(" ".join(cmd), flush=True)
    r = subprocess.run(cmd, env=env)
    if r.returncode != 0:
        raise SystemExit(r.returncode)
    apk = HERE / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk"
    out = ROOT / "dist" / rift_remote.APK_NAME
    out.parent.mkdir(exist_ok=True)
    shutil.copyfile(apk, out)
    print(f"APK pronto: {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
