#!/usr/bin/env python3
"""Instalador do Rift Remote para Windows (vira dist/RiftRemote-Setup-<versão>.exe via build_installer.py).

- Instala só para o usuário atual, sem pedir administrador, em %LOCALAPPDATA%\\Programs\\Rift Remote.
- Cria atalho no Menu Iniciar (e, se marcado, na Área de Trabalho) e registra em "Apps instalados".
- A desinstalação é feita pelo próprio RiftRemote.exe --uninstall (ver rift_remote.py).

Opções (para testes/automação): --silent  --dir PASTA  --no-shortcuts  --payload RiftRemote.exe
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import winreg
from pathlib import Path

APP = "Rift Remote"
EXE = "RiftRemote.exe"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\RiftRemote"
DEFAULT_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Programs" / APP
HERE = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
NO_WINDOW = 0x08000000


def info():
    f = HERE / "build_info.json"
    if f.exists():
        return json.loads(f.read_text(encoding="utf-8"))
    src = (Path(__file__).resolve().parent.parent / "rift_remote.py").read_text(encoding="utf-8")
    return {"version": re.search(r'^VERSION = "([^"]+)"', src, re.M).group(1)}


def text(name):
    for base in (HERE, Path(__file__).resolve().parent):
        f = base / name
        if f.exists():
            return re.sub(r"\r+\n?", "\n", f.read_bytes().decode("utf-8-sig"))  # aceita \n, \r\n e \r\r\n
    return ""


def installed_version():
    """Versão já instalada (de "Apps instalados"), ou None."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            return winreg.QueryValueEx(k, "DisplayVersion")[0]
    except OSError:
        return None


def ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def make_shortcuts(target, desktop):
    """Atalhos via WScript.Shell (sem dependências). A Área de Trabalho pode estar no OneDrive."""
    lines = ["$w = New-Object -ComObject WScript.Shell",
             "$progs = [Environment]::GetFolderPath('Programs')",
             "$desk = [Environment]::GetFolderPath('Desktop')"]
    places = ["$progs"] + (["$desk"] if desktop else [])
    for place in places:
        lines.append(f"$s = $w.CreateShortcut((Join-Path {place} {ps_quote(APP + '.lnk')}))")
        lines.append(f"$s.TargetPath = {ps_quote(target)}; $s.WorkingDirectory = {ps_quote(target.parent)}")
        lines.append(f"$s.Description = 'Controle remoto do League of Legends'; $s.IconLocation = {ps_quote(str(target) + ',0')}; $s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(lines)],
                   check=True, creationflags=NO_WINDOW, capture_output=True)


def register(target, version):
    size_kb = target.stat().st_size // 1024
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, val in (("DisplayName", APP), ("DisplayVersion", version), ("Publisher", APP),
                          ("DisplayIcon", f"{target},0"), ("InstallLocation", str(target.parent)),
                          ("UninstallString", f'"{target}" --uninstall'),
                          ("QuietUninstallString", f'"{target}" --uninstall --silent')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, val)
        for name, val in (("NoModify", 1), ("NoRepair", 1), ("EstimatedSize", size_kb)):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, val)


def install(payload, folder, desktop=True, shortcuts=True):
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / EXE
    tmp = folder / (EXE + ".novo")
    shutil.copyfile(payload, tmp)
    try:
        os.replace(tmp, target)  # falha se o Rift Remote estiver aberto
    except PermissionError:
        tmp.unlink(missing_ok=True)
        raise
    ver = info()["version"]
    register(target, ver)
    if shortcuts:
        make_shortcuts(target, desktop)
    return target


def wait_pid(pid, timeout=60):
    """Espera o processo do Rift Remote antigo terminar. True se terminou (ou já não existia)."""
    import ctypes

    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not h:
        return True
    try:
        return k32.WaitForSingleObject(h, int(timeout * 1000)) == 0
    finally:
        k32.CloseHandle(h)


def desktop_dir():
    """Área de Trabalho do usuário (pode estar no OneDrive)."""
    import ctypes

    buf = ctypes.create_unicode_buffer(1024)
    if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf) == 0 and buf.value:  # CSIDL_DESKTOPDIRECTORY
        return Path(buf.value)
    return None


def alert(msg):
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, msg, APP, 0x10)


def run_app(target):
    # PYINSTALLER_RESET_ENVIRONMENT: o app (também PyInstaller) não herda a pasta temporária do instalador.
    subprocess.Popen([str(target)], cwd=str(target.parent), close_fds=True,
                     env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))


def update(args, retries=40):
    """Atualização pedida pelo botão do próprio app: espera ele fechar, instala por cima na mesma pasta
    (mantendo o atalho da Área de Trabalho só se ele já existia) e abre a versão nova."""
    folder = Path(args.dir) if args.dir else DEFAULT_DIR
    wait_pid(args.update)
    desk = desktop_dir()
    desktop = bool(desk and (desk / f"{APP}.lnk").exists())
    target = None
    for i in range(retries):  # o Windows pode levar alguns segundos para soltar o .exe antigo
        try:
            target = install(payload_path(args.payload), folder, desktop, not args.no_shortcuts)
            break
        except PermissionError:
            time.sleep(0.5)
        except Exception as e:  # sem console: o erro aparece numa caixa
            alert(f"Não foi possível atualizar o Rift Remote:\n{e}")
            return 1
    if target is None:
        alert("Não consegui atualizar: o Rift Remote ainda está aberto. Feche-o e rode o instalador de novo.")
        return 1
    try:
        run_app(target)
    except OSError as e:
        alert(f"Rift Remote atualizado, mas não consegui abri-lo:\n{e}")
    return 0


def payload_path(arg):
    p = Path(arg) if arg else HERE / EXE
    if not p.exists():
        raise SystemExit(f"arquivo do app não encontrado: {p}")
    return p


def gui(args):
    import tkinter as tk
    from tkinter import messagebox

    ver = info()["version"]
    old = installed_version()
    bg, card, fg, mut, gold = "#0b1220", "#131c30", "#e8eefc", "#8d9bbd", "#c8aa6e"
    try:  # texto nítido em telas com escala do Windows (125%, 150%...)
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    root = tk.Tk()
    root.title(f"Instalar {APP} {ver}")
    root.configure(bg=bg)
    # Tamanho em pixels acompanha a escala da tela; nunca maior que a tela.
    scale = max(1.0, root.winfo_fpixels("1i") / 96)
    w = min(int(600 * scale), root.winfo_screenwidth() - 40)
    h = min(int(700 * scale), root.winfo_screenheight() - 80)
    root.geometry(f"{w}x{h}+{(root.winfo_screenwidth() - w) // 2}+{max(0, (root.winfo_screenheight() - h) // 3)}")
    root.minsize(int(460 * scale), int(480 * scale))
    try:
        root.iconbitmap(str(HERE / "rift_remote.ico"))
    except Exception:
        pass

    if old and old != ver:
        status = f"Versão instalada: {old}  →  nova: {ver}"
    elif old:
        status = f"Versão {ver} já instalada · reinstalar"
    else:
        status = f"Versão {ver} · instala só para você, sem pedir administrador"
    tk.Label(root, text="RIFT REMOTE", bg=bg, fg=gold, font=("Segoe UI", 16, "bold")).pack(anchor="w", padx=20, pady=(16, 0))
    sub = tk.Label(root, text=status, bg=bg, fg=mut, font=("Segoe UI", 10))
    sub.pack(anchor="w", padx=20)

    # Botões e opções são posicionados primeiro, embaixo: assim nunca ficam cortados; o texto ocupa o resto.
    btns = tk.Frame(root, bg=bg)
    btns.pack(side="bottom", fill="x", padx=20, pady=(8, 16))
    opts = tk.Frame(root, bg=bg)
    opts.pack(side="bottom", fill="x", padx=20)

    frame = tk.Frame(root, bg=card, highlightthickness=1, highlightbackground="#24304d")
    frame.pack(fill="both", expand=True, padx=20, pady=12)
    body = tk.Text(frame, wrap="word", bg=card, fg=fg, relief="flat", font=("Segoe UI", 10),
                   padx=12, pady=10, insertbackground=fg, highlightthickness=0)
    scroll = tk.Scrollbar(frame, command=body.yview)
    body.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    body.pack(fill="both", expand=True)

    def show(t):
        body.configure(state="normal")
        body.delete("1.0", "end")
        body.insert("1.0", t)
        body.configure(state="disabled")

    show(text("aviso.txt"))

    v_desk, v_open = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
    for var, label in ((v_desk, "Criar atalho na Área de Trabalho"), (v_open, "Abrir o Rift Remote ao terminar")):
        tk.Checkbutton(opts, text=label, variable=var, bg=bg, fg=fg, selectcolor=card, activebackground=bg,
                       activeforeground=fg, font=("Segoe UI", 10)).pack(anchor="w")

    label = "Instalar" if not old else ("Atualizar" if old != ver else "Reinstalar")
    folder = Path(args.dir) if args.dir else DEFAULT_DIR

    def done():
        if v_open.get():
            run_app(folder / EXE)
        root.destroy()

    def do_install():
        b_ok.configure(state="disabled", text="Instalando…")
        root.update()
        try:
            install(payload_path(args.payload), folder, v_desk.get(), not args.no_shortcuts)
        except PermissionError:
            messagebox.showerror(APP, "O Rift Remote está aberto. Feche a janela dele e clique em Instalar de novo.")
            b_ok.configure(state="normal", text=label)
            return
        except Exception as e:
            messagebox.showerror(APP, f"Não foi possível instalar:\n{e}")
            b_ok.configure(state="normal", text=label)
            return
        opts.pack_forget()
        sub.configure(text=f"Versão {ver} instalada em {folder}")
        show(text("depois.txt"))
        b_ok.configure(state="normal", text="Concluir", command=done)
        b_no.pack_forget()

    b_ok = tk.Button(btns, text=label, command=do_install, bg=gold, fg="#1a1405",
                     activebackground=gold, relief="flat", font=("Segoe UI", 11, "bold"), padx=24, pady=6)
    b_no = tk.Button(btns, text="Cancelar", command=root.destroy, bg="#1c2744", fg=fg, activebackground="#1c2744",
                     activeforeground=fg, relief="flat", font=("Segoe UI", 11), padx=18, pady=6)
    b_ok.pack(side="right")
    b_no.pack(side="right", padx=8)
    root.mainloop()


def main():
    ap = argparse.ArgumentParser(description=f"Instalador do {APP}")
    ap.add_argument("--silent", action="store_true", help="instala sem janela")
    ap.add_argument("--dir", help="pasta de instalação (padrão: %%LOCALAPPDATA%%\\Programs\\Rift Remote)")
    ap.add_argument("--no-shortcuts", action="store_true", help="não cria atalhos")
    ap.add_argument("--no-desktop", action="store_true", help="sem atalho na Área de Trabalho")
    ap.add_argument("--payload", help=argparse.SUPPRESS)
    ap.add_argument("--update", type=int, metavar="PID", help=argparse.SUPPRESS)  # botão "Atualizar" do app
    args = ap.parse_args()
    if args.update:
        sys.exit(update(args))
    if args.silent:
        t = install(payload_path(args.payload), Path(args.dir) if args.dir else DEFAULT_DIR,
                    not args.no_desktop, not args.no_shortcuts)
        print("instalado:", t)
        return
    gui(args)


if __name__ == "__main__":
    main()
