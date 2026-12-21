#!/usr/bin/env python3
"""Testes do instalador e do desinstalador, isolados: nada toca o registro, os atalhos, o token
nem as pastas reais. Só Windows.

Uso: python test/test_installer.py
"""
import subprocess
import sys
import tempfile
import time
import types
from pathlib import Path

if sys.platform != "win32":
    print("instalador: só Windows, testes pulados")
    sys.exit(0)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "installer"))
sys.path.insert(0, str(ROOT))
import setup_rift_remote as S  # noqa: E402

ok = fail = 0


def check(name, cond):
    global ok, fail
    print(("  OK    " if cond else "  FALHA ") + name, flush=True)
    ok += bool(cond)
    fail += not cond


VERSION = S.info()["version"]
tmp = Path(tempfile.mkdtemp(prefix="rr-test-"))

print("-- instalar numa pasta temporária (sem registro e sem atalhos)")
payload = tmp / "payload.exe"
payload.write_bytes(b"MZ teste")
calls = {}
S.register = lambda target, ver: calls.setdefault("register", (target, ver))
S.make_shortcuts = lambda target, desktop: calls.setdefault("shortcuts", (target, desktop))
t = S.install(payload, tmp / "Rift Remote", desktop=True, shortcuts=True)
check("copia o app para a pasta", t.exists() and t.read_bytes() == payload.read_bytes())
check("registra com a versão do app", calls.get("register") == (t, VERSION))
check("cria atalhos (Menu Iniciar + Área de Trabalho)", calls.get("shortcuts") == (t, True))
check("sem arquivo temporário sobrando", not (t.parent / (S.EXE + ".novo")).exists())
check("reinstala por cima", S.install(payload, tmp / "Rift Remote", False, False).exists())
check("textos do aviso e do pós-instalação", "conta e risco" in S.text("aviso.txt") and S.text("depois.txt"))
check("texto sem linhas em branco duplicadas", "\n\n\n" not in S.text("aviso.txt") and "\r" not in S.text("aviso.txt"))
check("comando de atalho escapa aspas", S.ps_quote("a'b") == "'a''b'")

print("-- atualização pelo botão do app (--update PID)")
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1.5)"])
t0 = time.monotonic()
check("espera o app antigo fechar", S.wait_pid(child.pid, timeout=20) and time.monotonic() - t0 >= 0.5)
check("processo que já fechou não trava", S.wait_pid(child.pid, timeout=5))
opened = []
S.run_app = lambda target: opened.append(target)
upd_dir = tmp / "atualizar"
upd_dir.mkdir()
(upd_dir / S.EXE).write_bytes(b"MZ versao antiga")
rc = S.update(types.SimpleNamespace(update=child.pid, dir=str(upd_dir), payload=str(payload), no_shortcuts=False))
check("instala por cima na mesma pasta", rc == 0 and (upd_dir / S.EXE).read_bytes() == payload.read_bytes())
check("abre a versão nova", opened == [upd_dir / S.EXE])
calls.pop("register", None)
fails = iter([PermissionError(), PermissionError()])
real_install = S.install


def flaky_install(*a):
    e = next(fails, None)
    if e:
        raise e
    return real_install(*a)


real_sleep = time.sleep
S.install, time.sleep = flaky_install, (lambda s: None)
opened.clear()
try:
    rc = S.update(types.SimpleNamespace(update=child.pid, dir=str(upd_dir), payload=str(payload), no_shortcuts=True))
finally:
    S.install, time.sleep = real_install, real_sleep
check("tenta de novo enquanto o .exe antigo está preso", rc == 0 and opened == [upd_dir / S.EXE])
child.wait()

print("-- janela do instalador (abre, confere e fecha sem clicar)")
try:
    import tkinter as tk
    tk.Tk().destroy()
    have_tk = True
except Exception as e:  # sem área de trabalho (alguns runners de CI)
    print("   tkinter indisponível, pulando a janela:", e)
    have_tk = False
if have_tk:
    for old in (None, "0.0.1", VERSION):
        S.installed_version = lambda o=old: o
        seen = {}

        def fake_mainloop(self):
            self.update()
            h = self.winfo_height()
            vis, texts = [], []

            def walk(w):
                for c in w.winfo_children():
                    kind = type(c).__name__
                    if kind in ("Button", "Checkbutton"):
                        bottom = c.winfo_rooty() - self.winfo_rooty() + c.winfo_height()
                        vis.append((c.cget("text"), bool(c.winfo_ismapped()) and bottom <= h))
                    walk(c)
            walk(self)
            seen["vis"] = vis
            self.destroy()

        tk.Tk.mainloop = fake_mainloop
        S.gui(types.SimpleNamespace(payload=None, dir=str(tmp / "nao-instalar"), no_shortcuts=True))
        exp = "Instalar" if not old else ("Atualizar" if old != VERSION else "Reinstalar")
        check(f"botão '{exp}' (instalada: {old})", exp in [x for x, _ in seen.get("vis", [])])
        check("botões e opções cabem na janela", len(seen.get("vis", [])) == 4 and all(v for _, v in seen["vis"]))
    check("nada instalado só por abrir a janela", not (tmp / "nao-instalar").exists())

print("-- desinstalar (registro, atalhos, token e pastas falsos)")
import rift_remote as R  # noqa: E402

inst = tmp / "inst" / "Rift Remote"
inst.mkdir(parents=True)
(inst / "RiftRemote.exe").write_text("x")
data = tmp / "data"
(data / "webview").mkdir(parents=True)
(data / "rift_remote.log").write_text("l")
tok, legacy = tmp / ".rift_remote_token", tmp / ".league_companion_token"
tok.write_text("t")
legacy.write_text("t")
other = tmp / "outro.txt"
other.write_text("não apagar")
R.APP_DIR, R.DEFAULT_TOKEN_FILE, R.LEGACY_TOKEN_FILE = data, tok, legacy
R.ask = lambda *a: True
R.tell = lambda *a: None
R.port_free = lambda *a: True
deleted = []


class Key:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


sys.modules["winreg"] = types.SimpleNamespace(
    HKEY_CURRENT_USER=1, OpenKey=lambda *a: Key(), QueryValueEx=lambda k, n: (str(inst), 1),
    DeleteKey=lambda h, k: deleted.append(k))
cmds = []
real_popen = subprocess.Popen
R.subprocess.run = lambda c, **k: cmds.append(c)
R.subprocess.Popen = lambda c, **k: (cmds.append(c), real_popen(c))[1]  # o rmdir roda só na pasta temporária
R.sys.frozen = True
R.sys.executable = str(inst / "RiftRemote.exe")
R.uninstall(types.SimpleNamespace(silent=True, host="127.0.0.1", port=18999, token_file=str(tok)))
for _ in range(20):
    if not inst.exists():
        break
    time.sleep(1)
ps = " ".join(cmds[0]) if cmds else ""
check("atalhos do Menu Iniciar e da Área de Trabalho removidos", "Programs" in ps and "Desktop" in ps)
check("removido de Apps instalados", deleted == [R.UNINSTALL_KEY])
check("dados do app apagados", not data.exists())
check("token do pareamento apagado (atual e antigo)", not tok.exists() and not legacy.exists())
check("pasta do programa apagada", not inst.exists())
check("não apaga outros arquivos", other.exists())

print("-- desinstalar de uma pasta com outros arquivos (instalado com --dir)")
inst2 = tmp / "minha pasta"
inst2.mkdir()
(inst2 / "RiftRemote.exe").write_text("x")
mine = inst2 / "meu-arquivo.txt"
mine.write_text("não apagar")
sys.modules["winreg"].QueryValueEx = lambda k, n: (str(inst2), 1)
R.sys.executable = str(inst2 / "RiftRemote.exe")
R.uninstall(types.SimpleNamespace(silent=True, host="127.0.0.1", port=18999, token_file=str(tok)))
for _ in range(20):
    if not (inst2 / "RiftRemote.exe").exists():
        break
    time.sleep(1)
time.sleep(2)  # dá tempo ao cmd de tentar o rmdir
check("apaga o RiftRemote.exe", not (inst2 / "RiftRemote.exe").exists())
check("não apaga os outros arquivos da pasta", mine.exists() and inst2.exists())

print(f"\n== Instalador: {ok} ok, {fail} falha(s)")
sys.exit(1 if fail else 0)
