#!/usr/bin/env python3
"""
Rift Remote - controle remoto local do League of Legends (celular e PC).

Como funciona
  [Cliente do LoL] --API local (LCU)--> [este programa no PC] --HTTP/WebSocket--> [navegador]

Tudo roda na sua rede. Nada passa por servidor de terceiros (exceto o push opcional via ntfy.sh).

Uso
  pip install -r requirements.txt     # aiohttp (+ qrcode opcional)
  python rift_remote.py
  -> abra o link que aparecer no terminal (no celular: mesma rede Wi-Fi, ou via Tailscale).

Opções
  --port 8787          porta HTTP do app
  --host 0.0.0.0       interface de escuta (use 127.0.0.1 com Tailscale Serve)
  --lockfile CAMINHO   lockfile do cliente (também: variável LOL_LOCKFILE)
  --auto-accept        começa com "Aceitar automaticamente" ligado
  --ntfy-topic TOPICO  push via ntfy.sh (funciona com a tela bloqueada)
  --new-token          gera um novo token (invalida links antigos)
  --token-file ARQ     onde guardar o token (padrão ~/.rift_remote_token)

Aviso: a API local do cliente (LCU) não é documentada nem garantida pela Riot. Use por sua conta
e risco. Este programa não automatiza gameplay nem escolhe campeão sozinho: só repassa os comandos
que você tocou na tela.
"""
import argparse
import asyncio
import base64
import collections
import hashlib
import hmac
import json
import traceback
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import time
import unicodedata
import urllib.request
import webbrowser
import zlib
from pathlib import Path
from urllib.parse import quote, urlparse

import aiohttp
from aiohttp import web

VERSION = "2.4.2"
LOCKFILE_CANDIDATES = [
    r"C:\Riot Games\League of Legends\lockfile",
    r"D:\Riot Games\League of Legends\lockfile",
    "/Applications/League of Legends.app/Contents/LoL/lockfile",
]
RELEVANT_URIS = (
    "/lol-gameflow/v1/gameflow-phase",
    "/lol-gameflow/v1/session",
    "/lol-matchmaking/v1/ready-check",
    "/lol-matchmaking/v1/search",
    "/lol-champ-select/v1/session",
    "/lol-lobby/v2/lobby",
    "/lol-lobby/v2/received-invitations",
    "/lol-perks/v1/currentpage",
)
DEFAULT_TOKEN_FILE = Path.home() / ".rift_remote_token"
BRAVERY_ID = -3  # Arena: "Bravura" (o jogo sorteia o campeão)
LEGACY_TOKEN_FILE = Path.home() / ".league_companion_token"  # nome antigo do app
DISCOVERY_PORT = 8788  # UDP: o app Android procura o PC na rede local
DISCOVERY_MAGIC = b"RIFTREMOTE?"
APK_NAME = "rift-remote.apk"
APP_SCHEME = "riftremote"  # link riftremote://pair?u=... abre o app Android (ver AndroidManifest.xml)
APP_UA = "RiftRemoteApp"   # marca que o app Android põe no User-Agent da página
# RIFT_REMOTE_DATA: pasta de dados alternativa (usada nos testes do instalador)
APP_DIR = Path(os.environ.get("RIFT_REMOTE_DATA") or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "RiftRemote")
PROC_SCAN_INTERVAL = 10.0  # segundos entre buscas pelo processo LeagueClientUx
PUSH_TIMEOUT = 3.0  # segundos para entregar o estado a um celular antes de desistir dele
HELLO_RE = re.compile(r"[A-Za-z0-9_-]{16,128}")  # nonce do desafio do app Android (/api/hello)

# Modos (gameMode do cliente). O app se adapta pelo que a sessão informa; estes nomes só são
# usados quando o cliente não manda o nome da fila.
MODE_NAMES = {"CLASSIC": "Summoner's Rift", "ARAM": "ARAM", "KIWI": "ARAM: Desordem", "CHERRY": "Arena",
              "JADE": "Rift Clássico", "PRACTICETOOL": "Modo de Treino", "SWIFTPLAY": "Jogo Dinâmico", "URF": "URF", "NEXUSBLITZ": "Blitz do Nexus"}
NO_RUNES_MODES = {"CHERRY", "TFT", "STRAWBERRY"}  # modos sem página de runas
PRIVATE_KEYS = {"fromSummonerName", "gameName", "tagLine", "puuid", "summonerId", "obfuscatedPuuid", "obfuscatedSummonerId",
                "summonerName", "displayName", "internalName", "playerId", "accountId", "nameVisibilityType"}
POSITIONS = ("TOP", "JUNGLE", "MIDDLE", "BOTTOM", "UTILITY", "FILL", "UNSELECTED")


CLASSIC_ID_BASE = 60000  # Rift Clássico: versões clássicas têm id próprio (60000 + id) e alias "Jade_..."


def is_classic_champ(c):
    """c: item do champion-summary ou id. True para a versão do Rift Clássico."""
    if isinstance(c, dict):
        return str(c.get("alias") or "").startswith("Jade_") or (c.get("id") or 0) >= CLASSIC_ID_BASE
    return isinstance(c, int) and c >= CLASSIC_ID_BASE


def classify_mode(game_mode, session=None):
    gm = (game_mode or "").upper()
    if gm == "CHERRY":
        return "arena"
    if gm == "KIWI":
        return "mayhem"
    if gm == "ARAM":
        return "aram"
    if gm == "JADE":
        return "classicrift"
    if gm == "SWIFTPLAY":
        return "swiftplay"
    if gm == "CLASSIC":
        if session is None:
            return "classic"
        bans = any(isinstance(a, dict) and a.get("type") == "ban"
                   for grp in (session.get("actions") or []) for a in (grp or []))
        return "draft" if bans else "blind"
    return "other"


RECENT_LOG = collections.deque(maxlen=60)  # últimas linhas do log, anexadas aos relatórios de erro


def log(*a):
    line = " ".join(str(x) for x in (time.strftime("%H:%M:%S"),) + a)
    RECENT_LOG.append(line.replace(str(Path.home()), "~"))  # sem o nome do usuário do Windows
    print(line, flush=True)


def scrub(o):
    """Tira nomes, ids de jogadores e chat de um JSON do cliente."""
    if isinstance(o, dict):
        return {k: ("***" if k in PRIVATE_KEYS else scrub(v)) for k, v in o.items() if k != "chatDetails"}
    if isinstance(o, list):
        return [scrub(v) for v in o]
    return o


def safe_err(e):
    """Descreve um erro sem vazar cabeçalhos (a senha da LCU vai no Authorization)."""
    if isinstance(e, aiohttp.ClientResponseError):
        return f"{type(e).__name__} (HTTP {e.status})"
    text = repr(e)
    text = re.sub(r"(?i)(Basic|Bearer)\s+[A-Za-z0-9+/=._\-]+", r"\1 ***", text)
    return re.sub(r"(?i)(remote-auth-token=|riot:)[^\s'\"&]+", r"\1***", text)


def ascii_only(s):
    """Headers HTTP do ntfy precisam ser ASCII: remove acentos e o resto."""
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")


# ----------------------------------------------------------------------------
# Descoberta do cliente (lockfile ou argumentos do processo)
# ----------------------------------------------------------------------------
def parse_lockfile(path):
    try:
        parts = Path(path).read_text(encoding="utf-8", errors="replace").strip().split(":")
        if len(parts) >= 5:
            _, _, port, pw, proto = parts[:5]
            if proto not in ("http", "https"):
                return None
            return {"port": int(port), "password": pw, "protocol": proto, "source": "lockfile"}
    except (OSError, ValueError):
        pass
    return None


def parse_process_args(text):
    port = re.search(r"--app-port=(\d+)", text or "")
    tok = re.search(r"--remote-auth-token=([\w\-]+)", text or "")
    if port and tok:
        return {"port": int(port.group(1)), "password": tok.group(1), "protocol": "https", "source": "processo"}
    return None


def lockfile_near(exe_path):
    """Procura o lockfile subindo a partir da pasta do executável do cliente (LoL instalado
    em outro lugar). No macOS o executável fica dentro do pacote .app, alguns níveis abaixo."""
    try:
        p = Path(exe_path).parent
    except (TypeError, ValueError):
        return None
    for _ in range(6):
        info = parse_lockfile(p / "lockfile")
        if info:
            info["source"] = "processo (lockfile)"
            return info
        if p.parent == p:
            break
        p = p.parent
    return None


def scan_process():
    """Acha o LeagueClientUx em execução. Clientes antigos passam --app-port e
    --remote-auth-token na linha de comando; nos atuais usamos o lockfile da pasta do processo."""
    procs = []  # (caminho do executável, linha de comando)
    try:
        import psutil  # opcional, mais rápido

        for p in psutil.process_iter(["name", "exe", "cmdline"]):
            if (p.info.get("name") or "").lower().startswith("leagueclientux"):
                procs.append((p.info.get("exe") or "", " ".join(p.info.get("cmdline") or [])))
    except ImportError:
        try:
            if sys.platform == "win32":
                cmd = [
                    "powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" "
                    "| ForEach-Object { $_.ExecutablePath + '|||' + $_.CommandLine }",
                ]
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, creationflags=flags).stdout
                for line in out.splitlines():
                    if "|||" in line:
                        exe, _, args = line.partition("|||")
                        procs.append((exe.strip(), args))
            else:
                out = subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True, timeout=10).stdout
                for line in out.splitlines():
                    if "LeagueClientUx" in line:
                        m = re.match(r"(.*?LeagueClientUx)", line)
                        procs.append((m.group(1) if m else "", line))
        except (OSError, subprocess.SubprocessError):
            return None
    except Exception:
        return None
    for exe, args in procs:
        info = parse_process_args(args) or (lockfile_near(exe) if exe else None)
        if info:
            return info
    return None


# ----------------------------------------------------------------------------
# Cliente da API local do LoL (LCU)
# ----------------------------------------------------------------------------
class LCU:
    def __init__(self):
        self.base = None
        self.http = None
        self.info = None
        self.ws_http = None
        self.auth = {}
        self.on_refused = None  # chamado quando o cliente recusa um comando (diagnóstico automático)

    async def open(self, info):
        await self.close()
        self.info = info
        # Sempre 127.0.0.1: é só para este host que o certificado auto-assinado é ignorado.
        self.base = f"{info['protocol']}://127.0.0.1:{info['port']}"
        cred = base64.b64encode(f"riot:{info['password']}".encode()).decode()
        self.auth = {"Authorization": "Basic " + cred}
        self.http = aiohttp.ClientSession(
            headers={**self.auth, "Accept": "application/json"},
            connector=aiohttp.TCPConnector(ssl=False),
            timeout=aiohttp.ClientTimeout(total=8),
        )

    async def close(self):
        for s in (self.http, self.ws_http):
            if s:
                await s.close()
        self.http = self.ws_http = None

    async def raw(self, method, path, body=None):
        if not self.http:
            raise ConnectionError("LoL fechado")
        kw = {} if body is None else {"json": body}
        async with self.http.request(method, self.base + path, **kw) as r:
            return r.status, await r.read()

    async def call(self, method, path, body=None):
        status, data = await self.raw(method, path, body)
        if method != "GET" and status >= 300:  # comando recusado pelo cliente: fica no log para diagnóstico
            text = data[:400].decode("utf-8", "replace")
            log("o cliente recusou", method, path.split("?")[0], "->", status, text[:160])
            if self.on_refused:
                self.on_refused(method, path.split("?")[0], status, body, text)
        try:
            parsed = json.loads(data) if data else None
        except ValueError:
            parsed = None
        return status, parsed

    async def get(self, path):
        status, data = await self.call("GET", path)
        return data if status < 400 else None

    async def ws_connect(self):
        # Sessão separada: o cliente do LoL responde 404 se o upgrade para WebSocket vier numa
        # conexão keep-alive já usada por requisições REST.
        scheme = "wss" if self.info["protocol"] == "https" else "ws"
        if self.ws_http:
            await self.ws_http.close()
        self.ws_http = aiohttp.ClientSession(headers=self.auth, connector=aiohttp.TCPConnector(ssl=False))
        return await self.ws_http.ws_connect(f"{scheme}://127.0.0.1:{self.info['port']}/", heartbeat=20)


# ----------------------------------------------------------------------------
# Lógica do app
# ----------------------------------------------------------------------------
class Companion:
    def __init__(self, args):
        self.args = args
        self.lcu = LCU()
        self.auto_accept = bool(args.auto_accept)
        self.state = {"connected": False, "phase": "None", "autoAccept": self.auto_accept}
        self._last_json = ""
        self.clients = set()
        self.champs = None
        self._ban_fallback_logged = False
        self.icons = {}
        self._refresh_task = None
        self._refresh_again = False
        self._rc_handled = False
        self._notified = set()
        self._last_proc_scan = 0.0
        self.notify_session = None
        self.capture = bool(getattr(args, "capture", False))
        self.last_raw = {}        # última sessão do lobby/seleção (para o relatório de erro)
        self._err_last = {}       # anti-repetição dos relatórios
        self._tasks = set()
        self.lcu.on_refused = lambda m, path, st, body, text: self.report_error(
            "recusado", {"request": f"{m} {path}", "status": st, "body": body, "answer": text}, key=f"{m} {path} {st}")
        self.capture_dir = Path(getattr(args, "capture_dir", None) or APP_DIR / "captures")
        self.session = None    # sessão bruta da seleção de campeões (para validar comandos)
        self.lobby_raw = None  # lobby bruto (slots do Jogo Dinâmico)
        self.spells = None     # summoner-spells.json
        self.queues = {}       # filas por id
        self.perk_data = None  # estilos e runas (cache)
        self.assets = {}       # imagens do cliente (cache)
        self.names = {}        # summonerId -> nome (só para convites recebidos)
        self.app_logins = 0    # entradas do app Android com o token (pareamento detectado pela janela do PC)
        self.updating = False  # atualização em andamento (botão "Atualizar" da janela do PC)

    # ---- estado --------------------------------------------------------
    def dump(self):
        # "page": versão da página; se o PC foi atualizado, o celular recarrega sozinho a página nova.
        return json.dumps(dict(self.state, page=PAGE_ID), sort_keys=True)

    async def push(self, new_state):
        new_state["autoAccept"] = self.auto_accept
        dumped = json.dumps(new_state, sort_keys=True)
        if dumped == self._last_json:
            return
        self._last_json = dumped
        self.state = new_state
        # Em paralelo e com prazo: um celular com a conexão morta (Wi-Fi caiu) não pode segurar a
        # atualização dos outros nem atrasar a próxima (ex.: partida encontrada / aceitar automaticamente).
        clients = list(self.clients)
        results = await asyncio.gather(*(asyncio.wait_for(ws.send_str(dumped), PUSH_TIMEOUT) for ws in clients),
                                       return_exceptions=True)
        for ws, res in zip(clients, results):
            if isinstance(res, BaseException):
                self.clients.discard(ws)
                t = asyncio.create_task(ws.close())
                self._tasks.add(t)
                t.add_done_callback(self._tasks.discard)

    async def push_offline(self):
        await self.push({"connected": False, "phase": "None"})

    def schedule_refresh(self):
        """Debounce: vários eventos em ~50 ms viram uma única atualização."""
        if self._refresh_task and not self._refresh_task.done():
            self._refresh_again = True
            return
        self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def _refresh_loop(self):
        while True:
            self._refresh_again = False
            await asyncio.sleep(0.05)
            try:
                await self.refresh()
            except Exception as e:
                log("erro ao atualizar estado:", safe_err(e))
            if not self._refresh_again:
                return

    async def refresh(self):
        lcu = self.lcu
        phase = await lcu.get("/lol-gameflow/v1/gameflow-phase") or "None"
        if not isinstance(phase, str):
            phase = "None"
        st = {"connected": True, "phase": phase, "readyCheck": None, "champSelect": None, "search": None,
              "lobby": None, "capture": self.capture, "invites": await self.summarize_invites(),
              "postGame": phase in ("WaitingForStats", "PreEndOfGame", "EndOfGame")}

        if phase == "Lobby":
            st["lobby"] = await self.summarize_lobby()

        if phase == "Matchmaking":
            s = await lcu.get("/lol-matchmaking/v1/search")
            if isinstance(s, dict):
                st["search"] = {
                    "timeInQueue": round(float(s.get("timeInQueue") or 0)),
                    "estimated": round(float(s.get("estimatedQueueTime") or 0)),
                }

        if phase == "ReadyCheck":
            rc = await lcu.get("/lol-matchmaking/v1/ready-check")
            if isinstance(rc, dict):
                st["readyCheck"] = {
                    "state": rc.get("state"),
                    "response": rc.get("playerResponse"),
                    "timer": rc.get("timer"),
                }
                if (
                    self.auto_accept
                    and not self._rc_handled
                    and rc.get("state") == "InProgress"
                    and rc.get("playerResponse") == "None"
                ):
                    self._rc_handled = True
                    await lcu.call("POST", "/lol-matchmaking/v1/ready-check/accept")
                    st["readyCheck"]["response"] = "Accepted"
                    log("partida aceita automaticamente")
            await self.notify_once("ready", "Partida encontrada!", "Abra o Rift Remote para aceitar.")
        else:
            self._rc_handled = False
            self._notified.discard("ready")

        if phase == "ChampSelect":
            st["champSelect"] = await self.summarize_champ_select()
        else:
            self._notified = {k for k in self._notified if not k.startswith("turn:")}
            self.session = None

        await self.push(st)

    async def summarize_invites(self):
        """Convites para grupo recebidos e ainda pendentes (quem convidou e para qual fila)."""
        inv = await self.lcu.get("/lol-lobby/v2/received-invitations")
        out = []
        for i in inv if isinstance(inv, list) else []:
            if not isinstance(i, dict) or i.get("state") != "Pending" or not i.get("invitationId"):
                continue
            sid = i.get("fromSummonerId")
            name = i.get("fromSummonerName") or ""
            if not name and sid:
                if sid not in self.names:
                    who = await self.lcu.get(f"/lol-summoner/v1/summoners/{int(sid)}")
                    who = who if isinstance(who, dict) else {}
                    self.names[sid] = who.get("gameName") or who.get("displayName") or ""
                name = self.names[sid]
            qid = ((i.get("gameConfig") or {}).get("queueId")) or 0
            q = await self.queue_by_id(qid) if qid else None
            gm = ((i.get("gameConfig") or {}).get("gameMode") or "").upper()
            out.append({"id": str(i["invitationId"]), "from": name or "Um amigo",
                        "queue": (q or {}).get("description") or (q or {}).get("name") or MODE_NAMES.get(gm, "")})
            # O push do ntfy passa por um tópico público: vai sem o nome de quem convidou.
            await self.notify_once(f"invite:{i['invitationId']}", "Convite para jogar",
                                   "Você recebeu um convite" + (f" ({out[-1]['queue']})" if out[-1]["queue"] else ""))
        return out

    # ---- modo de jogo ----------------------------------------------------
    async def queue_info(self):
        """Fila atual (id, modo, mapa e nome no idioma do cliente) a partir da sessão do gameflow."""
        g = await self.lcu.get("/lol-gameflow/v1/session")
        g = g if isinstance(g, dict) else {}
        q = (g.get("gameData") or {}).get("queue") or {}
        m = g.get("map") or {}
        gm = (q.get("gameMode") or m.get("gameMode") or "").upper()
        return {
            "queueId": q.get("id") or 0,
            "gameMode": gm,
            "mapId": q.get("mapId") or m.get("id") or 0,
            "name": q.get("description") or q.get("name") or q.get("shortName") or MODE_NAMES.get(gm, gm.title()),
            "showPositionSelector": bool(q.get("showPositionSelector")),
        }

    async def spell_options(self, game_mode):
        if self.spells is None:
            data = await self.lcu.get("/lol-game-data/assets/v1/summoner-spells.json")
            self.spells = data if isinstance(data, list) else []
        return [
            {"id": s["id"], "name": s.get("name") or str(s["id"]), "icon": s.get("iconPath") or ""}
            for s in self.spells
            if isinstance(s, dict) and isinstance(s.get("id"), int) and game_mode in (s.get("gameModes") or [])
        ]

    async def queue_by_id(self, qid):
        if not qid:
            return None
        if qid not in self.queues:
            q = await self.lcu.get(f"/lol-game-queues/v1/queues/{qid}")
            self.queues[qid] = q if isinstance(q, dict) else {}
        return self.queues[qid]

    async def summarize_lobby(self):
        lob = await self.lcu.get("/lol-lobby/v2/lobby")
        if not isinstance(lob, dict):
            return None
        cfg = lob.get("gameConfig") or {}
        me = lob.get("localMember") or {}
        gm = (cfg.get("gameMode") or "").upper()
        q = await self.queue_by_id(cfg.get("queueId")) or {}
        out = {
            "queueId": cfg.get("queueId") or 0,
            "gameMode": gm,
            "kind": classify_mode(gm),
            "name": q.get("description") or q.get("name") or MODE_NAMES.get(gm, gm.title()),
            "custom": bool(cfg.get("isCustom")),
            "isLeader": bool(me.get("isLeader")),
            "showPositions": bool(cfg.get("showPositionSelector") or q.get("showPositionSelector")),
            "positions": {
                "first": me.get("firstPositionPreference") or "UNSELECTED",
                "second": me.get("secondPositionPreference") or "UNSELECTED",
            },
            "quickPlay": bool(q.get("showQuickPlaySlotSelection") or gm == "SWIFTPLAY"),
            "slots": [
                {"championId": s.get("championId") or 0, "position": s.get("positionPreference") or "UNSELECTED",
                 "skinId": s.get("skinId") or 0, "spell1": s.get("spell1") or 0, "spell2": s.get("spell2") or 0}
                for s in (me.get("playerSlots") or []) if isinstance(s, dict)
            ],
        }
        self.lobby_raw = lob
        self.last_raw["lobby"] = (lob, out)
        if self.capture:
            await self.save_capture("lobby", lob, out, {"gameMode": gm, "queueId": out["queueId"]})
        return out

    async def summarize_champ_select(self):
        sess = await self.lcu.get("/lol-champ-select/v1/session")
        if not isinstance(sess, dict):
            return None
        self.session = sess
        mode = await self.queue_info()
        gm = mode["gameMode"]
        me = sess.get("localPlayerCellId")
        flat = [a for grp in (sess.get("actions") or []) for a in (grp or []) if isinstance(a, dict)]
        mine = next(
            (a for a in flat
             if a.get("actorCellId") == me and a.get("isInProgress") and not a.get("completed")),
            None,
        )
        my_pick = next((a for a in flat if a.get("actorCellId") == me and a.get("type") == "pick"
                        and not a.get("completed")), None)
        timer = sess.get("timer") or {}
        me_p = next((p for p in (sess.get("myTeam") or []) if p.get("cellId") == me), None) or {}

        # Bans: usa o que o cliente informa. Se vier vazio, monta a partir das ações concluídas.
        # Bans inimigos só aparecem depois que a fase de bans terminou (como no próprio cliente).
        bans = sess.get("bans") or {}
        ban_actions = [a for a in flat if a.get("type") == "ban"]
        ally_bans = bans.get("myTeamBans") or [
            a.get("championId") for a in ban_actions
            if a.get("isAllyAction") and a.get("completed") and a.get("championId")
        ]
        bans_over = ban_actions and all(a.get("completed") for a in ban_actions)
        enemy_bans = bans.get("theirTeamBans") or ([
            a.get("championId") for a in ban_actions
            if not a.get("isAllyAction") and a.get("completed") and a.get("championId")
        ] if bans_over else [])

        # Fase de planejamento (escolha alternada): dá para declarar a intenção antes da sua vez.
        planning = timer.get("phase") == "PLANNING" and my_pick is not None and not mine
        subset = bool(sess.get("allowSubsetChampionPicks"))
        spells = await self.spell_options(gm)
        swaps = []
        for kind, key in (("trade", "trades"), ("pickOrder", "pickOrderSwaps"), ("position", "positionSwaps")):
            for s in sess.get(key) or []:
                if isinstance(s, dict) and s.get("state") in ("AVAILABLE", "SENT", "RECEIVED", "BUSY"):
                    swaps.append({"kind": kind, "id": s.get("id"), "cell": s.get("cellId"), "state": s.get("state")})

        pick_order = []
        for a in flat:
            c = a.get("actorCellId")
            if a.get("type") == "pick" and a.get("isAllyAction") and isinstance(c, int) and c not in pick_order:
                pick_order.append(c)
        picks = [a for a in flat if a.get("type") == "pick"]
        first_pick = None
        if picks and {bool(a.get("isAllyAction")) for a in picks} == {True, False}:
            first_pick = bool(picks[0].get("isAllyAction"))  # True: meu time abre; False: meu time fecha
        team_cells = [p.get("cellId") for p in (sess.get("myTeam") or [])]
        if sorted(pick_order) != sorted(team_cells):
            pick_order = sorted(c for c in team_cells if isinstance(c, int))

        out = {
            "subPhase": timer.get("phase"),
            "timeLeft": max(0.0, (timer.get("adjustedTimeLeftInPhase") or 0) / 1000),
            "infinite": bool(timer.get("isInfinite")),
            "mode": dict(mode, kind=classify_mode(gm, sess)),
            "myTeam": [
                {
                    "cell": p.get("cellId"),
                    "championId": p.get("championId") or 0,
                    "intent": p.get("championPickIntent") or 0,
                    "pos": (p.get("assignedPosition") or "").lower(),
                    "me": p.get("cellId") == me,
                    "spell1": p.get("spell1Id") or 0,
                    "spell2": p.get("spell2Id") or 0,
                }
                for p in (sess.get("myTeam") or [])
            ],
            # Só o campeão já mostrado pelo cliente (nada de intenção/hover do time inimigo).
            "theirTeam": [p.get("championId") or 0 for p in (sess.get("theirTeam") or [])],
            "bans": {"mine": [c for c in ally_bans if c], "theirs": [c for c in enemy_bans if c],
                     "enabled": bool(ban_actions) or bool(bans.get("numBans"))},
            "me": {
                "championId": me_p.get("championId") or 0,
                # campeão marcado (ainda não confirmado), para mostrar runas/feitiços antes de travar
                "hover": (my_pick.get("championId") or 0) if my_pick else (me_p.get("championPickIntent") or 0),
                "skinId": me_p.get("selectedSkinId") or 0,
                "spell1": me_p.get("spell1Id") or 0,
                "spell2": me_p.get("spell2Id") or 0,
                "pos": (me_p.get("assignedPosition") or "").lower(),
            },
            "mine": None,
            "intent": {"actionId": my_pick["id"], "championId": my_pick.get("championId") or 0} if planning else None,
            "available": [],
            "subset": False,
            "bravery": False,
            "bench": [
                {"championId": b.get("championId"), "priority": bool(b.get("isPriority"))}
                for b in (sess.get("benchChampions") or []) if isinstance(b, dict) and b.get("championId")
            ] if sess.get("benchEnabled") else None,
            "reroll": {"allowed": bool(sess.get("allowRerolling")), "remaining": int(sess.get("rerollsRemaining") or 0)},
            "swaps": swaps,
            "pickOrder": pick_order,
            "firstPick": first_pick,
            "spellOptions": spells if len(spells) > 2 else [],
            "skins": bool(sess.get("allowSkinSelection")) and bool(me_p.get("championId")),
            "runes": gm not in NO_RUNES_MODES,
            "runePage": None,
        }
        if out["runes"]:
            page = await self.lcu.get("/lol-perks/v1/currentpage")
            if isinstance(page, dict):
                ids = page.get("selectedPerkIds") or []
                out["runePage"] = {"id": page.get("id"), "name": page.get("name") or "",
                                   "keystone": ids[0] if ids else 0, "editable": bool(page.get("isEditable"))}
        if mine or planning:
            kind = mine.get("type") if mine else "pick"
            if mine:
                out["mine"] = {"id": mine["id"], "type": kind, "championId": mine.get("championId") or 0}
            ids = None
            if kind == "pick" and subset:
                # ARAM: Desordem e afins: o jogo sorteia poucos campeões para você escolher.
                ids = await self.lcu.get("/lol-lobby-team-builder/champ-select/v1/subset-champion-list")
                ids = [i.get("championId") if isinstance(i, dict) else i for i in (ids or [])]
                out["subset"] = bool(ids)
            if not ids:
                ep = "bannable" if kind == "ban" else "pickable"
                ids = await self.lcu.get(f"/lol-champ-select/v1/{ep}-champion-ids")
            avail = [i for i in (ids or []) if isinstance(i, int) and i > 0]
            if kind == "ban" and not avail:
                # Alguns clientes não respondem a lista de banimento: dá para banir qualquer campeão
                # que ainda não foi banido nem escolhido (o cliente confirma ou recusa ao travar).
                taken = {a.get("championId") for a in flat if a.get("completed")}
                avail = [c["id"] for c in await self.load_champs() if c["id"] not in taken]
                if avail and not self._ban_fallback_logged:
                    self._ban_fallback_logged = True
                    log("lista de banimento vazia no cliente; usando todos os campeões")
                    self.report_error("lista-de-ban-vazia", {"answer": ids})
            # Rift Clássico usa só as versões clássicas; os outros modos, só as normais.
            classic_mode = out["mode"]["kind"] == "classicrift"
            classic = {c["id"] for c in await self.load_champs() if c["classic"]}
            only = [i for i in avail if (i in classic or is_classic_champ(i)) == classic_mode]
            if only or not classic_mode:
                avail = only
            out["available"] = sorted(avail)
            # Arena: "Bravura" (campeão aleatório escolhido pelo próprio jogo) é o id especial -3.
            out["bravery"] = bool(mine) and kind == "pick" and out["mode"]["kind"] == "arena" and not out["subset"]
            if mine:
                await self.notify_once(
                    f"turn:{mine['id']}",
                    "Sua vez!",
                    "Hora de banir." if kind == "ban" else "Hora de escolher o campeão.",
                )
        self.last_raw["champSelect"] = (sess, out)
        if self.capture:
            await self.save_capture(f"champselect-{sess.get('gameId') or 0}", sess, out, mode)
        return out

    def report_error(self, kind, detail, key=None):
        """Diagnóstico automático: quando algo dá errado, grava no PC (sem nomes de jogadores) o que
        aconteceu, a sessão do lobby/seleção daquele momento e o log recente. Nada sai do PC."""
        key = f"{kind}:{key or ''}"
        now = time.monotonic()
        if now - self._err_last.get(key, -1e9) < 60:  # o mesmo erro repetido vira um arquivo só
            return
        self._err_last[key] = now
        phase = self.state.get("phase")
        data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "version": VERSION, "kind": kind,
                "detail": scrub(detail), "phase": phase,
                "mode": (self.state.get("champSelect") or {}).get("mode") or self.state.get("lobby"),
                "log": list(RECENT_LOG)}
        for name, (raw, summary) in self.last_raw.items():
            if (name == "champSelect") == (phase == "ChampSelect"):
                data[name] = {"raw": scrub(raw), "summary": scrub(summary)}
        path = self.capture_dir / f"erro-{time.strftime('%Y%m%d-%H%M%S')}-{re.sub(r'[^a-z-]', '', kind)}.json"

        def write():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
            old = sorted(path.parent.glob("erro-*.json"))
            for f in old[:-30]:  # guarda só os 30 mais recentes
                f.unlink(missing_ok=True)

        async def run():
            try:
                await asyncio.to_thread(write)
                log("relatório de erro gravado:", path.name)
            except OSError as e:
                log("falha ao gravar relatório de erro:", safe_err(e))

        try:
            t = asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            return
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def save_capture(self, name, raw, summary, mode=None):
        """Gravação completa (só por --capture, para desenvolvimento): sessão sem nomes/ids de jogadores."""
        data = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "version": VERSION, "mode": mode,
                "raw": scrub(raw), "summary": summary}
        gm = re.sub(r"[^A-Za-z0-9_-]", "", str((mode or {}).get("gameMode") or "x"))
        path = self.capture_dir / f"{gm}-{name}.json"

        def write():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")

        try:
            await asyncio.to_thread(write)
        except OSError as e:
            log("falha ao gravar captura:", safe_err(e))

    async def load_perks(self):
        """Árvores de runas (estilos, fileiras) e nomes/ícones das runas, do próprio cliente."""
        if self.perk_data is None:
            styles = await self.lcu.get("/lol-perks/v1/styles")
            perks = await self.lcu.get("/lol-perks/v1/perks")
            if not isinstance(styles, list) or not isinstance(perks, list):
                return {"styles": [], "perks": {}}
            self.perk_data = {
                "styles": [
                    {"id": st["id"], "name": st.get("name") or "", "icon": st.get("iconPath") or "",
                     "allowedSubStyles": [x for x in st.get("allowedSubStyles") or [] if isinstance(x, int)],
                     "defaultSubStyle": st.get("defaultSubStyle") or 0,
                     "slots": [{"type": sl.get("type") or "", "perks": [x for x in sl.get("perks") or []
                                                                        if isinstance(x, int)]}
                               for sl in st.get("slots") or [] if isinstance(sl, dict)]}
                    for st in styles if isinstance(st, dict) and isinstance(st.get("id"), int)
                ],
                "perks": {
                    str(pk["id"]): {"name": pk.get("name") or "", "icon": pk.get("iconPath") or "",
                                    "desc": re.sub(r"<[^>]+>", "", pk.get("shortDesc") or "")[:300]}
                    for pk in perks if isinstance(pk, dict) and isinstance(pk.get("id"), int)
                },
            }
        return self.perk_data

    async def load_champs(self):
        if self.champs is None:
            data = await self.lcu.get("/lol-game-data/assets/v1/champion-summary.json")
            if isinstance(data, list):
                self.champs = [
                    {"id": c["id"], "name": c.get("name") or str(c["id"]), "classic": is_classic_champ(c)}
                    for c in data if isinstance(c, dict) and isinstance(c.get("id"), int) and c["id"] > 0
                ]
        return self.champs or []

    async def icon(self, cid):
        if cid not in self.icons:
            status, data = await self.lcu.raw("GET", f"/lol-game-data/assets/v1/champion-icons/{cid}.png")
            if status != 200 or not data:
                return None
            self.icons[cid] = data
        return self.icons[cid]

    # ---- push externo (ntfy.sh) -----------------------------------------
    async def notify_once(self, key, title, msg):
        if key in self._notified:
            return
        self._notified.add(key)
        if not self.args.ntfy_topic:
            return
        t = asyncio.create_task(self._send_ntfy(title, msg))
        self._tasks.add(t)  # sem referência, o Python pode descartar a tarefa antes de terminar
        t.add_done_callback(self._tasks.discard)

    async def _send_ntfy(self, title, msg):
        try:
            if not self.notify_session:
                self.notify_session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6))
            async with self.notify_session.post(
                f"https://ntfy.sh/{self.args.ntfy_topic}",
                data=msg.encode("utf-8"),
                headers={"Title": ascii_only(title), "Priority": "high", "Tags": "video_game"},
            ) as r:
                if r.status >= 300:
                    log("ntfy respondeu", r.status)
        except Exception as e:
            log("falha ao enviar push:", safe_err(e))

    # ---- conexão com o cliente ------------------------------------------
    async def candidates(self):
        out = []
        # Caminho explícito (--lockfile ou LOL_LOCKFILE) = usa só ele, sem cair em outro cliente.
        explicit = self.args.lockfile or os.environ.get("LOL_LOCKFILE")
        paths = [explicit] if explicit else LOCKFILE_CANDIDATES
        for p in paths:
            info = parse_lockfile(p)
            if info and info not in out:
                out.append(info)
        if explicit:
            return out
        now = time.monotonic()
        if now - self._last_proc_scan >= PROC_SCAN_INTERVAL:
            self._last_proc_scan = now
            info = await asyncio.to_thread(scan_process)
            if info and all((i["port"], i["password"]) != (info["port"], info["password"]) for i in out):
                out.append(info)
        return out

    async def connect_any(self):
        for info in await self.candidates():
            await self.lcu.open(info)
            try:
                await self.lcu.raw("GET", "/lol-gameflow/v1/gameflow-phase")
                return info
            except Exception:
                await self.lcu.close()
        return None

    async def lcu_loop(self):
        while True:
            try:
                info = await self.connect_any()
                if not info:
                    await self.push_offline()
                    await asyncio.sleep(3)
                    continue
                log(f"conectado ao cliente do LoL (porta {info['port']}, via {info['source']})")
                self.champs = None
                self._ban_fallback_logged = False
                self.spells = None
                self.queues = {}
                self.perk_data = None
                self._notified.clear()
                self._rc_handled = False
                ws = await self.lcu.ws_connect()
                await ws.send_str('[5, "OnJsonApiEvent"]')
                await self.refresh()
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT or not msg.data:
                        continue
                    try:
                        payload = json.loads(msg.data)
                        uri = payload[2].get("uri", "")
                    except (ValueError, IndexError, KeyError, AttributeError, TypeError):
                        continue
                    if isinstance(uri, str) and uri.startswith(RELEVANT_URIS):
                        self.schedule_refresh()
                log("cliente do LoL desconectou")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log("conexão com o cliente perdida:", safe_err(e))
            finally:
                await self.lcu.close()
            await self.push_offline()
            await asyncio.sleep(3)


# ----------------------------------------------------------------------------
# Token e ícones
# ----------------------------------------------------------------------------
def load_token(path, new=False):
    path = Path(path)
    if not new:
        sources = [path]
        if path == DEFAULT_TOKEN_FILE and not path.exists():
            sources.append(LEGACY_TOKEN_FILE)  # mantém o link de quem usava o nome antigo
        for src in sources:
            try:
                t = src.read_text(encoding="utf-8").strip()
                if len(t) >= 16:
                    if src != path:
                        save_token(path, t)
                    return t
            except OSError:
                pass
    t = secrets.token_urlsafe(24)
    save_token(path, t)
    return t


def save_token(path, t):
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(t)
        os.chmod(str(path), 0o600)
    except OSError as e:
        log("aviso: não consegui gravar o token:", repr(e))


def pc_id(token):
    """Identificador público do PC: deixa o celular reconhecer o mesmo PC sem expor o token."""
    return hashlib.sha256(("rift-remote:" + token).encode()).hexdigest()[:16]


def pc_proof(token, nonce):
    """Resposta ao desafio do app Android: prova que este PC conhece o token sem enviá-lo.
    O celular só manda o token a um endereço que respondeu certo (o id do PC é público e
    qualquer aparelho da rede poderia se passar pelo PC na descoberta UDP)."""
    return hmac.new(token.encode(), ("rift-remote-hello:" + nonce).encode(), hashlib.sha256).hexdigest()


def app_pair_url(pair_url):
    """Link do QR de pareamento do app Android: a câmera do celular abre o app, que pareia sozinho."""
    return APP_SCHEME + "://pair?u=" + quote(pair_url, safe="")


# ----------------------------------------------------------------------------
# Atualização (botão na janela do PC): só procura quando você clica.
# ----------------------------------------------------------------------------
UPDATE_REPO = "Gueibsz/RiftRemote"
# RIFT_REMOTE_UPDATE_API: outra fonte do "último release" (usada nos testes, com o mock)
UPDATE_API = os.environ.get("RIFT_REMOTE_UPDATE_API") or f"https://api.github.com/repos/{UPDATE_REPO}/releases/latest"
UPDATE_DL_PREFIX = f"https://github.com/{UPDATE_REPO}/releases/download/"
UPDATE_HEADERS = {"User-Agent": "rift-remote-updater", "Accept": "application/vnd.github+json"}
UPDATE_MAX_BYTES = 300 * 1024 * 1024


def version_tuple(v):
    """'v2.4.2' ou '2.4.2' -> (2, 4, 2); qualquer outra coisa -> None."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def pick_release(rel):
    """Do JSON do release do GitHub: versão e os links do instalador e do .sha256 dele (ou None)."""
    if not isinstance(rel, dict) or rel.get("draft") or rel.get("prerelease"):
        return None
    ver = version_tuple(rel.get("tag_name"))
    if not ver:
        return None
    v = ".".join(map(str, ver))
    name = f"RiftRemote-Setup-{v}.exe"
    assets = {a.get("name"): a for a in rel.get("assets") or [] if isinstance(a, dict)}
    exe, sha = assets.get(name) or {}, assets.get(name + ".sha256") or {}
    return {"version": v, "name": name, "exe": exe.get("browser_download_url") or "",
            "sha": sha.get("browser_download_url") or ""}


def installed_dir():
    """Pasta do .exe em execução, se for a registrada pelo instalador (só nela dá para atualizar sozinho)."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            loc = Path(winreg.QueryValueEx(k, "InstallLocation")[0]).resolve()
    except OSError:
        return None
    here = Path(sys.executable).resolve().parent
    return here if here == loc and (here / "RiftRemote.exe").exists() else None


async def fetch_release():
    """Último release publicado. Devolve (release, erro)."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=UPDATE_HEADERS) as s:
            async with s.get(UPDATE_API) as r:
                if r.status != 200:
                    return None, f"o GitHub respondeu {r.status}"
                rel = pick_release(await r.json(content_type=None))
                return (rel, None) if rel else (None, "o último release não tem o instalador")
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        log("falha ao procurar atualização:", safe_err(e))
        return None, "sem conexão com o GitHub"


async def download_update(rel, folder):
    """Baixa o instalador do release e confere o SHA-256 publicado junto. Devolve o caminho do arquivo.
    Erro (ValueError, OSError, aiohttp) se o download falhar ou o SHA-256 não conferir."""
    folder = Path(folder)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=900, sock_read=60),
                                     headers=UPDATE_HEADERS) as s:
        async with s.get(rel["sha"]) as r:
            r.raise_for_status()
            text = (await r.content.read(4096)).decode("ascii", "replace")
        m = re.match(r"\s*([0-9a-fA-F]{64})\b", text)
        if not m:
            raise ValueError("o arquivo .sha256 do release é inválido")
        expected = m.group(1).lower()
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob("RiftRemote-Setup-*"):  # sobras de atualizações anteriores
            old.unlink(missing_ok=True)
        part, final = folder / (rel["name"] + ".part"), folder / rel["name"]
        h, size = hashlib.sha256(), 0
        try:
            async with s.get(rel["exe"]) as r:
                r.raise_for_status()
                with open(part, "wb") as f:
                    async for chunk in r.content.iter_chunked(1 << 16):
                        size += len(chunk)
                        if size > UPDATE_MAX_BYTES:
                            raise ValueError("o instalador baixado é grande demais")
                        h.update(chunk)
                        f.write(chunk)
            if h.hexdigest() != expected:
                raise ValueError("o SHA-256 do instalador baixado não confere")
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    os.replace(part, final)
    return final


def find_apk():
    """APK do app Android: embutido no .exe ou gerado pelo build do projeto."""
    here = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    root = Path(__file__).resolve().parent
    for p in (here / APK_NAME, root / "dist" / APK_NAME,
              root / "android" / "app" / "build" / "outputs" / "apk" / "release" / "app-release.apk"):
        if p.is_file():
            return p
    return None


class Discovery(asyncio.DatagramProtocol):
    """Responde ao 'RIFTREMOTE?' enviado em broadcast pelo app Android com a porta HTTP e o id do PC.
    Não revela o token: o celular só se conecta se já tiver pareado lendo o QR code."""

    def __init__(self, info):
        self.reply = json.dumps(info).encode()
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if data.strip() == DISCOVERY_MAGIC and self.transport:
            self.transport.sendto(self.reply, addr)


def make_icon_png(size):
    """Gera o ícone do PWA (fundo escuro, anel e losango dourados) sem dependências."""
    bg, gold = (11, 18, 32), (200, 170, 110)
    c = (size - 1) / 2
    r_out, r_in, dia = size * 0.36, size * 0.29, size * 0.16
    rows = []
    for y in range(size):
        row = bytearray(b"\x00")
        dy = y - c
        for x in range(size):
            dx = x - c
            d = (dx * dx + dy * dy) ** 0.5
            col = gold if (r_in <= d <= r_out or abs(dx) + abs(dy) <= dia) else bg
            row += bytes(col)
        rows.append(bytes(row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"".join(rows), 9))
        + chunk(b"IEND", b"")
    )


def qr_svg(text):
    """QR code em SVG (precisa do pacote qrcode; sem ele devolve None)."""
    try:
        import qrcode
        import qrcode.image.svg

        svg = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, border=2).to_string(encoding="unicode")
        svg = re.sub(r"<\?xml[^>]*\?>", "", svg)
        return re.sub(r'width="[^"]*" height="[^"]*"', 'width="100%" height="100%"', svg, count=1)
    except Exception:
        return None


def network_is_public():
    """Windows: True se a rede atual está como 'Pública' (o firewall bloqueia o celular)."""
    if sys.platform != "win32":
        return None
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-NetConnectionProfile).NetworkCategory"],
            capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.split()
        cats = {c.strip().lower() for c in out if c.strip()}
        if not cats:
            return None
        return "public" in cats and not ({"private", "domainauthenticated"} & cats)
    except (OSError, subprocess.SubprocessError):
        return None


MANIFEST = {
    "name": "Rift Remote",
    "short_name": "Rift Remote",
    "description": "Controle remoto local do cliente do League of Legends",
    "lang": "pt-BR",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#0b1220",
    "theme_color": "#0b1220",
    "icons": [
        {"src": "/?asset=icon-192", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/?asset=icon-512", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}


# ----------------------------------------------------------------------------
# Servidor web
# ----------------------------------------------------------------------------
LCU_ERRORS = (ConnectionError, OSError, aiohttp.ClientError, asyncio.TimeoutError)


ASSET_RE = re.compile(r"/lol-game-data/assets/[A-Za-z0-9_\-./]+\.(png|jpe?g|svg|webp)", re.IGNORECASE)


def validate_page(data, primary, sub, perks):
    """Confere se as 9 runas formam uma página válida (mesmas regras do cliente). Devolve o erro ou None."""
    styles = {st["id"]: st for st in data.get("styles") or []}
    p, q = styles.get(primary), styles.get(sub)
    if not p or not q or primary == sub:
        return "árvores de runas inválidas"
    if p["allowedSubStyles"] and sub not in p["allowedSubStyles"]:
        return "essa árvore secundária não combina com a principal"
    main = [sl["perks"] for sl in p["slots"] if sl["type"] != "kStatMod"]
    stats = [sl["perks"] for sl in p["slots"] if sl["type"] == "kStatMod"]
    side = [sl["perks"] for sl in q["slots"] if sl["type"] not in ("kKeyStone", "kStatMod")]
    if len(main) != 4 or len(stats) != 3:
        return "árvore de runas desconhecida"
    for i in range(4):
        if perks[i] not in main[i]:
            return "runa principal fora da fileira"
    rows = []
    for x in perks[4:6]:
        row = next((i for i, sl in enumerate(side) if x in sl), None)
        if row is None:
            return "runa secundária fora da árvore"
        rows.append(row)
    if rows[0] == rows[1]:
        return "as duas runas secundárias precisam ser de fileiras diferentes"
    for i in range(3):
        if perks[6 + i] not in stats[i]:
            return "fragmento inválido"
    return None


def make_app(comp: Companion, token: str, pair_url=None, http_port=8787, discovery_port=None,
             discovery_host="0.0.0.0"):
    icon_cache = {}
    pair_cache = {}

    def authed(request):
        supplied = request.cookies.get("lc", "") or request.headers.get("X-Token", "")
        return secrets.compare_digest(supplied.encode(), token.encode())

    def origin_ok(request):
        origin = request.headers.get("Origin")
        if not origin:
            return True
        hosts = {request.host, request.headers.get("X-Forwarded-Host", "")}  # Tailscale Serve/proxies
        return urlparse(origin).netloc in hosts

    @web.middleware
    async def err_mw(request, handler):
        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except LCU_ERRORS:
            return web.json_response({"ok": False, "error": "LoL indisponível"}, status=503)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # nunca 500: com o LoL instável qualquer falha vira 503
            log("erro inesperado em", request.path, safe_err(e))
            comp.report_error("erro-interno", {"path": request.path, "error": safe_err(e),
                                               "where": traceback.format_exc(limit=-3)[-1500:]}, key=request.path)
            return web.json_response({"ok": False, "error": "LoL indisponível"}, status=503)

    @web.middleware
    async def auth_mw(request, handler):
        if request.path in ("/", "/api/hello"):  # /api/hello não recebe nem revela o token
            return await handler(request)
        # O download do APK aceita ?t= porque o gerenciador de downloads do Android pode não mandar o cookie.
        via_query = request.path == "/download/" + APK_NAME and secrets.compare_digest(
            request.query.get("t", "").encode(), token.encode())
        if not via_query and not authed(request):
            await asyncio.sleep(0.2)  # freia tentativa e erro
            return web.json_response({"error": "unauthorized"}, status=401)
        if request.method != "GET" or request.path == "/ws":
            if not origin_ok(request):
                return web.json_response({"error": "origem recusada"}, status=403)
        return await handler(request)

    async def index(request):
        # Recursos estáticos e públicos do PWA (sem dados): manifest e ícones.
        asset = request.query.get("asset")
        if asset == "manifest":
            return web.Response(text=json.dumps(MANIFEST), content_type="application/manifest+json")
        if asset in ("icon-192", "icon-512"):
            size = 192 if asset == "icon-192" else 512
            if size not in icon_cache:
                icon_cache[size] = await asyncio.to_thread(make_icon_png, size)
            return web.Response(body=icon_cache[size], content_type="image/png",
                                headers={"Cache-Control": "max-age=604800"})
        t = request.query.get("t")
        if t is not None:
            if secrets.compare_digest(t.encode(), token.encode()):
                if APP_UA in request.headers.get("User-Agent", ""):
                    comp.app_logins += 1  # a janela do PC mostra "Celular pareado" (ver /api/paired)
                resp = web.HTTPFound("/#pair" if request.query.get("pair") == "1"
                                     else "/#pc" if request.query.get("view") == "pc" else "/")
                resp.set_cookie("lc", token, max_age=60 * 60 * 24 * 365, httponly=True,
                                samesite="Strict", path="/")
                raise resp
            await asyncio.sleep(0.2)
            return web.Response(text=LOCKED_HTML, content_type="text/html", status=401)
        if not authed(request):
            return web.Response(text=LOCKED_HTML, content_type="text/html", status=401)
        return web.Response(text=INDEX_HTML.replace("__PAGE_ID__", PAGE_ID).replace("__VERSION__", VERSION),
                            content_type="text/html",
                            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                     "Referrer-Policy": "no-referrer"})

    async def ws_handler(request):
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        comp.clients.add(ws)
        try:
            await ws.send_str(comp.dump())
            async for _ in ws:
                pass
        finally:
            comp.clients.discard(ws)
        return ws

    async def get_state(request):
        return web.json_response(dict(comp.state, page=PAGE_ID))

    async def pair(request):
        """Link + QR code para abrir no celular (só para quem já está autenticado)."""
        if "data" not in pair_cache:
            svg = await asyncio.to_thread(qr_svg, pair_url) if pair_url else None
            public = await asyncio.to_thread(network_is_public)
            pair_cache["data"] = {"url": pair_url, "svg": svg, "publicNetwork": public}
        data = dict(pair_cache["data"])
        data["apk"] = find_apk() is not None
        if data["apk"] and pair_url:
            if "apkSvg" not in pair_cache:
                u = urlparse(pair_url)
                pair_cache["apkUrl"] = f"{u.scheme}://{u.netloc}/download/{APK_NAME}?t={token}"
                pair_cache["apkSvg"] = await asyncio.to_thread(qr_svg, pair_cache["apkUrl"])
            data["apkUrl"], data["apkSvg"] = pair_cache["apkUrl"], pair_cache["apkSvg"]
        if pair_url:
            # Pareamento do app Android pela câmera: o link riftremote:// abre o app, que pareia sozinho.
            if "appSvg" not in pair_cache:
                pair_cache["appSvg"] = await asyncio.to_thread(qr_svg, app_pair_url(pair_url))
            data["appSvg"] = pair_cache["appSvg"]
        return web.json_response(data)

    async def paired(request):
        """Quantas vezes o app Android entrou com o token (a janela do PC detecta o pareamento)."""
        return web.json_response({"n": comp.app_logins})

    async def ping(request):
        return web.json_response({"ok": True, "app": "rift-remote", "id": pc_id(token), "version": VERSION})

    async def hello(request):
        """Desafio do app Android (sem token): devolve o id do PC e o HMAC do nonce com o token."""
        nonce = request.query.get("n", "")
        if not HELLO_RE.fullmatch(nonce):
            raise bad("desafio inválido")
        return web.json_response({"app": "rift-remote", "id": pc_id(token), "proof": pc_proof(token, nonce),
                                  "version": VERSION})

    async def download_apk(request):
        apk = find_apk()
        if not apk:
            raise web.HTTPNotFound(text="APK não incluído nesta versão")
        return web.FileResponse(apk, headers={
            "Content-Type": "application/vnd.android.package-archive",
            "Content-Disposition": f'attachment; filename="{APK_NAME}"',
        })

    async def champs(request):
        if not comp.state.get("connected"):
            return web.json_response([])
        return web.json_response(await comp.load_champs())

    async def icon(request):
        try:
            cid = int(request.match_info["cid"])
        except ValueError:
            raise web.HTTPNotFound()
        data = comp.icons.get(cid)
        if data is None and comp.state.get("connected"):
            data = await comp.icon(cid)
        if not data:
            raise web.HTTPNotFound()
        return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "max-age=86400"})

    async def body(request):
        try:
            b = await request.json()
            return b if isinstance(b, dict) else {}
        except Exception:
            return {}

    def need_lcu():
        if not comp.state.get("connected") or not comp.lcu.http:
            raise web.HTTPServiceUnavailable(text='{"ok":false,"error":"LoL fechado"}',
                                             content_type="application/json")

    def result(status):
        return web.json_response({"ok": status < 300, "status": status})

    async def accept(request):
        need_lcu()
        s, _ = await comp.lcu.call("POST", "/lol-matchmaking/v1/ready-check/accept")
        return result(s)

    async def decline(request):
        need_lcu()
        s, _ = await comp.lcu.call("POST", "/lol-matchmaking/v1/ready-check/decline")
        return result(s)

    async def auto(request):
        comp.auto_accept = bool((await body(request)).get("on"))
        log("aceitar automaticamente:", "ligado" if comp.auto_accept else "desligado")
        await comp.push(dict(comp.state))
        if comp.state.get("connected"):
            comp.schedule_refresh()
        return web.json_response({"ok": True, "autoAccept": comp.auto_accept})

    def ids_from(b):
        try:
            aid, cid = int(b["actionId"]), int(b.get("championId", 0))
        except (KeyError, TypeError, ValueError):
            raise web.HTTPBadRequest(text='{"ok":false,"error":"parâmetros inválidos"}',
                                     content_type="application/json")
        # Só aceita a ação que é minha e está em andamento agora.
        cs = comp.state.get("champSelect") or {}
        mine = cs.get("mine") or {}
        if mine.get("id") != aid:
            raise web.HTTPConflict(text='{"ok":false,"error":"não é sua vez"}', content_type="application/json")
        return aid, cid

    async def hover(request):
        need_lcu()
        aid, cid = ids_from(await body(request))
        if cid < 0 and not (cid == BRAVERY_ID and (comp.state.get("champSelect") or {}).get("bravery")):
            raise web.HTTPBadRequest(text='{"ok":false,"error":"campeão inválido"}', content_type="application/json")
        s, _ = await comp.lcu.call("PATCH", f"/lol-champ-select/v1/session/actions/{aid}", {"championId": cid})
        return result(s)

    async def lock(request):
        need_lcu()
        aid, cid = ids_from(await body(request))
        if cid <= 0 and not (cid == BRAVERY_ID and (comp.state.get("champSelect") or {}).get("bravery")):
            raise web.HTTPBadRequest(text='{"ok":false,"error":"escolha um campeão"}',
                                     content_type="application/json")
        path = f"/lol-champ-select/v1/session/actions/{aid}"

        async def done():
            sess = await comp.lcu.get("/lol-champ-select/v1/session")
            for grp in (sess or {}).get("actions") or [] if isinstance(sess, dict) else []:
                for a in grp or []:
                    if isinstance(a, dict) and a.get("id") == aid:
                        return bool(a.get("completed"))
            return True  # a ação sumiu: a seleção avançou

        await comp.lcu.call("PATCH", path, {"championId": cid})
        # 1) /complete sem corpo (o cliente recusa corpo nessa rota).
        s, _ = await comp.lcu.call("POST", path + "/complete")
        if s < 300 and await done():
            return result(s)
        # 2) Alternativa usada por outras versões do cliente: marcar e concluir de uma vez.
        log(f"confirmação não pegou (complete -> {s}); tentando marcar como concluída")
        s, _ = await comp.lcu.call("PATCH", path, {"championId": cid, "completed": True})
        if s < 300 and await done():
            return result(s)
        log(f"a confirmação não foi aceita pelo cliente (status {s})")
        comp.report_error("confirmacao", {"actionId": aid, "championId": cid, "status": s}, key=str(aid))
        return web.json_response({"ok": False, "status": s if s >= 300 else 409,
                                  "error": "o cliente não aceitou a confirmação"})

    async def search(request):
        need_lcu()
        start = bool((await body(request)).get("start"))
        s, _ = await comp.lcu.call("POST" if start else "DELETE", "/lol-lobby/v2/lobby/matchmaking/search")
        return result(s)


    # ---- seleção de campeões: comandos por modo ---------------------------------------
    def session_or_409():
        sess = comp.session
        if not isinstance(sess, dict) or comp.state.get("phase") != "ChampSelect":
            raise conflict("não está na seleção de campeões")
        return sess

    def conflict(msg):
        return web.HTTPConflict(text=json.dumps({"ok": False, "error": msg}), content_type="application/json")

    def bad(msg):
        return web.HTTPBadRequest(text=json.dumps({"ok": False, "error": msg}), content_type="application/json")

    def as_int(v, name):
        try:
            return int(v)
        except (TypeError, ValueError):
            raise bad(f"{name} inválido")

    async def spells(request):
        need_lcu()
        session_or_409()
        b = await body(request)
        s1, s2 = as_int(b.get("spell1"), "feitiço"), as_int(b.get("spell2"), "feitiço")
        cs = comp.state.get("champSelect") or {}
        allowed = {o["id"] for o in cs.get("spellOptions") or []}
        if s1 == s2 or s1 not in allowed or s2 not in allowed:
            raise bad("feitiço não disponível neste modo")
        s, _ = await comp.lcu.call("PATCH", "/lol-champ-select/v1/session/my-selection", {"spell1Id": s1, "spell2Id": s2})
        return result(s)

    async def skins(request):
        need_lcu()
        session_or_409()
        data = await comp.lcu.get("/lol-champ-select/v1/skin-carousel-skins")
        out = []
        for sk in data if isinstance(data, list) else []:
            if not isinstance(sk, dict) or not sk.get("id"):
                continue
            owned = bool(sk.get("unlocked") or (sk.get("ownership") or {}).get("owned"))
            out.append({"id": sk["id"], "name": sk.get("name") or "", "owned": owned and not sk.get("disabled"),
                        "tile": sk.get("tilePath") or sk.get("splashPath") or ""})
            for ch in sk.get("childSkins") or []:  # cromas
                if isinstance(ch, dict) and ch.get("id"):
                    out.append({"id": ch["id"], "name": ch.get("name") or sk.get("name") or "", "chroma": True,
                                "owned": bool(ch.get("unlocked") or (ch.get("ownership") or {}).get("owned"))
                                and not ch.get("disabled"),
                                "tile": ch.get("chromaPreviewPath") or ch.get("tilePath") or sk.get("tilePath") or "",
                                "colors": ch.get("colors") or []})
        return web.json_response(out)

    async def skin(request):
        need_lcu()
        session_or_409()
        sid = as_int((await body(request)).get("skinId"), "skin")
        s, _ = await comp.lcu.call("PATCH", "/lol-champ-select/v1/session/my-selection", {"selectedSkinId": sid})
        return result(s)

    async def bench(request):
        need_lcu()
        sess = session_or_409()
        cid = as_int((await body(request)).get("championId"), "campeão")
        if not sess.get("benchEnabled") or cid not in {b.get("championId") for b in sess.get("benchChampions") or []}:
            raise conflict("esse campeão não está no banco")
        s, _ = await comp.lcu.call("POST", f"/lol-champ-select/v1/session/bench/swap/{cid}")
        return result(s)

    async def reroll(request):
        need_lcu()
        sess = session_or_409()
        if not sess.get("allowRerolling") or not sess.get("rerollsRemaining"):
            raise conflict("sem rerolls disponíveis")
        s, _ = await comp.lcu.call("POST", "/lol-champ-select/v1/session/my-selection/reroll")
        return result(s)

    SWAP_PATHS = {"trade": ("trades", "champion-swaps"), "pickOrder": ("pickOrderSwaps", "pick-order-swaps"),
                  "position": ("positionSwaps", "position-swaps")}
    SWAP_VERBS = {"request": {"AVAILABLE"}, "accept": {"RECEIVED"}, "decline": {"RECEIVED"}, "cancel": {"SENT"}}

    async def swap(request):
        need_lcu()
        sess = session_or_409()
        b = await body(request)
        kind, verb = b.get("kind"), b.get("verb")
        if kind not in SWAP_PATHS or verb not in SWAP_VERBS:
            raise bad("troca inválida")
        sid = as_int(b.get("id"), "troca")
        key, path = SWAP_PATHS[kind]
        cur = next((x for x in sess.get(key) or [] if isinstance(x, dict) and x.get("id") == sid), None)
        if not cur or cur.get("state") not in SWAP_VERBS[verb]:
            raise conflict("essa troca não está disponível agora")
        s, _ = await comp.lcu.call("POST", f"/lol-champ-select/v1/session/{path}/{sid}/{verb}")
        if s == 404 and kind == "trade":  # clientes antigos
            s, _ = await comp.lcu.call("POST", f"/lol-champ-select/v1/session/trades/{sid}/{verb}")
        return result(s)

    async def intent(request):
        """Declara a intenção de escolha na fase de planejamento (não trava nada)."""
        need_lcu()
        session_or_409()
        b = await body(request)
        cs = comp.state.get("champSelect") or {}
        it = cs.get("intent") or {}
        aid, cid = as_int(b.get("actionId"), "ação"), as_int(b.get("championId", 0), "campeão")
        if not it or it.get("actionId") != aid:
            raise conflict("não é fase de planejamento")
        s, _ = await comp.lcu.call("PATCH", f"/lol-champ-select/v1/session/actions/{aid}", {"championId": cid})
        return result(s)

    # ---- runas ---------------------------------------------------------------------------
    async def runes(request):
        need_lcu()
        data = await comp.load_perks()
        pages = await comp.lcu.get("/lol-perks/v1/pages")
        out = {
            "styles": data["styles"],
            "perks": data["perks"],
            "pages": [
                {"id": p.get("id"), "name": p.get("name") or "", "current": bool(p.get("current")),
                 "editable": bool(p.get("isEditable")), "primaryStyleId": p.get("primaryStyleId"),
                 "subStyleId": p.get("subStyleId"), "selectedPerkIds": p.get("selectedPerkIds") or []}
                for p in (pages if isinstance(pages, list) else []) if isinstance(p, dict) and p.get("isValid", True)
                and not p.get("isTemporary")
            ],
            "recommended": [],
        }
        try:
            cid = int(request.query.get("champion") or 0)
        except ValueError:
            cid = 0
        pos = re.sub(r"[^a-z]", "", (request.query.get("position") or "").lower()) or "none"
        cs = comp.state.get("champSelect") or {}
        map_id = ((cs.get("mode") or {}).get("mapId")) or 11
        if cid > 0:
            rec = await comp.lcu.get(f"/lol-perks/v1/recommended-pages/champion/{cid}/position/{pos}/map/{map_id}")

            def perk_id(x):  # o cliente manda as runas como objetos {id, name, iconPath...}; versões antigas, só o id
                return x.get("id") if isinstance(x, dict) else x

            for r in rec if isinstance(rec, list) else []:
                if not isinstance(r, dict):
                    continue
                ids = [perk_id(x) for x in r.get("perks") or []]
                if len(ids) != 9 or not all(isinstance(i, int) and i > 0 for i in ids):
                    continue
                ks = r.get("keystone")
                out["recommended"].append({
                    "primaryStyleId": r.get("primaryPerkStyleId"), "subStyleId": r.get("secondaryPerkStyleId"),
                    "selectedPerkIds": ids, "spells": r.get("summonerSpellIds") or [],
                    "position": r.get("position") or "",
                    "label": (ks.get("recommendationDescriptor") or ks.get("name") or "") if isinstance(ks, dict) else "",
                })
        return web.json_response(out)

    async def rune_current(request):
        need_lcu()
        pid = as_int((await body(request)).get("pageId"), "página")
        s, _ = await comp.lcu.call("PUT", "/lol-perks/v1/currentpage", pid)
        return result(s)

    async def rune_save(request):
        """Grava runas numa página existente e editável (o cliente limita o número de páginas)."""
        need_lcu()
        b = await body(request)
        pid = as_int(b.get("pageId"), "página")
        primary, sub = as_int(b.get("primaryStyleId"), "estilo"), as_int(b.get("subStyleId"), "estilo")
        perks = b.get("selectedPerkIds")
        if not isinstance(perks, list) or len(perks) != 9:
            raise bad("a página precisa de 9 runas")
        perks = [as_int(x, "runa") for x in perks]
        err = validate_page(await comp.load_perks(), primary, sub, perks)
        if err:
            raise bad(err)
        page = await comp.lcu.get(f"/lol-perks/v1/pages/{pid}")
        if not isinstance(page, dict):
            raise conflict("página não encontrada")
        if not page.get("isEditable"):
            raise conflict("essa página não pode ser editada")
        page.update({"primaryStyleId": primary, "subStyleId": sub, "selectedPerkIds": perks, "current": True})
        name = str(b.get("name") or "").strip()[:25]
        if name:
            page["name"] = name
        s, _ = await comp.lcu.call("PUT", f"/lol-perks/v1/pages/{pid}", page)
        if s < 300:
            await comp.lcu.call("PUT", "/lol-perks/v1/currentpage", pid)
        return result(s)

    # ---- lobby -----------------------------------------------------------------------------
    async def positions(request):
        need_lcu()
        b = await body(request)
        first, second = str(b.get("first") or "UNSELECTED").upper(), str(b.get("second") or "UNSELECTED").upper()
        if first not in POSITIONS or second not in POSITIONS:
            raise bad("rota inválida")
        s, _ = await comp.lcu.call("PUT", "/lol-lobby/v2/lobby/members/localMember/position-preferences",
                                   {"firstPreference": first, "secondPreference": second})
        return result(s)

    async def owned(request):
        need_lcu()
        data = await comp.lcu.get("/lol-champions/v1/owned-champions-minimal")
        ids = []
        for c in data if isinstance(data, list) else []:
            if not isinstance(c, dict) or not isinstance(c.get("id"), int) or c["id"] <= 0:
                continue
            own = c.get("ownership") or {}
            if own.get("owned") or (own.get("rental") or {}).get("rented") or c.get("freeToPlay"):
                ids.append(c["id"])
        return web.json_response(sorted(ids))

    async def slots(request):
        """Jogo Dinâmico: campeão + rota de cada slot, escolhidos ainda no lobby."""
        need_lcu()
        b = await body(request)
        idx = as_int(b.get("index"), "slot")
        cid = as_int(b.get("championId"), "campeão")
        pos = str(b.get("position") or "UNSELECTED").upper()
        if pos not in POSITIONS:
            raise bad("rota inválida")
        lob = await comp.lcu.get("/lol-lobby/v2/lobby")
        cur = ((lob or {}).get("localMember") or {}).get("playerSlots") if isinstance(lob, dict) else None
        cur = [dict(x) for x in cur or [] if isinstance(x, dict)]
        while len(cur) < 2:
            cur.append({"championId": 0, "skinId": 0, "positionPreference": "UNSELECTED", "perks": "",
                        "spell1": 4, "spell2": 14})
        if not 0 <= idx < len(cur):
            raise bad("slot inválido")
        slot = cur[idx]
        if slot.get("championId") != cid:
            slot["skinId"] = cid * 1000 if cid else 0  # skin padrão do campeão
        slot["championId"], slot["positionPreference"] = cid, pos
        if cid and pos not in ("UNSELECTED", "FILL"):
            perks = await comp.lcu.get(f"/lol-perks/v1/quick-play-selections/champion/{cid}/position/{pos.lower()}")
            if isinstance(perks, str) and perks:
                slot["perks"] = perks
        if pos == "JUNGLE" and 11 not in (slot.get("spell1"), slot.get("spell2")):
            slot["spell1"], slot["spell2"] = 11, 4
        elif pos != "JUNGLE" and 11 in (slot.get("spell1"), slot.get("spell2")):
            slot["spell1"], slot["spell2"] = 4, 14
        payload = [{k: x.get(k) for k in ("championId", "skinId", "positionPreference", "perks", "spell1", "spell2")}
                   for x in cur]
        s, _ = await comp.lcu.call("PUT", "/lol-lobby/v1/lobby/members/localMember/player-slots", payload)
        return result(s)

    # ---- diversos -------------------------------------------------------------------------
    async def asset(request):
        """Imagens do próprio cliente (ícones de feitiços, runas, skins), com cache."""
        path = request.query.get("p", "")
        if not ASSET_RE.fullmatch(path) or ".." in path:
            raise web.HTTPNotFound()
        data = comp.assets.get(path)
        if data is None:
            if not comp.state.get("connected"):
                raise web.HTTPNotFound()
            status, data = await comp.lcu.raw("GET", path)
            if status != 200 or not data:
                raise web.HTTPNotFound()
            if len(comp.assets) > 800:
                comp.assets.clear()
            comp.assets[path] = data
        ctype = "image/jpeg" if path.lower().endswith((".jpg", ".jpeg")) else (
            "image/svg+xml" if path.lower().endswith(".svg") else "image/png")
        return web.Response(body=data, content_type=ctype, headers={"Cache-Control": "max-age=86400"})

    async def invite(request):
        need_lcu()
        b = await body(request)
        iid = str(b.get("id") or "")
        if not any(x["id"] == iid for x in comp.state.get("invites") or []):
            raise conflict("esse convite não está mais pendente")
        verb = "accept" if b.get("accept") else "decline"
        s, _ = await comp.lcu.call("POST", f"/lol-lobby/v2/received-invitations/{quote(iid, safe='')}/{verb}")
        if s < 300:
            comp.schedule_refresh()
        return result(s)

    async def play_again(request):
        need_lcu()
        if not comp.state.get("postGame"):
            raise conflict("a partida ainda não terminou")
        s, _ = await comp.lcu.call("POST", "/lol-lobby/v2/play-again")
        return result(s)

    async def reconnect(request):
        need_lcu()
        if comp.state.get("phase") != "Reconnect":
            raise conflict("não há partida para reconectar")
        s, _ = await comp.lcu.call("POST", "/lol-gameflow/v1/reconnect")
        return result(s)

    async def report(request):
        """Erro de JavaScript na página (celular ou PC): entra no diagnóstico automático."""
        b = await body(request)
        msg = str(b.get("msg") or "")[:300]
        comp.report_error("pagina", {"msg": msg, "where": str(b.get("where") or "")[:200],
                                     "view": str(b.get("view") or "")[:40]}, key=msg)
        return web.json_response({"ok": True})

    # ---- atualização (janela do PC) ------------------------------------------------------
    async def update_check(request):
        """Procura o último release no GitHub (só quando o botão é clicado)."""
        rel, err = await fetch_release()
        if err:
            return web.json_response({"ok": False, "error": err}, status=503)
        cur = version_tuple(VERSION)
        return web.json_response({"ok": True, "current": VERSION, "latest": rel["version"],
                                  "newer": version_tuple(rel["version"]) > cur,
                                  "canInstall": installed_dir() is not None and bool(rel["exe"] and rel["sha"])})

    async def update_install(request):
        """Baixa o instalador do último release, confere o SHA-256 e o roda: ele espera este app
        fechar, instala por cima na mesma pasta e abre a versão nova."""
        if comp.updating:
            raise conflict("a atualização já está em andamento")
        folder = installed_dir()
        if not folder:
            raise conflict("a atualização automática só funciona no Rift Remote instalado pelo instalador")
        rel, err = await fetch_release()
        if err:
            return web.json_response({"ok": False, "error": err}, status=503)
        if version_tuple(rel["version"]) <= version_tuple(VERSION):
            raise conflict("você já está na versão mais recente")
        # Só baixa do próprio repositório no GitHub (HTTPS); o SHA-256 vem do mesmo release.
        if not (rel["exe"].startswith(UPDATE_DL_PREFIX) and rel["sha"].startswith(UPDATE_DL_PREFIX)):
            raise conflict("o release não tem o instalador no endereço esperado")
        comp.updating = True
        try:
            log("baixando a versão", rel["version"])
            setup = await download_update(rel, APP_DIR / "update")
            # PYINSTALLER_RESET_ENVIRONMENT: o instalador (também PyInstaller) não herda a pasta temporária deste .exe.
            subprocess.Popen([str(setup), "--update", str(os.getpid()), "--dir", str(folder)], cwd=str(setup.parent),
                             env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"),
                             creationflags=0x00000008 | 0x00000200, close_fds=True)  # DETACHED | NEW_PROCESS_GROUP
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError) as e:
            comp.updating = False
            log("a atualização falhou:", safe_err(e))
            msg = str(e) if isinstance(e, ValueError) else "não consegui baixar a versão nova"
            return web.json_response({"ok": False, "error": msg}, status=502)
        log("instalador da versão", rel["version"], "aberto; o Rift Remote fecha para ele instalar")
        asyncio.get_running_loop().call_later(1.5, os._exit, 0)  # fecha a janela e solta o .exe
        return web.json_response({"ok": True, "version": rel["version"]})

    async def capture(request):
        comp.capture = bool((await body(request)).get("on"))
        log("gravação de diagnóstico:", "ligada" if comp.capture else "desligada", "->", comp.capture_dir)
        st = dict(comp.state)
        st["capture"] = comp.capture
        await comp.push(st)
        return web.json_response({"ok": True, "capture": comp.capture, "folder": str(comp.capture_dir)})

    app = web.Application(middlewares=[err_mw, auth_mw], client_max_size=64 * 1024)
    app.add_routes([
        web.get("/", index),
        web.get("/ws", ws_handler),
        web.get("/api/state", get_state),
        web.get("/api/pair", pair),
        web.get("/api/ping", ping),
        web.get("/api/hello", hello),
        web.get("/api/paired", paired),
        web.get("/api/update/check", update_check),
        web.post("/api/update/install", update_install),
        web.get("/download/" + APK_NAME, download_apk),
        web.get("/api/champs", champs),
        web.get("/api/icon/{cid}", icon),
        web.post("/api/accept", accept),
        web.post("/api/decline", decline),
        web.post("/api/auto", auto),
        web.post("/api/hover", hover),
        web.post("/api/lock", lock),
        web.post("/api/search", search),
        web.post("/api/spells", spells),
        web.get("/api/skins", skins),
        web.post("/api/skin", skin),
        web.post("/api/bench", bench),
        web.post("/api/reroll", reroll),
        web.post("/api/swap", swap),
        web.post("/api/intent", intent),
        web.get("/api/runes", runes),
        web.post("/api/runes/current", rune_current),
        web.post("/api/runes/save", rune_save),
        web.post("/api/positions", positions),
        web.get("/api/owned", owned),
        web.post("/api/slots", slots),
        web.get("/api/asset", asset),
        web.post("/api/capture", capture),
        web.post("/api/report", report),
        web.post("/api/invite", invite),
        web.post("/api/play-again", play_again),
        web.post("/api/reconnect", reconnect),
    ])

    async def background(app):
        task = asyncio.create_task(comp.lcu_loop())
        udp = None
        if discovery_port:
            try:
                udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: Discovery({"app": "rift-remote", "id": pc_id(token), "port": http_port,
                                       "name": socket.gethostname(), "version": VERSION}),
                    local_addr=(discovery_host, discovery_port), allow_broadcast=True)
            except OSError as e:
                log("aviso: descoberta na rede desligada (porta UDP", discovery_port, "ocupada):", safe_err(e))
        yield
        if udp:
            udp.close()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await comp.lcu.close()
        if comp.notify_session:
            await comp.notify_session.close()

    app.cleanup_ctx.append(background)
    return app


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return "127.0.0.1"


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description="Rift Remote: controle remoto local do LoL")
    ap.add_argument("--host", default="0.0.0.0", help="interface de escuta (padrão 0.0.0.0)")
    ap.add_argument("--port", type=int, default=8787, help="porta HTTP (padrão 8787)")
    ap.add_argument("--lockfile", help="caminho do lockfile do cliente")
    ap.add_argument("--auto-accept", action="store_true", help="começa com aceitar automaticamente ligado")
    ap.add_argument("--ntfy-topic", help="tópico do ntfy.sh para push com a tela bloqueada")
    ap.add_argument("--new-token", action="store_true", help="gera um novo token de acesso")
    ap.add_argument("--no-browser", "--headless", dest="headless", action="store_true",
                    help="não abre janela nem navegador no PC (só o servidor)")
    ap.add_argument("--browser", action="store_true", help="usa o navegador do PC em vez da janela do app")
    ap.add_argument("--discovery-port", type=int, default=DISCOVERY_PORT,
                    help=f"porta UDP para o app Android achar o PC (padrão {DISCOVERY_PORT}; 0 desliga)")
    ap.add_argument("--log-file", help="grava as mensagens neste arquivo")
    ap.add_argument("--capture", action="store_true",
                    help="grava lobby e seleção de campeões (sem nomes) em %%LOCALAPPDATA%%\\RiftRemote\\captures")
    ap.add_argument("--capture-dir", help=argparse.SUPPRESS)
    ap.add_argument("--uninstall", action="store_true", help=argparse.SUPPRESS)  # usado por "Apps instalados"
    ap.add_argument("--silent", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--token-file", default=str(DEFAULT_TOKEN_FILE), help=argparse.SUPPRESS)
    ap.add_argument("--version", action="version", version=VERSION)
    args = ap.parse_args(argv)
    if args.ntfy_topic and not re.fullmatch(r"[A-Za-z0-9_\-]{1,64}", args.ntfy_topic):
        ap.error("--ntfy-topic deve ter só letras, números, _ ou - (até 64)")
    return args


def setup_output(log_file):
    """Sem console (o .exe abre só a janela), as mensagens vão para um arquivo de log."""
    if log_file or sys.stdout is None:
        path = Path(log_file) if log_file else APP_DIR / "rift_remote.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        if not log_file and path.exists() and path.stat().st_size > 1_000_000:
            path.replace(path.with_suffix(".old.log"))
        f = open(path, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = f
        return path
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    return None


def gui_available():
    try:
        import webview  # noqa: F401  (pywebview: janela nativa com o WebView2 do Windows)

        return True
    except Exception:
        return False


def open_window(url):
    """Abre o app numa janela própria (sem navegador). Bloqueia até a janela ser fechada."""
    import webview

    storage = APP_DIR / "webview"
    storage.mkdir(parents=True, exist_ok=True)
    webview.create_window("Rift Remote", url, width=460, height=640, min_size=(380, 520),
                          background_color="#0b1220", text_select=False)
    webview.start(private_mode=False, storage_path=str(storage))


def serve_in_thread(app, host, port):
    """Roda o servidor aiohttp numa thread (a janela precisa da thread principal)."""
    import threading

    loop = asyncio.new_event_loop()
    runner = web.AppRunner(app, access_log=None)
    ready, failed = threading.Event(), []

    def target():
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(runner.setup())
            loop.run_until_complete(web.TCPSite(runner, host, port).start())
        except Exception as e:
            failed.append(e)
            ready.set()
            return
        ready.set()
        loop.run_forever()
        loop.run_until_complete(runner.cleanup())

    th = threading.Thread(target=target, name="rift-remote-server", daemon=True)
    th.start()
    ready.wait(15)
    if failed:
        raise failed[0]

    def stop():
        loop.call_soon_threadsafe(loop.stop)
        th.join(8)

    return stop


UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\RiftRemote"


def ask(msg, silent):
    """Pergunta Sim/Não numa caixa do Windows (o .exe não tem console)."""
    if silent or sys.platform != "win32":
        return True
    import ctypes
    return ctypes.windll.user32.MessageBoxW(None, msg, "Rift Remote", 0x4 | 0x20) == 6  # MB_YESNO|ICONQUESTION


def tell(msg, silent):
    if silent or sys.platform != "win32":
        print(msg)
        return
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, msg, "Rift Remote", 0x40)


def uninstall(args):
    """Desinstala o que o instalador criou: atalhos, registro em "Apps instalados", dados do app e a pasta."""
    if sys.platform != "win32":
        raise SystemExit("desinstalação automática só existe no Windows")
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
            location = Path(winreg.QueryValueEx(k, "InstallLocation")[0])
    except OSError:
        location = None
    if not ask("Desinstalar o Rift Remote deste computador?\n\nO celular pareado deixa de funcionar até você "
               "instalar de novo.", args.silent):
        return
    if not port_free(args.host, args.port) and is_companion("127.0.0.1", args.port):
        tell("O Rift Remote está aberto. Feche a janela dele e desinstale de novo.", args.silent)
        raise SystemExit(1)
    lines = ["$p = [Environment]::GetFolderPath('Programs')", "$d = [Environment]::GetFolderPath('Desktop')",
             "Remove-Item -LiteralPath (Join-Path $p 'Rift Remote.lnk') -ErrorAction SilentlyContinue",
             "Remove-Item -LiteralPath (Join-Path $d 'Rift Remote.lnk') -ErrorAction SilentlyContinue"]
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "; ".join(lines)],
                   creationflags=0x08000000, capture_output=True)
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass
    shutil.rmtree(APP_DIR, ignore_errors=True)  # log, cache da janela, gravações de diagnóstico
    # Token do pareamento (nome atual e o antigo): sem ele, nada do app fica no PC.
    for f in {Path(args.token_file), DEFAULT_TOKEN_FILE, LEGACY_TOKEN_FILE}:
        try:
            if f.name in (DEFAULT_TOKEN_FILE.name, LEGACY_TOKEN_FILE.name):
                f.unlink(missing_ok=True)
        except OSError:
            pass
    here = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else None
    # Só mexe na pasta do programa se for exatamente a registrada pelo instalador e onde este .exe está.
    if location and here and here == location.resolve() and (here / "RiftRemote.exe").exists():
        # O .exe em uso não pode se apagar: um cmd separado tenta por até ~30 s, até o app fechar de vez.
        # Apaga só os arquivos do Rift Remote e depois a pasta, se ela ficar vazia (rmdir sem /s):
        # instalado com --dir numa pasta com outras coisas, nada além do app é apagado.
        exe, new, folder = (f'"{here / "RiftRemote.exe"}"', f'"{here / "RiftRemote.exe.novo"}"', f'"{here}"')
        subprocess.Popen(f'cmd /c for /L %i in (1,1,30) do @((if exist {exe} (ping 127.0.0.1 -n 2 >nul & '
                         f'del /f /q {exe} {new} 2>nul)) & rmdir {folder} 2>nul)',
                         creationflags=0x08000000 | 0x00000008, close_fds=True)
    tell("Rift Remote desinstalado.", args.silent)


def main():
    args = parse_args()
    if args.uninstall:
        return uninstall(args)
    log_path = setup_output(args.log_file)
    token = load_token(args.token_file, args.new_token)
    use_window = not args.headless and not args.browser and gui_available()

    loopback = args.host in ("127.0.0.1", "localhost", "::1")
    any_iface = args.host in ("0.0.0.0", "::", "")
    local_host = "127.0.0.1" if (any_iface or loopback) else args.host
    local_url = f"http://{local_host}:{args.port}/?t={token}"
    pc_url = local_url + "&view=pc"  # no PC a página mostra só as configurações e "Conectar celular"
    host_for_link = lan_ip() if any_iface else args.host
    url = f"http://{host_for_link}:{args.port}/?t={token}"
    pair_url = None if loopback else url

    # Já está rodando (ex.: dois cliques no .exe)? Só abre outra janela/página e sai.
    if not port_free(args.host, args.port):
        if is_companion(local_host, args.port):
            print("O Rift Remote já está rodando. Abrindo a página…", flush=True)
            if use_window:
                open_window(pc_url)
            elif not args.headless:
                webbrowser.open(pc_url)
            return
        raise SystemExit(f"A porta {args.port} já está em uso por outro programa. Use --port 8790, por exemplo.")

    comp = Companion(args)
    app = make_app(comp, token, pair_url, http_port=args.port,
                   discovery_port=args.discovery_port or None,
                   discovery_host="127.0.0.1" if loopback else ("0.0.0.0" if any_iface else args.host))

    if log_path:
        print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
    print(f"\nRift Remote {VERSION}")
    if log_path:
        # Saída indo para arquivo: o link com o token não vai para o log (alguém pode mandá-lo
        # para pedir ajuda). O pareamento fica na janela do PC, em "Conectar celular".
        print("Para parear o celular, use \"Conectar celular\" na janela do Rift Remote.\n"
              "Link: " + url.replace(token, "…") + "\n")
    else:
        print("Abra este link no celular ou no PC:\n\n  " + url + "\n")
        try:
            import qrcode  # opcional

            qr = qrcode.QRCode(border=1)
            qr.add_data(url)
            qr.print_ascii(invert=True)
        except Exception:
            print("(instale 'qrcode' para ver um QR code aqui: pip install qrcode)")
        print("Não compartilhe o link: quem o tiver controla seu cliente.")

    if use_window:
        print("Abrindo a janela do Rift Remote. Fechar a janela encerra o app.\n", flush=True)
        stop = serve_in_thread(app, args.host, args.port)
        try:
            open_window(pc_url)
        finally:
            stop()
        return

    print("Deixe esta janela aberta enquanto usar o app. Para encerrar, feche-a ou aperte Ctrl+C.\n")
    if not args.headless:
        async def open_browser(_app):
            asyncio.get_running_loop().call_later(0.8, webbrowser.open, pc_url)
        app.on_startup.append(open_browser)
    web.run_app(app, host=args.host, port=args.port, print=None, access_log=None)


def port_free(host, port):
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def is_companion(host, port):
    try:
        with urllib.request.urlopen(f"http://{host}:{port}/?asset=manifest", timeout=3) as r:
            return b"Rift Remote" in r.read()
    except Exception:
        return False


# ----------------------------------------------------------------------------
# Páginas
# ----------------------------------------------------------------------------
LOCKED_HTML = """<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#0b1220">
<link rel="manifest" href="/?asset=manifest"><title>Rift Remote</title></head>
<body style="font:16px system-ui,sans-serif;background:#0b1220;color:#e8eefc;padding:24px;max-width:520px;margin:auto">
<h2 style="color:#c8aa6e">Acesso negado</h2>
<p>Abra de novo o QR code do PC (<b>Conectar celular</b>) com a câmera, de preferência no Safari ou no Chrome, ou cole o link abaixo.</p>
<form id="f"><input id="v" placeholder="Link ou token" autocomplete="off"
 style="box-sizing:border-box;width:100%;padding:14px;border-radius:12px;border:1px solid #24304d;background:#131c30;color:#e8eefc;font:inherit">
<button style="margin-top:12px;width:100%;padding:16px;border:0;border-radius:14px;background:#c8aa6e;color:#1a1405;font:inherit;font-weight:700">Entrar</button></form>
<script>document.getElementById('f').onsubmit=function(e){e.preventDefault();var v=document.getElementById('v').value.trim();
var m=v.match(/[?&]t=([^&#\\s]+)/);location.href='/?t='+encodeURIComponent(m?decodeURIComponent(m[1]):v);};</script>
</body></html>"""

INDEX_HTML = r"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b1220">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/?asset=manifest">
<link rel="icon" href="/?asset=icon-192">
<link rel="apple-touch-icon" href="/?asset=icon-192">
<title>Rift Remote</title>
<style>
:root{--bg:#0b1220;--card:#131c30;--card2:#0e1627;--line:#24304d;--txt:#e8eefc;--mut:#8d9bbd;--gold:#c8aa6e;--ok:#2fbf71;--bad:#e5484d;--blue:#3b82f6}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{background:var(--bg)}
body{margin:0;color:var(--txt);font:16px/1.35 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
  padding:calc(env(safe-area-inset-top) + 4px) 16px calc(env(safe-area-inset-bottom) + 32px);max-width:1280px;margin:0 auto;overflow-x:hidden}
header{display:flex;justify-content:space-between;align-items:center;padding:12px 0 14px}
h1{font-size:17px;margin:0;color:var(--gold);letter-spacing:.08em}
.pill{font-size:12px;padding:5px 11px;border-radius:99px;background:var(--card);border:1px solid var(--line);color:var(--mut);white-space:nowrap}
.pill.on{color:var(--ok);border-color:var(--ok)}
.tag{display:inline-block;font-size:11px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:var(--gold);border:1px solid #c8aa6e66;border-radius:99px;padding:3px 9px;margin-bottom:8px}
.layout{display:flex;flex-direction:column;gap:12px}
.col{display:contents}
.card{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:18px}
.o0{order:0}.o1{order:1}.o2{order:2}.o3{order:3}.o4{order:4}.o5{order:5}.o6{order:6}
/* Sua vez: faixa fixa no topo, piscando, até você confirmar */
.turn{position:sticky;top:calc(env(safe-area-inset-top) + 6px);z-index:6;display:flex;align-items:center;justify-content:center;gap:12px;
  text-align:center;font-size:22px;font-weight:850;letter-spacing:.05em;text-transform:uppercase;border-radius:16px;padding:14px 12px;
  background:var(--gold);color:#1a1405;border:2px solid var(--gold);cursor:pointer;animation:turnBlink .8s ease-in-out infinite alternate}
.turn.ban{background:var(--bad);border-color:var(--bad);color:#fff;animation-name:turnBlinkBan}
.turn .tt{font-variant-numeric:tabular-nums;font-size:20px;opacity:.85}
@keyframes turnBlink{from{background:var(--gold);color:#1a1405;box-shadow:0 0 0 0 #c8aa6e00}
  to{background:#2a2110;color:var(--gold);box-shadow:0 0 22px 4px #c8aa6e88}}
@keyframes turnBlinkBan{from{background:var(--bad);color:#fff;box-shadow:0 0 0 0 #e5484d00}
  to{background:#2a1418;color:#ff8a8a;box-shadow:0 0 22px 4px #e5484d88}}
@media (prefers-reduced-motion:reduce){.turn{animation-duration:1.6s}}
.paired{color:var(--ok);font-size:22px;font-weight:800;text-align:center;margin:18px 0 6px}
.big{font-size:22px;font-weight:750;margin:0 0 4px}
.mut{color:var(--mut);font-size:14px;margin:0}
h3{font-size:12px;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin:14px 0 8px}
h3:first-child{margin-top:0}
button{font:inherit;border:0;border-radius:14px;padding:17px 16px;font-weight:750;color:#fff;width:100%;cursor:pointer;min-height:56px}
button:active{transform:scale(.98)}button:disabled{opacity:.45;cursor:default;transform:none}
button.sm{min-height:40px;padding:9px 12px;font-size:14px;border-radius:11px;width:auto}
.ok{background:var(--ok)}.bad{background:var(--bad)}.gold{background:var(--gold);color:#1a1405}.ghost{background:#1c2744;color:var(--txt)}
.row{display:flex;gap:10px;margin-top:16px}
.pulse{animation:p 1.1s infinite}@keyframes p{50%{box-shadow:0 0 0 12px #2fbf7126}}
input[type=search]{width:100%;padding:14px 16px;border-radius:14px;border:1px solid var(--line);background:var(--card2);color:var(--txt);font:inherit;margin:0 0 12px;-webkit-appearance:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(68px,1fr));gap:8px;max-height:48vh;overflow:auto;overscroll-behavior:contain;padding:2px}
.grid.few{grid-template-columns:repeat(auto-fill,minmax(76px,100px));justify-content:center;max-height:none}
.ch{text-align:center;font-size:11px;color:var(--mut);padding:4px;border-radius:12px;border:2px solid transparent;cursor:pointer;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;user-select:none}
.ch img{width:100%;border-radius:9px;display:block;aspect-ratio:1;background:var(--card2);margin-bottom:3px;object-fit:cover}
.ch.sel{border-color:var(--gold);color:var(--txt);background:#c8aa6e1a}
.ch.off{opacity:.35;cursor:default}
.ch .bimg{width:100%;aspect-ratio:1;border-radius:9px;background:linear-gradient(135deg,#3a2a6b,#c8aa6e);display:flex;align-items:center;justify-content:center;font-size:30px;font-weight:800;color:#fff;margin-bottom:3px}
.ch.brave{color:var(--gold)}
.ch.prio img{box-shadow:0 0 0 2px var(--blue)}
.team{display:grid;grid-template-columns:repeat(5,1fr);gap:6px}
.slot{text-align:center;font-size:10px;color:var(--mut);min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.slot img,.slot .e{width:100%;aspect-ratio:1;border-radius:10px;background:var(--card2);display:block;border:2px solid var(--line);margin-bottom:3px}
.slot.me img,.slot.me .e{border-color:var(--gold)}.slot.intent img{opacity:.55}
.slot.me{color:var(--gold);font-weight:700}
.bans{display:flex;gap:5px;flex-wrap:wrap;min-height:30px;align-items:center}
.bans img,.bans .e{width:30px;height:30px;border-radius:7px;filter:grayscale(1);opacity:.8;border:1px solid var(--line);background:var(--card2)}
.bansRow{display:flex;justify-content:space-between;gap:10px}
.timer{font-size:34px;font-weight:800;color:var(--gold);font-variant-numeric:tabular-nums;min-width:2ch;text-align:right}
.sw{display:flex;justify-content:space-between;align-items:center;gap:12px}
.toggle{position:relative;width:54px;height:32px;flex:none}
.toggle input{opacity:0;width:100%;height:100%;margin:0;position:absolute;cursor:pointer;z-index:1}
.toggle span{position:absolute;inset:0;border-radius:99px;background:#2a3657;transition:.2s}
.toggle span:after{content:"";position:absolute;width:24px;height:24px;left:4px;top:4px;border-radius:50%;background:#fff;transition:.2s}
.toggle input:checked+span{background:var(--ok)}.toggle input:checked+span:after{transform:translateX(22px)}
.linkbtn{background:none;color:var(--mut);min-height:0;padding:10px 0 0;font-weight:500;font-size:14px;text-decoration:underline;width:auto}
.modal{position:fixed;inset:0;background:#000a;display:flex;align-items:flex-end;justify-content:center;z-index:9;padding:16px}
.modal .card{width:100%;max-width:420px;text-align:center}
.modal img.hero{width:96px;height:96px;border-radius:16px;border:2px solid var(--gold);margin:4px auto 10px;display:block}
.sheet .card{max-width:560px;text-align:left;max-height:calc(100vh - 32px);overflow:auto;overscroll-behavior:contain}
.sheet .sw{margin-bottom:10px}
#modal{z-index:11}
.toast{position:fixed;left:50%;bottom:calc(env(safe-area-inset-bottom) + 20px);transform:translateX(-50%);background:#2a1418;border:1px solid var(--bad);color:#ffd7d9;padding:12px 18px;border-radius:12px;z-index:10;font-size:14px;max-width:calc(100vw - 32px)}
.empty{color:var(--mut);font-size:14px;padding:12px 0}
a.btn{display:flex;align-items:center;justify-content:center;text-decoration:none;font-weight:750;border-radius:14px;min-height:56px;width:100%;padding:0 16px}
.qr{background:#fff;border-radius:14px;padding:10px;width:min(240px,70vw);aspect-ratio:1;margin:14px auto 8px}
.qr:empty{display:none}
.inv{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:8px 0;border-top:1px solid var(--line)}
.inv:first-child{border-top:0}.inv .row{margin:0;flex:0 0 auto;gap:6px}.inv .mut{margin:2px 0 0}
.col2{display:flex;flex-direction:column;gap:8px;margin-top:10px}
.steps{text-align:left}.steps .mut{margin:0 0 10px}
.seg{display:flex;gap:6px;margin:4px 0 12px}.seg button{flex:1;min-height:40px;padding:8px;font-size:14px;border-radius:11px;background:#1c2744;color:var(--mut)}
.seg button.on{background:var(--gold);color:#1a1405}
.warn{background:#2a2414;border:1px solid var(--gold);color:#f3e2bd;border-radius:12px;padding:10px 12px;font-size:13px;text-align:left}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{background:#1c2744;color:var(--txt);border:1px solid var(--line);border-radius:99px;padding:8px 12px;font-size:13px;font-weight:600;min-height:0;width:auto}
.chip.sel{background:var(--gold);color:#1a1405;border-color:var(--gold)}
.me-card{display:flex;gap:14px;align-items:center}
#meIcon{flex:none}#meIcon img,#meIcon .e{width:72px;height:72px;border-radius:14px;border:2px solid var(--gold);background:var(--card2);display:block}
.tools{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:14px}
.tool{background:#1c2744;color:var(--txt);border-radius:12px;padding:10px 6px;min-height:64px;font-size:12px;font-weight:600;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:5px}
.tool img{width:26px;height:26px;border-radius:6px}
.tool .ic{display:flex;gap:4px}
.swaps{display:flex;flex-direction:column;gap:8px;margin-top:10px}
.swap{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;background:var(--card2);border:1px solid var(--line);border-radius:12px;padding:8px}
.swap img,.swap .e{width:40px;height:40px;border-radius:9px;flex:none;background:var(--card)}
.swap .t{flex:1 1 150px;min-width:0;font-size:14px}
.incoming{border-color:var(--ok);background:#12261c}
.tags{display:flex;flex-wrap:wrap;gap:6px}.tags .tag{margin-bottom:8px}
.tag.side.first{color:#7fb2ff;border-color:#3b82f666}
.tag.side.last{color:#ff8a8a;border-color:#e5484d66}
.swapcols{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.swapcols.one{grid-template-columns:1fr}
.colh{font-size:11px;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin:0 0 6px}
.srow{display:flex;align-items:center;gap:6px;min-height:38px;padding:3px 0;border-top:1px solid var(--line)}
.srow:first-of-type{border-top:0}
.srow .lb{flex:1;min-width:38px;font-size:14px;font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.srow.me .lb{color:var(--gold)}
.srow .lb small{font-weight:500;color:var(--mut)}
.srow button{min-height:32px;padding:5px 9px;font-size:12px;border-radius:9px;width:auto;flex:none}
.srow button.x{padding:5px 8px}
.srow .none{font-size:12px;color:var(--mut);padding:0 6px}
.qslots{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.qslot{background:var(--card2);border:1px solid var(--line);border-radius:14px;padding:10px;text-align:center}
.qslot img,.qslot .e{width:64px;height:64px;border-radius:12px;margin:0 auto 6px;display:block;background:var(--card);border:2px solid var(--line);cursor:pointer}
.qslot .chips{justify-content:center;margin-top:8px}
.rp{display:flex;align-items:center;gap:10px;padding:10px;border:1px solid var(--line);border-radius:12px;background:var(--card2);margin-bottom:8px;cursor:pointer}
.rp.cur{border-color:var(--gold)}
.rp img{width:34px;height:34px;border-radius:50%;background:#0006}
.rp .sub{width:22px;height:22px}
.rp .t{flex:1;min-width:0;font-size:14px}
.perkrow{display:flex;gap:8px;justify-content:center;margin:6px 0}
.perk{width:46px;height:46px;border-radius:50%;border:2px solid transparent;background:#0006;padding:3px;cursor:pointer;opacity:.45}
.perk.ks{width:58px;height:58px}
.perk.shard{width:34px;height:34px}
.perk.sel{border-color:var(--gold);opacity:1}
.perk img{width:100%;height:100%;display:block;border-radius:50%}
.styles{display:flex;gap:8px;justify-content:center;margin:6px 0 10px}
.style{width:42px;height:42px;border-radius:50%;padding:4px;border:2px solid var(--line);cursor:pointer;opacity:.55;background:#0006}
.style.sel{border-color:var(--gold);opacity:1}
.style img{width:100%;height:100%}
.spellgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(64px,1fr));gap:8px}
.spell{text-align:center;font-size:11px;color:var(--mut);cursor:pointer;border:2px solid transparent;border-radius:12px;padding:4px}
.spell img{width:100%;aspect-ratio:1;border-radius:10px;display:block;margin-bottom:3px}
.spell.sel{border-color:var(--gold);color:var(--txt)}
.skins{display:grid;grid-template-columns:repeat(auto-fill,minmax(110px,1fr));gap:8px}
.skin{border:2px solid transparent;border-radius:12px;overflow:hidden;font-size:12px;color:var(--mut);cursor:pointer;background:var(--card2)}
.skin img{width:100%;aspect-ratio:.6;object-fit:cover;display:block}
.skin span{display:block;padding:5px 6px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.skin.sel{border-color:var(--gold);color:var(--txt)}.skin.off{opacity:.35;cursor:default}
.dslot{display:flex;gap:10px;margin-bottom:12px}
.dslot button{flex:1}
[hidden]{display:none!important}
body.pc{max-width:480px}
body.pc .layout{display:flex!important;flex-direction:column;gap:12px}
body.pc .col{display:contents!important}
@media (min-width:900px){
  body{padding-left:28px;padding-right:28px}
  .layout{display:grid;grid-template-columns:minmax(0,1fr) 380px;align-items:start;gap:16px}
  .col{display:flex;flex-direction:column;gap:16px}
  .grid{grid-template-columns:repeat(auto-fill,minmax(88px,1fr));max-height:calc(100vh - 300px);gap:10px}
  .ch{font-size:12px}
  .modal{align-items:center}
}
</style></head><body>
<header><h1>RIFT REMOTE</h1><span id="conn" class="pill">conectando…</span></header>

<main class="layout">
 <div class="col">
  <section id="getIos" class="card o1" hidden>
    <div class="sw"><div><b>Use como app no iPhone</b><p class="mut">Toque em <b>Compartilhar</b> <span aria-hidden="true">⬆︎</span> na barra do Safari e depois em <b>Adicionar à Tela de Início</b>. O Rift Remote abre em tela cheia pelo ícone.</p></div></div>
    <div class="row"><button class="ghost" id="getIosNo">Entendi</button></div></section>
  <section id="getApp" class="card o1" hidden>
    <div class="sw"><div><b>App Rift Remote para Android</b><p class="mut">Avisa com a tela bloqueada e deixa aceitar pela notificação.</p></div></div>
    <div class="row"><a class="btn gold" id="getAppLink" href="/download/rift-remote.apk" download>Baixar app Android</a>
      <button class="ghost" id="getAppNo" style="flex:0 0 34%">Agora não</button></div></section>
  <section id="offline" class="card o1" hidden><p class="big">Cliente do LoL fechado</p>
    <p class="mut">Abra o League of Legends no PC. Esta tela atualiza sozinha.</p></section>

  <section id="menu" class="card o1" hidden><p class="big">Cliente aberto</p>
    <p class="mut" id="menuSub">Crie um lobby no cliente para buscar partida daqui.</p></section>

  <section id="lobby" class="card o1" hidden><span class="tag" id="lobbyMode" hidden></span><p class="big">No lobby</p>
    <p class="mut" id="lobbySub">Pronto para buscar partida.</p>
    <div id="posBox" hidden>
      <h3>Rota principal</h3><div class="chips" id="pos1"></div>
      <h3>Rota secundária</h3><div class="chips" id="pos2"></div>
    </div>
    <div id="slotsBox" hidden>
      <h3>Seus campeões (Jogo Dinâmico)</h3>
      <div class="qslots" id="qslots"></div>
    </div>
    <div class="row"><button class="gold" id="find">Buscar partida</button><button class="ghost" id="cancel">Cancelar busca</button></div></section>

  <section id="queue" class="card o1" hidden><p class="big">Procurando partida…</p>
    <p class="mut" id="queueSub"></p>
    <div class="row"><button class="ghost" id="cancel2">Cancelar</button></div></section>

  <section id="rc" class="card o1" hidden><p class="big">Partida encontrada!</p>
    <p class="mut" id="rcSub"></p>
    <div class="row" id="rcBtns"><button class="ok pulse" id="acc">Aceitar</button><button class="bad" id="dec" style="flex:0 0 38%">Recusar</button></div></section>

  <div id="turnBanner" class="turn o1" role="alert" hidden><span id="turnTxt">Sua vez de escolher!</span><span class="tt" id="turnTime"></span></div>
  <section id="csHead" class="card o1" hidden>
    <div class="tags"><span class="tag" id="csMode" hidden></span><span class="tag side" id="csSide" hidden></span></div>
    <div class="sw"><div><p class="big" id="csTitle"></p><p class="mut" id="csSub"></p></div><div class="timer" id="timer"></div></div>
    <button class="linkbtn" id="swapHint" hidden>🔄 Você recebeu um pedido de troca · ver</button></section>

  <section id="pickPanel" class="card o2" hidden>
    <p class="mut" id="pickNote" hidden style="margin-bottom:10px"></p>
    <input type="search" id="q" placeholder="Buscar campeão…" autocomplete="off" enterkeyhint="search">
    <div class="grid" id="grid"></div>
    <div class="row" id="lockRow"><button class="ghost" id="rnd" style="flex:0 0 auto;width:auto;padding:0 16px">🎲 Aleatório</button><button class="gold" id="lock" disabled>Confirmar</button></div></section>

  <section id="benchPanel" class="card o2" hidden>
    <div class="sw"><h3 style="margin:0">Banco · toque para trocar</h3><span style="display:flex;gap:6px"><button class="ghost sm" id="benchRnd" hidden>🎲 Aleatório</button><button class="ghost sm" id="reroll" hidden></button></span></div>
    <p class="mut" id="benchNote" style="margin:6px 0 10px"></p>
    <div class="grid few" id="bench"></div></section>

  <section id="invites" class="card o0" hidden><h3 style="margin-top:0">Convites para jogar</h3><div id="invList"></div></section>
  <section id="ig" class="card o1" hidden><p class="big" id="igT"></p><p class="mut" id="igS"></p>
    <div class="row" id="igRow" hidden><button class="gold" id="igBtn"></button></div></section>
 </div>
 <div class="col">
  <!-- Ordem da seleção: escolhas dos campeões (acima e aqui), sua escolha, solicitações de troca. -->
  <section id="teamPanel" class="card o3" hidden>
    <h3 id="teamT">Seu time</h3><div class="team" id="team"></div>
    <div id="enemyBox"><h3>Time inimigo</h3><div class="team" id="enemy"></div></div>
    <div class="bansRow" id="bansBox"><div><h3>Seus bans</h3><div class="bans" id="bansMine"></div></div>
      <div style="text-align:right"><h3>Bans inimigos</h3><div class="bans" id="bansTheirs" style="justify-content:flex-end"></div></div></div>
  </section>
  <section id="mePanel" class="card o4" hidden>
    <h3>Sua escolha</h3>
    <div class="me-card"><div id="meIcon"></div><div style="min-width:0"><p class="big" id="meName" style="font-size:19px"></p><p class="mut" id="meSub"></p></div></div>
    <div class="tools">
      <button class="tool" id="tSpells" hidden><span class="ic" id="tSpellsIc"></span>Feitiços</button>
      <button class="tool" id="tSkin" hidden><span class="ic">🎨</span>Skin</button>
      <button class="tool" id="tRunes" hidden><span class="ic" id="tRunesIc"></span><span id="tRunesT">Runas</span></button>
    </div>
  </section>
  <section id="swapPanel" class="card o5" hidden>
    <h3 style="margin-top:0">Solicitações de troca</h3>
    <div class="swaps" id="swapsIn"></div>
    <div class="swapcols" id="swapCols">
      <div id="swapLaneCol"><p class="colh">Rota</p><div id="swapLane"></div></div>
      <div id="swapPickCol"><p class="colh">Ordem de escolha</p><div id="swapPick"></div></div>
    </div>
    <div class="swaps" id="swapsOut"></div></section>
  <section class="card o6">
    <div class="sw"><div><b>Aceitar automaticamente</b><p class="mut">Aceita a partida assim que ela é encontrada.</p></div>
      <label class="toggle"><input type="checkbox" id="auto" aria-label="Aceitar automaticamente"><span></span></label></div>
    <button class="linkbtn" id="testAlert">Testar som e vibração</button>
  </section>
  <section class="card o6" id="updCard" hidden>
    <div class="sw"><div><b>Atualizações</b><p class="mut" id="updTxt">Versão __VERSION__ instalada.</p></div></div>
    <div class="col2"><button class="ghost" id="updCheck">Procurar atualização</button>
      <button class="gold" id="updGo" hidden></button></div>
  </section>
  <section class="card o6" id="pairCard">
    <div class="sw"><div><b>Usar no celular</b><p class="mut">iPhone ou Android: pelo navegador. Android: também pelo app, que avisa com a tela bloqueada.</p></div></div>
    <div class="col2"><button class="ghost" id="pairBtn">Conectar celular (Navegador)</button>
      <button class="ghost" id="pairApkBtn">Conectar celular (APK)</button></div>
  </section>
 </div>
</main>

<div id="modal" class="modal" hidden><div class="card">
  <img id="mImg" class="hero" alt=""><p class="big" id="mTitle"></p><p class="mut" id="mText">Essa ação não pode ser desfeita.</p>
  <div class="row"><button class="ghost" id="mNo">Voltar</button><button class="gold" id="mYes">Confirmar</button></div></div></div>
<div id="sheet" class="modal sheet" hidden><div class="card">
  <div class="sw"><p class="big" id="shTitle" style="margin:0"></p><button class="ghost sm" id="shClose">Fechar</button></div>
  <div id="shBody"></div></div></div>
<div id="pair" class="modal" hidden><div class="card">
  <p class="big" id="pairT">Conectar celular</p>
  <div id="pairWeb" class="steps">
    <p class="mut">Com o celular no mesmo Wi-Fi do PC, aponte a <b>câmera</b> para o código e abra o link
    (no <b>Safari</b> do iPhone ou no <b>Chrome</b> do Android).</p>
    <p class="mut"><b>Para ficar como app:</b><br>
    • iPhone: toque em <b>Compartilhar</b> <span aria-hidden="true">⬆︎</span> → <b>Adicionar à Tela de Início</b>.<br>
    • Android: menu <b>⋮</b> → <b>Adicionar à tela inicial</b>.</p></div>
  <div id="pairApk" class="steps" hidden>
    <div class="seg"><button id="apkS1" class="on">1 · Baixar o app</button><button id="apkS2">2 · Parear</button></div>
    <p class="mut" id="apkTxt1">Aponte a câmera do Android para o código, baixe e instale o <b>rift-remote.apk</b>
    (se o celular pedir, permita instalar apps desta fonte). Depois toque em <b>2 · Parear</b>.</p>
    <p class="mut" id="apkTxt2" hidden>Com o app instalado, aponte a <b>câmera</b> do celular para este código e toque no link:
    o <b>Rift Remote</b> abre e pareia sozinho. (Ou, no app, toque em <b>Ler QR code</b>.)</p>
    <p class="paired" id="apkOk" hidden>✓ Celular pareado!</p>
    <p class="warn" id="apkNone" hidden>Esta versão do Rift Remote não trouxe o APK. Use <b>Conectar celular (Navegador)</b>.</p></div>
  <div id="pairQr" class="qr"></div>
  <p class="mut" id="pairUrl" style="word-break:break-all;font-size:12px"></p>
  <p class="warn" id="pairWarn" hidden>Sua rede está marcada como <b>Pública</b> no Windows, e o firewall pode bloquear o celular. No PC: Configurações → Rede e Internet → clique na sua rede → <b>Rede privada</b>.</p>
  <div class="row"><button class="ghost" id="pairClose">Fechar</button></div></div></div>
<div id="toast" class="toast" hidden></div>

<script>
'use strict';
const PAGE_ID = '__PAGE_ID__';
const $ = s => document.querySelector(s);
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const POS = {top:'Topo', jungle:'Selva', middle:'Meio', bottom:'Atirador', utility:'Suporte', fill:'Qualquer'};
const LANES = ['TOP','JUNGLE','MIDDLE','BOTTOM','UTILITY'];
const VIEW = {None:'menu', Lobby:'lobby', Matchmaking:'queue', ReadyCheck:'rc', ChampSelect:'cs',
  GameStart:'ig', InProgress:'ig', Reconnect:'ig', WaitingForStats:'end', PreEndOfGame:'end', EndOfGame:'end'};
const CARDS = ['invites','offline','menu','lobby','queue','rc','turnBanner','csHead','swapPanel','pickPanel','benchPanel','mePanel','teamPanel','ig'];
const KIND = {draft:'Escolha alternada', blind:'Escolha às cegas', aram:'ARAM', mayhem:'ARAM: Desordem', arena:'Arena',
  classicrift:'Rift Clássico', swiftplay:'Jogo Dinâmico', classic:"Summoner's Rift", other:''};
const SWAP_TXT = {trade:'Trocar de campeão', pickOrder:'Trocar a ordem de escolha', position:'Trocar de rota'};
let selAid = null, S = null, gotAt = 0, champs = {}, list = [], sel = 0, gridKey = '', alerted = new Set(), lastPhase = '', audio = null, ws = null;
let owned = null, sheetOn = '', perkInfo = {}, styleInfo = {};
// Modo PC (janela do Rift Remote no computador): só configurações e "Conectar celular".
// Fica salvo na aba para valer também depois de recarregar (ex.: atualização do app).
let PC = false;
try { if (location.hash === '#pc'){ sessionStorage.setItem('rr.view', 'pc'); history.replaceState(null, '', '/'); }
  PC = sessionStorage.getItem('rr.view') === 'pc'; } catch(e) { PC = location.hash === '#pc'; }
if (PC) document.body.classList.add('pc');

function toast(msg){ const t = $('#toast'); t.textContent = msg; t.hidden = false; clearTimeout(toast.h); toast.h = setTimeout(() => { t.hidden = true; }, 2800); }

async function api(path, body){
  try {
    const opt = body === undefined ? {} : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)};
    const r = await fetch(path, opt);
    if (r.status === 401){ location.reload(); return null; }
    let j = null; try { j = await r.json(); } catch(e) {}
    if (!r.ok){ toast((j && j.error) ? j.error : 'Falha (' + r.status + ')'); return null; }
    if (j && j.ok === false && j.status) toast('O cliente recusou (' + j.status + ')');
    return j;
  } catch(e){ toast('Sem conexão com o PC'); return null; }
}

async function loadChamps(){
  const l = await api('/api/champs');
  if (!l || !l.length) return false;
  list = l.slice().sort((a, b) => a.name.localeCompare(b.name, 'pt-BR'));
  champs = {}; for (const c of l) champs[c.id] = c.name;
  gridKey = '';
  return true;
}

function unlockAudio(){
  try { if (!audio){ const A = window.AudioContext || window.webkitAudioContext; if (A) audio = new A(); }
    if (audio && audio.state === 'suspended') audio.resume(); } catch(e) {}
}
function beep(){
  try { if (!audio) return; const o = audio.createOscillator(), g = audio.createGain();
    o.frequency.value = 880; g.gain.value = 0.25; o.connect(g); g.connect(audio.destination);
    const t = audio.currentTime; o.start(t); o.stop(t + 0.18);
    const o2 = audio.createOscillator(); o2.frequency.value = 1175; o2.connect(g); o2.start(t + 0.24); o2.stop(t + 0.42);
  } catch(e) {}
}
function alertUser(key){
  if (!key || alerted.has(key)) return;
  alerted.add(key);
  if (navigator.vibrate) navigator.vibrate([220, 100, 220, 100, 220]);
  beep();
}

const asset = p => p ? '/api/asset?p=' + encodeURIComponent(p) : '';
const img = (p, cls) => p ? '<img src="' + asset(p) + '" alt=""' + (cls ? ' class="' + cls + '"' : '') + '>' : '';
const icon = id => id > 0 ? '<img src="/api/icon/' + id + '" alt="" loading="lazy">' : '<div class="e"></div>';
function slot(id, cls, label){ return '<div class="slot ' + cls + '">' + icon(id) + esc(label) + '</div>'; }
function fmt(sec){ sec = Math.max(0, Math.round(sec)); return Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0'); }
const cname = id => id > 0 ? (champs[id] || ('#' + id)) : id === -3 ? 'Bravura' : '';
const pickRandom = a => a.length ? a[Math.floor(Math.random() * a.length)] : 0;

function show(ids){ for (const id of CARDS) $('#' + id).hidden = ids.indexOf(id) < 0; }

function render(){
  if (!S) return;
  $('#conn').textContent = S.connected ? 'conectado' : 'LoL fechado';
  $('#conn').classList.toggle('on', !!S.connected);
  $('#auto').checked = !!S.autoAccept;
  if (PC){ show([]); return; }
  if (S.phase !== lastPhase){ alerted.clear(); lastPhase = S.phase; if (sheetOn) closeSheet(); }
  if (!S.connected){ show(['offline']); return; }
  const v = VIEW[S.phase] || 'menu';
  renderInvites();
  if (v === 'menu'){ show(['menu']); $('#menuSub').textContent = S.phase === 'None' ? 'Crie um lobby no cliente para buscar partida daqui.' : 'Fase atual: ' + S.phase; }
  else if (v === 'lobby') renderLobby(S.lobby);
  else if (v === 'queue') show(['queue']);
  else if (v === 'rc') renderRC();
  else if (v === 'cs') renderCS(S.champSelect);
  else { show(['ig']);
    const rec = S.phase === 'Reconnect';
    $('#igT').textContent = rec ? 'Você saiu da partida' : v === 'ig' ? 'Partida em andamento' : 'Fim de jogo';
    $('#igS').textContent = rec ? 'A partida continua. Toque para voltar a ela.'
      : v === 'ig' ? 'Boa partida! Esta tela volta sozinha quando ela acabar.' : 'Volte para o lobby com o mesmo grupo e busque outra partida.';
    $('#igRow').hidden = !(rec || S.postGame);
    $('#igBtn').textContent = rec ? 'Reconectar' : 'Jogar de novo';
    $('#igBtn').disabled = false;
    $('#igBtn').onclick = async () => {
      $('#igBtn').disabled = true;
      const r = await api(rec ? '/api/reconnect' : '/api/play-again', {});
      if (!r || !r.ok){ $('#igBtn').disabled = false; if (r && !r.status) toast('O cliente não aceitou agora; tente de novo em instantes.'); }
      else if (rec) toast('Reconectando…');
    }; }
  // Convites aparecem em cima de qualquer tela (menos durante a seleção e a partida).
  const showInv = (S.invites || []).length && ['cs', 'ig', 'rc'].indexOf(v) < 0;
  $('#invites').hidden = !showInv;
}

function renderInvites(){
  const inv = S.invites || [];
  $('#invList').innerHTML = inv.map(i => '<div class="inv"><div><b>' + esc(i.from) + '</b> te convidou' +
    (i.queue ? '<p class="mut">' + esc(i.queue) + '</p>' : '') + '</div><div class="row">' +
    '<button class="ok sm" data-inv="' + esc(i.id) + '" data-acc="1">Aceitar</button>' +
    '<button class="ghost sm" data-inv="' + esc(i.id) + '">Recusar</button></div></div>').join('');
  for (const i of inv) alertUser('inv' + i.id);
}
$('#invList').addEventListener('click', e => {
  const b = e.target.closest('[data-inv]'); if (!b) return;
  b.disabled = true;
  api('/api/invite', {id:b.dataset.inv, accept:!!b.dataset.acc});
});

// ---------------- lobby ----------------
function chips(el, values, cur, onPick, labels){
  el.innerHTML = values.map(v => '<button class="chip' + (v === cur ? ' sel' : '') + '" data-v="' + v + '">' + esc((labels || POS)[v.toLowerCase()] || v) + '</button>').join('');
  el.onclick = e => { const b = e.target.closest('.chip'); if (b) onPick(b.dataset.v); };
}

function renderLobby(l){
  show(['lobby']);
  $('#lobbyMode').hidden = !l || !l.name; if (l) $('#lobbyMode').textContent = l.name;
  const pos = !!(l && l.showPositions && !l.quickPlay && !l.custom);
  $('#posBox').hidden = !pos;
  $('#slotsBox').hidden = !(l && l.quickPlay);
  $('#lobbySub').textContent = !l ? 'Pronto para buscar partida.' : l.quickPlay ? 'Escolha seus campeões e rotas antes de buscar.'
    : pos ? 'Escolha suas rotas e busque a partida.' : (l.kind === 'arena' ? 'Arena: você joga em dupla.' : 'Pronto para buscar partida.');
  if (pos){
    const p = l.positions, all = LANES.concat(['FILL']);
    chips($('#pos1'), all, p.first, v => api('/api/positions', {first:v, second:v === 'FILL' ? 'UNSELECTED' : (p.second === v ? 'UNSELECTED' : p.second)}));
    chips($('#pos2'), all.filter(x => x !== p.first), p.second, v => api('/api/positions', {first:p.first, second:v}));
    const noSecond = p.first === 'FILL';
    $('#pos2').hidden = noSecond; $('#pos2').previousElementSibling.hidden = noSecond;
  }
  if (l && l.quickPlay) renderSlots(l.slots || []);
}

function renderSlots(slots){
  const s = [0, 1].map(i => slots[i] || {championId:0, position:'UNSELECTED'});
  $('#qslots').innerHTML = s.map((x, i) => '<div class="qslot" data-i="' + i + '"><div data-pick="' + i + '">' + icon(x.championId) + '</div><b style="font-size:13px">' +
    esc(x.championId ? cname(x.championId) : 'Escolher campeão') + '</b><div class="chips" data-lanes="' + i + '">' +
    LANES.map(v => '<button class="chip' + (v === x.position ? ' sel' : '') + '" data-v="' + v + '">' + POS[v.toLowerCase()] + '</button>').join('') + '</div></div>').join('');
  $('#qslots').onclick = e => {
    const pick = e.target.closest('[data-pick]'), lane = e.target.closest('.chip');
    if (pick){ const i = +pick.dataset.pick; pickChampion('Campeão do slot ' + (i + 1), cid => api('/api/slots', {index:i, championId:cid, position:s[i].position})); }
    else if (lane){ const i = +lane.parentNode.dataset.lanes; api('/api/slots', {index:i, championId:s[i].championId, position:lane.dataset.v}); }
  };
}

async function pickChampion(title, done){
  if (!owned){ owned = await api('/api/owned'); if (!owned) return; }
  const have = new Set(owned);
  openSheet('champ', title, '<div class="row" style="margin:0 0 10px"><input type="search" id="pq" placeholder="Buscar campeão…" autocomplete="off" style="flex:1;margin:0"><button class="ghost" id="pRnd" style="flex:0 0 auto;width:auto;padding:0 14px">🎲</button></div><div class="grid" id="pgrid"></div>');
  $('#pRnd').onclick = () => { const id = pickRandom(list.filter(x => have.has(x.id) && !x.classic).map(x => x.id)); if (id){ closeSheet(); done(id); } };
  const draw = () => {
    const q = $('#pq').value.trim().toLowerCase();
    $('#pgrid').innerHTML = list.filter(x => have.has(x.id) && !x.classic && (!q || x.name.toLowerCase().indexOf(q) >= 0))
      .map(x => '<div class="ch" data-id="' + x.id + '"><img loading="lazy" src="/api/icon/' + x.id + '" alt="">' + esc(x.name) + '</div>').join('') || '<div class="empty">Nenhum campeão.</div>';
  };
  $('#pq').oninput = draw; draw();
  $('#pgrid').onclick = e => { const el = e.target.closest('.ch'); if (el){ closeSheet(); done(+el.dataset.id); } };
}

// ---------------- partida encontrada ----------------
function renderRC(){
  show(['rc']);
  const r = S.readyCheck || {}, done = r.response === 'Accepted' || r.response === 'Declined';
  $('#rcSub').textContent = r.response === 'Accepted' ? 'Você aceitou. Aguardando os outros jogadores…'
    : r.response === 'Declined' ? 'Você recusou a partida.' : 'Toque para aceitar antes que o tempo acabe.';
  $('#rcBtns').hidden = done;
  if (!done) alertUser('rc');
}

// ---------------- seleção de campeões ----------------
function renderCS(c){
  if (!c){ show(['csHead']); $('#csMode').hidden = true; $('#csTitle').textContent = 'Seleção de campeões'; $('#csSub').textContent = 'Carregando…'; $('#swapsIn').innerHTML = ''; return; }
  const m = c.mine, plan = !m && c.intent, kind = (c.mode && c.mode.kind) || 'other';
  const benchOn = !!c.bench;
  const cards = ['csHead', 'teamPanel'];
  if (m) cards.push('turnBanner');
  if (m || plan) cards.push('pickPanel');
  if (benchOn || (c.reroll && c.reroll.allowed)) cards.push('benchPanel');
  if (c.me.championId || c.me.hover || c.spellOptions.length || c.runes) cards.push('mePanel');
  show(cards);

  const modeName = (c.mode && c.mode.name) || KIND[kind] || '';
  $('#csMode').hidden = !modeName;
  $('#csMode').textContent = modeName + (KIND[kind] && KIND[kind] !== modeName && (kind === 'draft' || kind === 'blind') ? ' · ' + KIND[kind] : '');
  const fp = c.firstPick;
  $('#csSide').hidden = fp !== true && fp !== false;
  $('#csSide').textContent = fp ? 'Seu time escolhe primeiro' : 'Seu time escolhe por último';
  $('#csSide').classList.toggle('first', fp === true); $('#csSide').classList.toggle('last', fp === false);

  renderTeam(c, kind);
  renderSwaps(c);
  renderMe(c);
  renderBench(c);

  if (m || plan){
    const ban = m && m.type === 'ban';
    const aidNow = m ? m.id : 'i' + c.intent.actionId;
    if (aidNow !== selAid){ selAid = aidNow; sel = 0; if ($('#q').value) $('#q').value = ''; }
    if (m && m.championId) sel = m.championId;
    if (plan && c.intent.championId) sel = c.intent.championId;
    $('#csTitle').textContent = plan ? 'Planejamento' : ban ? 'Sua vez de banir' : 'Sua vez de escolher';
    if (m){ $('#turnTxt').textContent = ban ? 'Sua vez de banir!' : 'Sua vez de escolher!'; $('#turnBanner').classList.toggle('ban', ban); }
    $('#csSub').textContent = plan ? (sel ? 'Intenção: ' + cname(sel) + ' (os aliados veem)' : 'Mostre ao time o que pretende jogar')
      : sel ? 'Selecionado: ' + cname(sel) : 'Toque em um campeão';
    $('#lockRow').hidden = false;
    $('#lock').hidden = !!plan;
    $('#rnd').hidden = !c.available.length;
    $('#rnd').textContent = ban ? '🎲 Ban aleatório' : '🎲 Aleatório';
    $('#lock').textContent = ban ? 'Confirmar ban' : 'Confirmar escolha';
    $('#lock').disabled = !sel;
    const note = c.subset ? 'O jogo sorteou estas opções para você. Escolha uma.' : plan ? 'Ainda não é sua vez: tocar só declara a intenção.' : '';
    $('#pickNote').hidden = !note; $('#pickNote').textContent = note;
    $('#q').hidden = c.available.length > 0 && c.available.length <= 12;
    $('#grid').classList.toggle('few', c.available.length > 0 && c.available.length <= 12);
    drawGrid();
    if (m) alertUser('turn' + m.id);
  } else {
    sel = 0; gridKey = '';
    const sp = {PLANNING:'Planejamento', BAN_PICK:'Bans e escolhas', FINALIZATION:'Finalização', GAME_STARTING:'Iniciando partida'};
    $('#csTitle').textContent = 'Seleção de campeões';
    let sub = (sp[c.subPhase] || c.subPhase || '');
    if (benchOn) sub = c.me.championId ? 'Troque com o banco ou peça troca a um aliado.' : 'Aguardando o sorteio…';
    else if (c.subPhase === 'FINALIZATION') sub = 'Ajuste feitiços, skin e runas.';
    else sub += ' · aguarde sua vez';
    $('#csSub').textContent = sub;
  }
}

function renderTeam(c, kind){
  $('#teamT').textContent = kind === 'arena' ? 'Sua dupla' : 'Seu time';
  $('#team').style.gridTemplateColumns = 'repeat(' + Math.max(c.myTeam.length, kind === 'arena' ? 2 : 5) + ',1fr)';
  $('#team').innerHTML = c.myTeam.map(p => {
    const id = p.championId || p.intent, label = p.me ? 'Você' : (id > 0 ? cname(id) : (POS[p.pos] || ''));
    return slot(id, (p.me ? 'me ' : '') + (!p.championId && p.intent ? 'intent' : ''), label);
  }).join('');
  const their = c.theirTeam || [];
  $('#enemyBox').hidden = !their.length && (kind === 'arena' || kind === 'mayhem' || kind === 'aram');
  $('#enemy').innerHTML = (their.length ? their : [0,0,0,0,0]).map(id => slot(id, '', cname(id))).join('');
  $('#bansBox').hidden = !c.bans.enabled && !c.bans.mine.length && !c.bans.theirs.length;
  const bans = a => a.length ? a.map(id => '<img src="/api/icon/' + id + '" alt="' + esc(cname(id)) + '" title="' + esc(cname(id)) + '">').join('') : '<span class="mut">—</span>';
  $('#bansMine').innerHTML = bans(c.bans.mine); $('#bansTheirs').innerHTML = bans(c.bans.theirs);
}

const LANE_SHORT = {top:'Top', jungle:'JG', middle:'Mid', bottom:'Adc', utility:'Sup'};
const LANE_ORDER = ['top', 'jungle', 'middle', 'bottom', 'utility'];
function swapBtn(s){
  if (!s || s.state === 'BUSY') return '<span class="none">—</span>';
  const d = ' data-kind="' + s.kind + '" data-id="' + s.id + '"';
  if (s.state === 'RECEIVED') return '<button class="ok"' + d + ' data-verb="accept">Aceitar</button><button class="ghost x"' + d + ' data-verb="decline" aria-label="Recusar">✕</button>';
  if (s.state === 'SENT') return '<button class="ghost"' + d + ' data-verb="cancel" title="Pedido enviado">Cancelar</button>';
  return '<button class="gold"' + d + ' data-verb="request">Pedir troca</button>';
}
function renderSwapPanel(c){
  const pos = c.swaps.filter(s => s.kind === 'position'), pick = c.swaps.filter(s => s.kind === 'pickOrder');
  const on = pos.length > 0 || pick.length > 0;
  $('#swapCols').hidden = !on;
  if (!on) return false;
  const find = (list, cell) => list.find(s => s.cell === cell);
  const row = (label, me, s) => '<div class="srow' + (me ? ' me' : '') + '"><span class="lb">' + label + (me ? ' <small>· você</small>' : '') + '</span>' + (me ? '' : swapBtn(s)) + '</div>';
  // Rota: um por lane (Top, JG, Mid, Adc, Sup), na ordem do mapa.
  const team = c.myTeam.slice().sort((a, b) => LANE_ORDER.indexOf(a.pos) - LANE_ORDER.indexOf(b.pos));
  $('#swapLaneCol').hidden = !pos.length;
  $('#swapLane').innerHTML = team.map(p => row(LANE_SHORT[p.pos] || POS[p.pos] || 'Aliado', p.me, find(pos, p.cell))).join('');
  // Ordem de escolha: #1 a #5.
  const byCell = {}; for (const p of c.myTeam) byCell[p.cell] = p;
  const order = (c.pickOrder && c.pickOrder.length ? c.pickOrder : c.myTeam.map(p => p.cell));
  $('#swapPickCol').hidden = !pick.length;
  $('#swapPick').innerHTML = order.map((cell, i) => row('#' + (i + 1), !!(byCell[cell] || {}).me, find(pick, cell))).join('');
  $('#swapCols').classList.toggle('one', !pos.length || !pick.length);
  const inc = pos.concat(pick).filter(s => s.state === 'RECEIVED');
  if (inc.length) alertUser('swap' + inc.map(s => s.kind + s.id).join(','));
  return true;
}

// Cartão "Solicitações de troca" (último da seleção): pedidos recebidos, rota/ordem e troca de campeão.
function renderSwaps(c){
  const cols = renderSwapPanel(c);
  const byCell = {}; for (const p of c.myTeam) byCell[p.cell] = p;
  const row = (s, cls, text, btns) => {
    const p = byCell[s.cell] || {};
    return '<div class="swap ' + cls + '">' + icon(p.championId || 0) + '<div class="t">' + text + '</div><div style="display:flex;gap:8px">' + btns + '</div></div>';
  };
  const b = (s, verb, label, color) => '<button class="' + color + ' sm" data-kind="' + s.kind + '" data-id="' + s.id + '" data-verb="' + verb + '">' + label + '</button>';
  const who = s => { const p = byCell[s.cell] || {}; return p.championId ? esc(cname(p.championId)) : (POS[p.pos] || 'aliado'); };
  const inc = c.swaps.filter(s => s.state === 'RECEIVED' && s.kind === 'trade');
  $('#swapsIn').innerHTML = inc.map(s => row(s, 'incoming', '<b>' + who(s) + '</b> quer ' + SWAP_TXT[s.kind].toLowerCase(),
    b(s, 'accept', 'Aceitar', 'ok') + b(s, 'decline', 'Recusar', 'ghost'))).join('');
  if (inc.length) alertUser('swap' + inc.map(s => s.kind + s.id).join(','));
  $('#swapsOut').innerHTML = c.swaps.filter(s => s.state !== 'RECEIVED' && s.kind === 'trade').map(s =>
    s.state === 'SENT' ? row(s, '', 'Pedido enviado para <b>' + who(s) + '</b>…', b(s, 'cancel', 'Cancelar', 'ghost'))
    : s.state === 'AVAILABLE' ? row(s, '', SWAP_TXT[s.kind] + ' com <b>' + who(s) + '</b>', b(s, 'request', 'Pedir', 'gold'))
    : '').join('');
  $('#swapPanel').hidden = !cols && !$('#swapsIn').innerHTML && !$('#swapsOut').innerHTML;
  $('#swapHint').hidden = !c.swaps.some(s => s.state === 'RECEIVED');
}
$('#swapHint').onclick = () => $('#swapPanel').scrollIntoView({block:'start', behavior:'smooth'});
// Tocar na faixa "Sua vez" leva à lista de campeões.
$('#turnBanner').onclick = () => $('#pickPanel').scrollIntoView({block:'start', behavior:'smooth'});
document.addEventListener('click', e => {
  const el = e.target.closest('button[data-verb]'); if (!el) return;
  api('/api/swap', {kind:el.dataset.kind, id:+el.dataset.id, verb:el.dataset.verb});
});

function spellIcon(id, c){ const o = c.spellOptions.find(x => x.id === id); return o ? img(o.icon) : ''; }

function renderMe(c){
  const me = c.me, cid = me.championId || me.hover || 0;
  $('#meIcon').innerHTML = icon(cid);
  $('#meName').textContent = cid ? cname(cid) : 'Sem campeão ainda';
  $('#meSub').textContent = (cid && !me.championId ? 'Não confirmado · ' : '') + (me.pos ? (POS[me.pos] || me.pos) : (c.mode && c.mode.name) || '');
  const sp = c.spellOptions.length > 0;
  $('#tSpells').hidden = !sp;
  if (sp) $('#tSpellsIc').innerHTML = spellIcon(me.spell1, c) + spellIcon(me.spell2, c);
  $('#tSkin').hidden = !c.skins;
  $('#tRunes').hidden = !c.runes;
  const rp = c.runePage;
  $('#tRunesT').textContent = rp && rp.name ? rp.name : 'Runas';
  $('#tRunesIc').innerHTML = rp && perkInfo[rp.keystone] ? img(perkInfo[rp.keystone].icon) : '✨';
}

function renderBench(c){
  const r = c.reroll || {};
  $('#reroll').hidden = !r.allowed;
  $('#reroll').disabled = !r.remaining;
  $('#reroll').textContent = 'Sortear de novo (' + (r.remaining || 0) + ')';
  const bench = c.bench || [];
  $('#benchRnd').hidden = !bench.length;
  $('#benchNote').textContent = c.bench ? (bench.length ? 'Campeões que sobraram do sorteio do time. Toque para trocar pelo seu.' : 'O banco está vazio.') : 'Você pode sortear outro campeão.';
  $('#bench').innerHTML = bench.map(x => '<div class="ch' + (x.priority ? ' prio' : '') + '" data-bench="' + x.championId + '"><img loading="lazy" src="/api/icon/' + x.championId + '" alt="">' + esc(cname(x.championId)) + '</div>').join('');
}
$('#bench').addEventListener('click', e => {
  const el = e.target.closest('[data-bench]'); if (el) api('/api/bench', {championId:+el.dataset.bench});
});
$('#reroll').onclick = () => api('/api/reroll', {});
$('#benchRnd').onclick = () => {
  const c = S && S.champSelect, id = pickRandom(((c && c.bench) || []).map(x => x.championId));
  if (id) confirmBox('/api/icon/' + id, 'Trocar por ' + cname(id) + '?', 'Campeão sorteado do banco.', () => api('/api/bench', {championId:id}));
};

function drawGrid(){
  const c = S && S.champSelect; if (!c || !(c.mine || c.intent)) return;
  const q = $('#q').hidden ? '' : $('#q').value.trim().toLowerCase();
  const aid = c.mine ? c.mine.id : 'i' + c.intent.actionId;
  const key = aid + '|' + c.available.join(',') + '|' + q + '|' + list.length + '|' + !!c.bravery;
  if (key !== gridKey){
    gridKey = key;
    const av = new Set(c.available);
    const items = list.filter(x => av.has(x.id) && (!q || x.name.toLowerCase().indexOf(q) >= 0));
    // Arena: Bravura (o jogo sorteia o campeão) aparece primeiro.
    const brave = c.bravery && (!q || 'bravura'.indexOf(q) >= 0)
      ? '<div class="ch brave" role="button" data-id="-3"><img src="/api/icon/-3" alt="" onerror="braveImg(this)">Bravura</div>' : '';
    $('#grid').innerHTML = brave + (items.length ? items.map(x => '<div class="ch" role="button" data-id="' + x.id + '"><img loading="lazy" src="/api/icon/' + x.id + '" alt="">' + esc(x.name) + '</div>').join('')
      : (brave ? '' : '<div class="empty">Nenhum campeão encontrado.</div>'));
  }
  for (const el of document.querySelectorAll('#grid .ch')) el.classList.toggle('sel', +el.dataset.id === sel);
}

function braveImg(el){ const d = document.createElement('div'); d.className = 'bimg'; d.textContent = '?'; el.replaceWith(d); }
$('#grid').addEventListener('click', e => {
  const el = e.target.closest('.ch');
  if (el) choose(+el.dataset.id);
});
$('#rnd').onclick = () => {
  const c = S && S.champSelect; if (!c) return;
  const pool = c.available.filter(id => id !== sel);
  const id = pickRandom(pool.length ? pool : c.available);
  if (!id) return;
  if ($('#q').value){ $('#q').value = ''; drawGrid(); }
  choose(id);
  const el = document.querySelector('#grid .ch[data-id="' + id + '"]');
  if (el) el.scrollIntoView({block:'nearest', behavior:'smooth'});
};
async function choose(id){
  const c = S && S.champSelect;
  if (!c || !id) return;
  sel = id;
  if (c.mine){
    drawGrid();
    $('#lock').disabled = false; $('#csSub').textContent = 'Selecionado: ' + cname(sel);
    await api('/api/hover', {actionId:c.mine.id, championId:sel});
  } else if (c.intent){
    drawGrid();
    $('#csSub').textContent = 'Intenção: ' + cname(sel) + ' (os aliados veem)';
    await api('/api/intent', {actionId:c.intent.actionId, championId:sel});
  }
}
$('#q').addEventListener('input', drawGrid);

function confirmBox(imgSrc, title, text, yes){
  $('#mImg').onerror = () => { $('#mImg').hidden = true; };
  $('#mImg').hidden = !imgSrc; if (imgSrc) $('#mImg').src = imgSrc;
  $('#mTitle').textContent = title;
  $('#mText').textContent = text;
  $('#modal').hidden = false;
  $('#mYes').onclick = () => { $('#modal').hidden = true; yes(); };
}

$('#lock').onclick = () => {
  const c = S && S.champSelect, m = c && c.mine, id = sel || (m && m.championId);
  if (!m || !id) return;
  confirmBox('/api/icon/' + id, (m.type === 'ban' ? 'Banir ' : 'Escolher ') + cname(id) + '?', 'Essa ação não pode ser desfeita.',
    async () => { const r = await api('/api/lock', {actionId:m.id, championId:id}); if (r && !r.ok) toast('O cliente recusou a confirmação'); });
};
$('#mNo').onclick = () => { $('#modal').hidden = true; };

// ---------------- painéis (feitiços, skins, runas) ----------------
function openSheet(name, title, html){ sheetOn = name; $('#shTitle').textContent = title; $('#shBody').innerHTML = html; $('#sheet').hidden = false; }
function closeSheet(){ sheetOn = ''; $('#sheet').hidden = true; $('#shBody').innerHTML = ''; }
$('#shClose').onclick = closeSheet;

$('#tSpells').onclick = () => {
  const c = S && S.champSelect; if (!c) return;
  let d = c.me.spell1, f = c.me.spell2, slotSel = 0;
  openSheet('spells', 'Feitiços', '<div class="dslot"><button class="ghost" id="sD"></button><button class="ghost" id="sF"></button></div><div class="spellgrid" id="sGrid"></div><div class="row"><button class="gold" id="sSave">Salvar</button></div>');
  const draw = () => {
    $('#sD').innerHTML = 'D: ' + esc((c.spellOptions.find(x => x.id === d) || {}).name || '—');
    $('#sF').innerHTML = 'F: ' + esc((c.spellOptions.find(x => x.id === f) || {}).name || '—');
    $('#sD').className = slotSel === 0 ? 'gold' : 'ghost'; $('#sF').className = slotSel === 1 ? 'gold' : 'ghost';
    $('#sGrid').innerHTML = c.spellOptions.map(o => '<div class="spell' + ((slotSel ? f : d) === o.id ? ' sel' : '') + '" data-id="' + o.id + '">' + img(o.icon) + esc(o.name) + '</div>').join('');
  };
  $('#sD').onclick = () => { slotSel = 0; draw(); };
  $('#sF').onclick = () => { slotSel = 1; draw(); };
  $('#sGrid').onclick = e => {
    const el = e.target.closest('.spell'); if (!el) return; const id = +el.dataset.id;
    if (slotSel === 0){ if (id === f) f = d; d = id; slotSel = 1; } else { if (id === d) d = f; f = id; }
    draw();
  };
  $('#sSave').onclick = async () => { const r = await api('/api/spells', {spell1:d, spell2:f}); if (r && r.ok) closeSheet(); };
  draw();
};

$('#tSkin').onclick = async () => {
  openSheet('skin', 'Skin', '<div class="empty">Carregando…</div>');
  const l = await api('/api/skins'); if (!l || sheetOn !== 'skin') return;
  const cur = S.champSelect ? S.champSelect.me.skinId : 0;
  $('#shBody').innerHTML = '<div class="skins">' + l.map(s => '<div class="skin' + (s.id === cur ? ' sel' : '') + (s.owned ? '' : ' off') + '" data-id="' + s.id + '" data-owned="' + (s.owned ? 1 : 0) + '">' +
    (s.tile ? img(s.tile) : '<div style="aspect-ratio:.6"></div>') + '<span>' + (s.chroma ? '◆ ' : '') + esc(s.name) + '</span></div>').join('') + '</div>';
  $('#shBody').onclick = async e => {
    const el = e.target.closest('.skin'); if (!el || el.dataset.owned !== '1') return;
    const r = await api('/api/skin', {skinId:+el.dataset.id}); if (r && r.ok) closeSheet();
  };
};

// Runas: as páginas são do cliente; o app só troca a atual ou grava numa página editável existente.
$('#tRunes').onclick = async () => {
  const c = S && S.champSelect; if (!c) return;
  openSheet('runes', 'Runas', '<div class="empty">Carregando…</div>');
  const pos = c.me.pos || 'none';
  const R = await api('/api/runes?champion=' + (c.me.championId || c.me.hover || 0) + '&position=' + encodeURIComponent(pos));
  if (!R || sheetOn !== 'runes') return;
  perkInfo = R.perks || {}; styleInfo = {}; for (const st of R.styles) styleInfo[st.id] = st;
  runesHome(R);
};

function pageRow(p, extra){
  const ks = perkInfo[(p.selectedPerkIds || [])[0]], pr = styleInfo[p.primaryStyleId], sb = styleInfo[p.subStyleId];
  return '<div class="rp' + (p.current ? ' cur' : '') + '" ' + extra + '>' + (ks ? img(ks.icon) : '<img alt="">') +
    '<div class="t"><b>' + esc(p.name || (ks ? ks.name : 'Página')) + '</b><br><span class="mut" style="font-size:12px">' +
    esc((pr ? pr.name : '') + (sb ? ' + ' + sb.name : '')) + (p.current ? ' · em uso' : '') + (p.editable === false ? ' · fixa' : '') + '</span></div>' +
    (pr ? img(pr.icon, 'sub') : '') + (sb ? img(sb.icon, 'sub') : '') + '</div>';
}

function runesHome(R){
  const c = S.champSelect, editable = R.pages.filter(p => p.editable);
  const target = R.pages.find(p => p.current && p.editable) || editable[0];
  let h = '<h3>Suas páginas · toque para usar</h3>' + (R.pages.length ? R.pages.map((p, i) => pageRow(p, 'data-page="' + i + '"')).join('') : '<div class="empty">Nenhuma página.</div>');
  if (R.recommended.length){
    h += '<h3>Recomendadas para ' + esc(cname(c.me.championId || c.me.hover)) + '</h3>' + R.recommended.map((p, i) => pageRow({selectedPerkIds:p.selectedPerkIds, primaryStyleId:p.primaryStyleId, subStyleId:p.subStyleId,
      name:((perkInfo[p.selectedPerkIds[0]] || {}).name || 'Recomendada') + (p.label ? ' · ' + p.label : '')}, 'data-rec="' + i + '"')).join('');
  }
  h += target ? '<div class="row"><button class="ghost" id="rEdit">Editar "' + esc(target.name) + '"</button></div>' : '<p class="mut" style="margin-top:12px">Nenhuma página editável.</p>';
  $('#shBody').innerHTML = h;
  $('#shBody').onclick = async e => {
    const pg = e.target.closest('[data-page]'), rc = e.target.closest('[data-rec]');
    if (pg){ const p = R.pages[+pg.dataset.page]; const r = await api('/api/runes/current', {pageId:p.id}); if (r && r.ok){ toast('Página em uso: ' + p.name); closeSheet(); } }
    else if (rc){
      if (!target) return toast('Nenhuma página editável');
      const p = R.recommended[+rc.dataset.rec];
      saveRunes(target, {primaryStyleId:p.primaryStyleId, subStyleId:p.subStyleId, selectedPerkIds:p.selectedPerkIds});
    } else if (e.target.id === 'rEdit') runeEditor(R, target);
  };
}

function saveRunes(target, page){
  confirmBox('', 'Substituir a página "' + target.name + '"?', 'As runas atuais dessa página serão trocadas. O cliente limita quantas páginas você pode ter.', async () => {
    const r = await api('/api/runes/save', {pageId:target.id, primaryStyleId:page.primaryStyleId, subStyleId:page.subStyleId, selectedPerkIds:page.selectedPerkIds});
    if (r && r.ok){ toast('Runas salvas'); closeSheet(); }
  });
}

function runeEditor(R, target){
  const styles = R.styles.filter(st => st.slots.length >= 7);
  let pri = target.primaryStyleId, sub = target.subStyleId, perks = (target.selectedPerkIds || []).slice();
  let lastSide = 5; // qual das duas secundárias foi escolhida por último (ela fica; a outra é trocada)
  if (!styleInfo[pri]) pri = styles[0].id;
  const mainRows = st => st.slots.filter(s => s.type !== 'kStatMod');
  const statRows = st => st.slots.filter(s => s.type === 'kStatMod');
  const sideRows = st => st.slots.filter(s => s.type !== 'kKeyStone' && s.type !== 'kStatMod');
  const fix = () => {
    const P = styleInfo[pri]; if (sub === pri || (P.allowedSubStyles.length && P.allowedSubStyles.indexOf(sub) < 0)) sub = P.defaultSubStyle || P.allowedSubStyles[0] || 0;
    const main = mainRows(P), stats = statRows(P), S2 = styleInfo[sub];
    const out = [];
    for (let i = 0; i < 4; i++) out.push(main[i] && main[i].perks.indexOf(perks[i]) >= 0 ? perks[i] : 0);
    const side = S2 ? sideRows(S2) : [];
    const sp = [perks[4], perks[5]].filter(x => side.some(r => r.perks.indexOf(x) >= 0));
    out.push(sp[0] || 0, sp[1] || 0);
    for (let i = 0; i < 3; i++) out.push(stats[i] && stats[i].perks.indexOf(perks[6 + i]) >= 0 ? perks[6 + i] : 0);
    perks = out;
  };
  const perkBtn = (id, cls, on, data) => '<div class="perk ' + cls + (on ? ' sel' : '') + '" ' + data + ' title="' + esc((perkInfo[id] || {}).name || '') + '">' + img((perkInfo[id] || {}).icon) + '</div>';
  const draw = () => {
    fix();
    const P = styleInfo[pri], S2 = styleInfo[sub];
    let h = '<h3>Árvore principal</h3><div class="styles">' + styles.map(st => '<div class="style' + (st.id === pri ? ' sel' : '') + '" data-pri="' + st.id + '" title="' + esc(st.name) + '">' + img(st.icon) + '</div>').join('') + '</div>';
    mainRows(P).forEach((row, i) => { h += '<div class="perkrow">' + row.perks.map(id => perkBtn(id, i === 0 ? 'ks' : '', perks[i] === id, 'data-m="' + i + '" data-id="' + id + '"')).join('') + '</div>'; });
    h += '<h3>Árvore secundária · 2 runas de fileiras diferentes</h3><div class="styles">' + styles.filter(st => st.id !== pri && (!P.allowedSubStyles.length || P.allowedSubStyles.indexOf(st.id) >= 0))
      .map(st => '<div class="style' + (st.id === sub ? ' sel' : '') + '" data-sub="' + st.id + '" title="' + esc(st.name) + '">' + img(st.icon) + '</div>').join('') + '</div>';
    if (S2) sideRows(S2).forEach(row => { h += '<div class="perkrow">' + row.perks.map(id => perkBtn(id, '', perks[4] === id || perks[5] === id, 'data-s="' + id + '"')).join('') + '</div>'; });
    h += '<h3>Fragmentos</h3>';
    statRows(P).forEach((row, i) => { h += '<div class="perkrow">' + row.perks.map(id => perkBtn(id, 'shard', perks[6 + i] === id, 'data-f="' + i + '" data-id="' + id + '"')).join('') + '</div>'; });
    const ok = perks.every(x => x > 0);
    h += '<div class="row"><button class="ghost" id="rBack">Voltar</button><button class="gold" id="rSave"' + (ok ? '' : ' disabled') + '>Salvar em "' + esc(target.name) + '"</button></div>';
    $('#shBody').innerHTML = h;
  };
  $('#shBody').onclick = e => {
    const t = e.target.closest('[data-pri],[data-sub],[data-m],[data-s],[data-f],#rBack,#rSave'); if (!t) return;
    if (t.id === 'rBack') return runesHome(R);
    if (t.id === 'rSave') return saveRunes(target, {primaryStyleId:pri, subStyleId:sub, selectedPerkIds:perks});
    if (t.dataset.pri) pri = +t.dataset.pri;
    else if (t.dataset.sub){ sub = +t.dataset.sub; perks[4] = perks[5] = 0; lastSide = 5; }
    else if (t.dataset.m) perks[+t.dataset.m] = +t.dataset.id;
    else if (t.dataset.f) perks[6 + +t.dataset.f] = +t.dataset.id;
    else if (t.dataset.s){
      const id = +t.dataset.s, rows = sideRows(styleInfo[sub]), rowOf = x => rows.findIndex(r => r.perks.indexOf(x) >= 0);
      const r = rowOf(id);
      // Mesma fileira: troca a runa daquela fileira. Fileira nova: ocupa a vaga livre ou a escolhida há mais tempo.
      let slot = rowOf(perks[4]) === r ? 4 : rowOf(perks[5]) === r ? 5 : !perks[4] ? 4 : !perks[5] ? 5 : (lastSide === 4 ? 5 : 4);
      perks[slot] = id; lastSide = slot;
    }
    draw();
  };
  draw();
}

// ---------------- ações gerais ----------------
$('#acc').onclick = async () => { $('#rcSub').textContent = 'Aceitando…'; await api('/api/accept', {}); };
$('#dec').onclick = () => api('/api/decline', {});
$('#find').onclick = () => api('/api/search', {start:true});
$('#cancel').onclick = $('#cancel2').onclick = () => api('/api/search', {start:false});
$('#auto').onchange = e => api('/api/auto', {on:e.target.checked});
$('#testAlert').onclick = () => { unlockAudio(); setTimeout(() => { alerted.delete('test'); alertUser('test'); }, 50); };
document.addEventListener('pointerdown', unlockAudio, {passive:true});

let pairData = null;
async function openPair(kind){
  const p = await api('/api/pair'); if (!p) return;
  pairData = p;
  const apk = kind === 'apk';
  $('#pairT').textContent = apk ? 'Conectar celular (APK)' : 'Conectar celular (Navegador)';
  $('#pairWeb').hidden = apk; $('#pairApk').hidden = !apk;
  $('#pairWarn').hidden = !p.publicNetwork;
  if (apk) apkStep(p.apk && p.apkSvg ? 1 : 2);
  else pairShow(p.svg, p.url);
  $('#pair').hidden = false;
}
function pairShow(svg, url){
  $('#pairQr').innerHTML = svg || '';
  $('#pairUrl').textContent = url ? url.replace(/([?&]t=)[^&#]+/, '$1…') : 'Modo só neste PC (--host 127.0.0.1): no celular use o link do Tailscale.';
}
function apkStep(n){
  const p = pairData || {}, has = !!(p.apk && p.apkSvg);
  $('#apkNone').hidden = !!p.apk || !p.url; $('#apkS1').disabled = !has;
  $('#apkS1').classList.toggle('on', n === 1); $('#apkS2').classList.toggle('on', n === 2);
  $('#apkTxt1').hidden = n !== 1 || !has; $('#apkTxt2').hidden = n !== 2;
  $('#apkOk').hidden = true;
  // Etapa 2: o QR riftremote:// abre o app pela câmera e pareia sozinho.
  if (n === 1 && has) pairShow(p.apkSvg, p.apkUrl); else pairShow(p.appSvg || p.svg, p.url);
}
// Enquanto o "Conectar celular (APK)" está aberto, a janela percebe quando o app entra com o token.
let pairWatch = null;
function stopPairWatch(){ clearInterval(pairWatch); pairWatch = null; }
async function watchPairing(){
  stopPairWatch();
  const first = await api('/api/paired'); if (!first) return;
  pairWatch = setInterval(async () => {
    if ($('#pair').hidden){ stopPairWatch(); return; }
    let r = null; try { r = await (await fetch('/api/paired')).json(); } catch(e) {}
    if (!r || r.n <= first.n) return;
    stopPairWatch();
    $('#apkTxt1').hidden = $('#apkTxt2').hidden = true; $('#pairQr').innerHTML = ''; $('#pairUrl').textContent = '';
    $('#apkOk').hidden = false;
    setTimeout(() => { $('#pair').hidden = true; }, 2500);
  }, 1500);
}
$('#apkS1').onclick = () => apkStep(1);
$('#apkS2').onclick = () => apkStep(2);
$('#pairBtn').onclick = () => { stopPairWatch(); openPair('web'); };
$('#pairApkBtn').onclick = async () => { await openPair('apk'); watchPairing(); };
$('#pairClose').onclick = () => { stopPairWatch(); $('#pair').hidden = true; };
// No celular (tela estreita e touch) o cartão de conexão não é útil.
if (window.matchMedia('(pointer:coarse) and (max-width:700px)').matches) $('#pairCard').hidden = true;
if (location.hash === '#pair'){ history.replaceState(null, '', '/'); openPair('web'); }

// Atualização (só na janela do PC): procura o último release no GitHub só quando você clica.
if (PC) $('#updCard').hidden = false;
$('#updCheck').onclick = async () => {
  const b = $('#updCheck'); b.disabled = true; $('#updGo').hidden = true;
  $('#updTxt').textContent = 'Procurando a versão mais recente…';
  const r = await api('/api/update/check');
  b.disabled = false;
  if (!r){ $('#updTxt').textContent = 'Não consegui verificar agora. Confira a internet e tente de novo.'; return; }
  if (!r.newer){ $('#updTxt').textContent = 'Você já tem a versão mais recente (' + r.current + ').'; return; }
  $('#updTxt').textContent = 'Versão ' + r.latest + ' disponível (você tem a ' + r.current + ').';
  if (r.canInstall){ $('#updGo').textContent = 'Atualizar para ' + r.latest; $('#updGo').dataset.v = r.latest; $('#updGo').hidden = false; }
  else $('#updTxt').textContent += ' Baixe o instalador novo na página de Releases do projeto.';
};
$('#updGo').onclick = () => {
  const v = $('#updGo').dataset.v;
  confirmBox('/?asset=icon-192', 'Atualizar para ' + v + '?',
    'O Rift Remote baixa a versão nova, fecha, instala e abre de novo sozinho. O celular reconecta sozinho.', async () => {
      $('#updGo').disabled = $('#updCheck').disabled = true;
      $('#updTxt').textContent = 'Baixando a versão ' + v + '… (pode levar um minuto)';
      const r = await api('/api/update/install', {});
      if (r && r.ok) $('#updTxt').textContent = 'Instalando… o Rift Remote vai fechar e abrir de novo.';
      else { $('#updGo').disabled = $('#updCheck').disabled = false; $('#updTxt').textContent = 'A atualização não deu certo. Tente de novo.'; }
    });
};

// No Chrome do Android (fora do app), oferece o APK se o PC tiver um para entregar.
const IN_APP = /RiftRemoteApp/.test(navigator.userAgent);
if (IN_APP) $('#pairCard').hidden = true;
if (PC) $('#pairCard').hidden = false;
(async () => {
  let dismissed = false; try { dismissed = localStorage.getItem('rr.noApp') === '1'; } catch(e) {}
  if (IN_APP || PC || dismissed || !/Android/i.test(navigator.userAgent)) return;
  const p = await api('/api/pair'); if (p && p.apk) $('#getApp').hidden = false;
})();
$('#getAppNo').onclick = () => { $('#getApp').hidden = true; try { localStorage.setItem('rr.noApp', '1'); } catch(e) {} };

// iPhone/iPad no Safari (fora da Tela de Início): ensina a instalar como app.
const IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
const STANDALONE = navigator.standalone === true || window.matchMedia('(display-mode: standalone)').matches;
if (IOS && !STANDALONE && !PC){
  let seen = false; try { seen = localStorage.getItem('rr.iosTip') === '1'; } catch(e) {}
  if (!seen) $('#getIos').hidden = false;
}
$('#getIosNo').onclick = () => { $('#getIos').hidden = true; try { localStorage.setItem('rr.iosTip', '1'); } catch(e) {} };

// Erros de JavaScript da página entram no diagnóstico automático do PC (no máximo 5 por página).
let reported = 0;
function reportErr(msg, where){
  if (reported++ >= 5) return;
  try { fetch('/api/report', {method:'POST', headers:{'Content-Type':'application/json'}, credentials:'same-origin',
    body: JSON.stringify({msg:String(msg).slice(0, 300), where:String(where || '').slice(0, 200), view: PC ? 'pc' : (IOS ? 'ios' : 'mobile')})}); } catch(e) {}
}
window.addEventListener('error', e => reportErr(e.message, (e.filename || '').split('/').pop() + ':' + e.lineno + ':' + e.colno));
window.addEventListener('unhandledrejection', e => reportErr('promise: ' + ((e.reason && e.reason.message) || e.reason), ''));

setInterval(() => {
  if (!S || !S.connected) return;
  const dt = (Date.now() - gotAt) / 1000;
  if (S.phase === 'ChampSelect' && S.champSelect){
    const left = S.champSelect.infinite ? '' : Math.max(0, Math.ceil(S.champSelect.timeLeft - dt));
    $('#timer').textContent = left; $('#turnTime').textContent = left === '' ? '' : left + 's';
  }
  if (S.phase === 'Matchmaking'){ const s = S.search || {};
    $('#queueSub').textContent = 'Na fila há ' + fmt((s.timeInQueue || 0) + dt) + (s.estimated ? ' · estimado ' + fmt(s.estimated) : ''); }
}, 250);

async function loadPerkNames(){
  const R = await api('/api/runes'); if (!R) return;
  perkInfo = R.perks || {}; for (const st of R.styles) styleInfo[st.id] = st;
}

function connect(){
  if (ws && ws.readyState <= 1) return;
  ws = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws');
  ws.onmessage = async ev => {
    S = JSON.parse(ev.data); gotAt = Date.now();
    // O PC foi atualizado enquanto esta página estava aberta (ex.: no app Android): carrega a versão nova.
    if (S.page && S.page !== PAGE_ID){ ws.onclose = null; ws.close(); location.reload(); return; }
    if (S.connected && !list.length) await loadChamps();
    if (!S.connected) owned = null;
    if (S.connected && S.champSelect && S.champSelect.runes && !Object.keys(perkInfo).length && !loadPerkNames.busy){
      loadPerkNames.busy = true; loadPerkNames().then(() => { loadPerkNames.busy = false; render(); });
    }
    render();
  };
  ws.onclose = () => { $('#conn').textContent = 'reconectando…'; $('#conn').classList.remove('on'); setTimeout(connect, 1500); };
}
document.addEventListener('visibilitychange', () => { if (!document.hidden) connect(); });
connect();
</script></body></html>
"""
PAGE_ID = hashlib.sha256((VERSION + INDEX_HTML).encode("utf-8")).hexdigest()[:12]


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
    except BaseException as e:  # no .exe, não deixa a janela sumir sem mostrar o erro
        if not getattr(sys, "frozen", False) or (isinstance(e, SystemExit) and e.code in (0, None)):
            raise
        msg = str(e) if isinstance(e, SystemExit) else safe_err(e)
        try:
            print("\nErro:", msg, flush=True)
        except Exception:
            pass
        if sys.platform == "win32":  # .exe sem console: mostra o erro numa caixa de mensagem
            try:
                import ctypes

                ctypes.windll.user32.MessageBoxW(None, f"{msg}\n\nLog: {APP_DIR / 'rift_remote.log'}",
                                                 "Rift Remote", 0x10)
            except Exception:
                pass
        sys.exit(1)
