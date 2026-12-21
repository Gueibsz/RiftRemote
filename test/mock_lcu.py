#!/usr/bin/env python3
"""
Mock da API local do cliente do LoL (LCU) para testes.

- Escreve um lockfile "LeagueClient:pid:porta:senha:http" e o apaga ao sair.
- Exige Basic auth riot:<senha> em todas as rotas, exceto /mock/*.
- WebSocket em "/" no formato WAMP da LCU: [5,"OnJsonApiEvent"] assina, eventos chegam como
  [8,"OnJsonApiEvent",{"uri":...,"eventType":"Update","data":...}].
- Controle:   POST /mock/phase {"phase": "Lobby|Matchmaking|ReadyCheck|ChampSelect|InProgress",
                                "turn": "ban|pick|none", "mode": "draft|blind|aram|mayhem|arena|swiftplay|classicrift",
                                "planning": false, "emptyBans": false}
- Inspeção:   GET /mock/calls  (lista de chamadas que mudam estado)   DELETE /mock/calls (limpa)
              GET /mock/session (sessão da seleção de campeões, para conferir efeitos)

Uso: python test/mock_lcu.py --port 18790 --lockfile /caminho/lockfile [--password senha]
"""
import argparse
import asyncio
import base64
import hashlib
import json
import os
import struct
import zlib

from aiohttp import web

CHAMPS = [
    {"id": -1, "name": "Nenhum"},
    {"id": 1, "name": "Annie"},
    {"id": 22, "name": "Ashe"},
    {"id": 84, "name": "Akali"},
    {"id": 103, "name": "Ahri"},
    {"id": 266, "name": "Aatrox"},
    {"id": 60001, "name": "Annie", "alias": "Jade_Annie"},   # Rift Clássico
    {"id": 60022, "name": "Ashe", "alias": "Jade_Ashe"},
]
CLASSIC = [60001, 60022]
PICKABLE = [1, 22, 103, 266]
BANNABLE = [1, 22, 84, 103, 266, 60001]  # o cliente pode misturar a versão clássica
SUBSET = [22, 103, 266]  # ARAM: Desordem sorteia poucas opções
ME = 2

# modo -> (fila, gameMode, mapa, nome)
QUEUES = {
    "draft": (420, "CLASSIC", 11, "Ranqueada Solo/Duo"),
    "blind": (430, "CLASSIC", 11, "Escolha às Cegas"),
    "aram": (450, "ARAM", 12, "ARAM"),
    "mayhem": (2400, "KIWI", 12, "ARAM: Desordem"),
    "arena": (1750, "CHERRY", 30, "Arena"),
    "swiftplay": (480, "SWIFTPLAY", 11, "Jogo Dinâmico"),
    "classicrift": (3260, "JADE", 453, "Rift Clássico"),
    "practicetool": (3140, "PRACTICETOOL", 11, "Modo de Treino Multijogador Personalizado"),
}

SPELLS = [
    {"id": 4, "name": "Flash", "gameModes": ["CLASSIC", "ARAM", "KIWI", "JADE", "SWIFTPLAY", "PRACTICETOOL"]},
    {"id": 14, "name": "Incendiar", "gameModes": ["CLASSIC", "ARAM", "KIWI", "SWIFTPLAY", "PRACTICETOOL"]},
    {"id": 7, "name": "Curar", "gameModes": ["CLASSIC", "ARAM", "KIWI", "SWIFTPLAY", "PRACTICETOOL"]},
    {"id": 11, "name": "Golpear", "gameModes": ["CLASSIC", "SWIFTPLAY", "PRACTICETOOL"]},
    {"id": 32, "name": "Marca", "gameModes": ["ARAM", "KIWI"]},
    {"id": 71, "name": "Flash clássico", "gameModes": ["JADE"]},
    {"id": 73, "name": "Teleporte clássico", "gameModes": ["JADE"]},
    {"id": 2201, "name": "Fuga", "gameModes": ["CHERRY"]},
    {"id": 2202, "name": "Flash", "gameModes": ["CHERRY"]},
]
for _s in SPELLS:
    _s["iconPath"] = f"/lol-game-data/assets/DATA/Spells/Icons2D/spell{_s['id']}.png"

# Árvores com a mesma estrutura do cliente real (5 árvores, 3 runas por fileira).
STATS = [{"type": "kStatMod", "perks": [5008, 5005, 5007]}, {"type": "kStatMod", "perks": [5008, 5010, 5001]},
         {"type": "kStatMod", "perks": [5011, 5013, 5001]}]
_TREES = {
    8000: ("Precisão", [8200, 8400, 8300, 8100], [[8005, 8008, 8021, 8010], [9101, 9111, 8009], [9104, 9105, 9103],
                                                  [8014, 8017, 8299]]),
    8100: ("Dominação", [8300, 8400, 8200, 8000], [[8112, 8128, 9923], [8126, 8139, 8143], [8137, 8140, 8141],
                                                   [8135, 8105, 8106]]),
    8200: ("Feitiçaria", [8000, 8300, 8400, 8100], [[8214, 8229, 8230, 8992], [8224, 8226, 8275], [8210, 8234, 8233],
                                                    [8237, 8232, 8236]]),
    8300: ("Inspiração", [8100, 8200, 8400, 8000], [[8351, 8360, 8369], [8306, 8304, 8321], [8313, 8352, 8345],
                                                    [8347, 8410, 8316]]),
    8400: ("Determinação", [8000, 8100, 8200, 8300], [[8437, 8439, 8465], [8446, 8463, 8401], [8429, 8444, 8473],
                                                      [8451, 8453, 8242]]),
}
STYLES = [
    {"id": sid, "name": name, "iconPath": f"/lol-game-data/assets/v1/perk-images/Styles/{sid}.png",
     "allowedSubStyles": subs, "defaultSubStyle": subs[0],
     "slots": [{"type": "kKeyStone" if i == 0 else "kMixedRegularSplashable", "perks": row}
               for i, row in enumerate(rows)] + STATS}
    for sid, (name, subs, rows) in _TREES.items()
]
PERKS = [{"id": i, "name": f"Runa {i}", "iconPath": f"/lol-game-data/assets/v1/perk-images/p{i}.png",
          "shortDesc": f"<b>Efeito</b> {i}"}
         for i in sorted({p for st in STYLES for sl in st["slots"] for p in sl["perks"]})]
# Como o cliente real: runas e pedra angular vêm como objetos completos, não só o id.
RECOMMENDED = [{"perks": [{"id": i, "name": f"Runa {i}", "iconPath": f"/lol-game-data/assets/v1/perk-images/p{i}.png"}
                          for i in (8112, 8126, 8140, 8135, 9101, 9104, 5008, 5010, 5001)],
                "primaryPerkStyleId": 8100, "secondaryPerkStyleId": 8000,
                "keystone": {"id": 8112, "name": "Runa 8112", "recommendationDescriptor": "Dano de combo"},
                "summonerSpellIds": [4, 14], "position": "MIDDLE"}]


def tiny_png(seed):
    r, g, b = (seed * 37) % 256, (seed * 91) % 256, (seed * 53) % 256
    raw = b"".join(b"\x00" + bytes((r, g, b)) * 4 for _ in range(4))

    def chunk(k, d):
        return struct.pack(">I", len(d)) + k + d + struct.pack(">I", zlib.crc32(k + d) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def player(cell, pos="", champ=0, intent=0):
    return {"cellId": cell, "championId": champ, "championPickIntent": intent, "assignedPosition": pos,
            "selectedSkinId": champ * 1000 if champ else 0, "spell1Id": 4, "spell2Id": 14,
            "gameName": "Jogador", "tagLine": "BR1", "puuid": f"puuid-{cell}", "summonerId": 1000 + cell}


class Mock:
    def __init__(self):
        self.phase = "Lobby"
        self.mode = "draft"
        self.invites = []    # convites recebidos
        self.last_pick = False  # meu time escolhe por último (lado vermelho)
        self.refuse = False  # simula cliente que recusa comandos
        self.empty_bans = False  # simula cliente que devolve lista de banimento vazia
        self.calls = []
        self.sockets = set()
        self.rc = {"state": "InProgress", "playerResponse": "None", "timer": 3.0}
        self.session = None
        self.positions = ["UNSELECTED", "UNSELECTED"]
        self.slots = [{"championId": 0, "skinId": 0, "positionPreference": "UNSELECTED", "perks": "", "spell1": 4,
                       "spell2": 14} for _ in range(2)]
        self.pages = [
            {"id": 101, "name": "Minha página", "isEditable": True, "isValid": True, "isTemporary": False,
             "current": True, "primaryStyleId": 8000, "subStyleId": 8100, "order": 0,
             "selectedPerkIds": [8005, 9101, 9104, 8014, 8126, 8140, 5008, 5008, 5011]},
            {"id": 102, "name": "Página fixa", "isEditable": False, "isValid": True, "isTemporary": False,
             "current": False, "primaryStyleId": 8100, "subStyleId": 8000, "order": 1,
             "selectedPerkIds": [8112, 8126, 8140, 8135, 9101, 9104, 5008, 5010, 5001]},
        ]

    def new_session(self, turn, planning=False):
        mode = self.mode
        me = 1 if mode == "arena" else 0 if mode == "practicetool" else ME
        s = {
            "gameId": 777, "localPlayerCellId": me, "isCustomGame": False, "isSpectating": False,
            "timer": {"phase": "PLANNING" if planning else ("FINALIZATION" if turn == "none" else "BAN_PICK"),
                      "adjustedTimeLeftInPhase": 30000, "isInfinite": False},
            "bans": {"myTeamBans": [], "theirTeamBans": [], "numBans": 0},
            "trades": [], "pickOrderSwaps": [], "positionSwaps": [],
            "benchEnabled": False, "benchChampions": [], "allowRerolling": False, "rerollsRemaining": 0,
            "allowSkinSelection": True, "allowSubsetChampionPicks": False, "actions": [],
            "chatDetails": {"mucJwtDto": {"jwt": "segredo"}},
        }
        pos = ["top", "jungle", "middle", "bottom", "utility"]
        if mode in ("draft", "classicrift"):
            actions_ban, actions_pick = [], []
            for cell in range(10):
                ally = cell < 5
                actions_ban.append({"id": 1 + cell, "actorCellId": cell, "type": "ban", "championId": 0,
                                    "completed": turn == "pick", "isInProgress": turn == "ban" and not planning,
                                    "isAllyAction": ally})
                actions_pick.append({"id": 11 + cell, "actorCellId": cell, "type": "pick", "championId": 0,
                                     "completed": False,
                                     "isInProgress": turn == "pick" and cell == me and not planning,
                                     "isAllyAction": ally})
            if turn == "pick":
                actions_ban[0]["championId"] = 84  # ban de um aliado
                actions_ban[6]["championId"] = 1   # ban inimigo (fase de bans terminou)
            if self.last_pick:  # o time inimigo abre as escolhas
                actions_pick = actions_pick[5:] + actions_pick[:5]
            s["actions"] = [actions_ban, actions_pick]
            s["myTeam"] = [player(i, pos[i], intent=266 if i == 0 else 0) for i in range(5)]
            s["theirTeam"] = [player(5 + i) for i in range(5)]
            s["bans"]["numBans"] = 10
            s["pickOrderSwaps"] = [{"id": 7, "cellId": 0, "state": "AVAILABLE"}]
            s["positionSwaps"] = [{"id": 8, "cellId": 3, "state": "RECEIVED"}]
        elif mode == "blind":
            s["actions"] = [[{"id": 11 + c, "actorCellId": c, "type": "pick", "championId": 0, "completed": False,
                              "isInProgress": turn == "pick", "isAllyAction": c < 5} for c in range(5)]]
            s["myTeam"] = [player(i) for i in range(5)]
            s["theirTeam"] = []
        elif mode == "aram":
            s["myTeam"] = [player(i, champ=c) for i, c in enumerate([266, 1, 22, 103, 0])]
            s["theirTeam"] = [player(5 + i) for i in range(5)]
            s.update(benchEnabled=True, benchChampions=[{"championId": 84, "isPriority": False}],
                     allowRerolling=True, rerollsRemaining=1,
                     trades=[{"id": 5, "cellId": 1, "state": "AVAILABLE"}, {"id": 6, "cellId": 3, "state": "INVALID"}])
        elif mode == "mayhem":
            picked = turn != "pick"
            s["actions"] = [[{"id": 11 + c, "actorCellId": c, "type": "pick", "championId": 22 if (picked and c == me) else 0,
                              "completed": picked, "isInProgress": not picked, "isAllyAction": True} for c in range(5)]]
            s["myTeam"] = [player(i, champ=(22 if picked and i == me else 0)) for i in range(5)]
            s["theirTeam"] = []
            s.update(allowSubsetChampionPicks=True, benchEnabled=True,
                     benchChampions=[{"championId": 84, "isPriority": True}, {"championId": 1, "isPriority": False}],
                     trades=[{"id": 5, "cellId": 0, "state": "RECEIVED"}])
        elif mode == "practicetool":
            # Modo de Treino (capturado do cliente real): sala personalizada, ação de id 0, escolha simultânea.
            s.update(isCustomGame=True, hasSimultaneousPicks=True,
                     trades=[{"id": i, "cellId": i + 1, "state": "INVALID"} for i in range(4)])
            s["actions"] = [[{"id": 0, "actorCellId": 0, "type": "pick", "championId": 0, "completed": False,
                              "isInProgress": turn == "pick", "isAllyAction": True, "pickTurn": 0}]]
            s["myTeam"] = [player(0)] + [player(i, p, champ=c) for i, (p, c) in
                                         enumerate([("jungle", 266), ("bottom", 22)], start=1)]
            for p in s["myTeam"]:
                p["spell1Id"], p["spell2Id"] = 6, 7
            s["theirTeam"] = []
        elif mode == "arena":
            s["actions"] = [
                [{"id": 1 + c, "actorCellId": c, "type": "ban", "championId": 0, "completed": turn == "pick",
                  "isInProgress": turn == "ban", "isAllyAction": True} for c in range(2)],
                [{"id": 11 + c, "actorCellId": c, "type": "pick", "championId": 0, "completed": False,
                  "isInProgress": turn == "pick" and c == me, "isAllyAction": True} for c in range(2)],
            ]
            s["myTeam"] = [player(i) for i in range(2)]
            for p in s["myTeam"]:
                p["spell1Id"], p["spell2Id"] = 2202, 2201
            s["theirTeam"] = []
        return s

    def me(self):
        if not self.session:
            return None
        cell = self.session["localPlayerCellId"]
        return next(p for p in self.session["myTeam"] if p["cellId"] == cell)

    async def event(self, uri, data):
        msg = json.dumps([8, "OnJsonApiEvent", {"uri": uri, "eventType": "Update", "data": data}])
        for ws in list(self.sockets):
            try:
                await ws.send_str(msg)
            except Exception:
                self.sockets.discard(ws)

    async def set_phase(self, phase, turn="none", mode=None, planning=False):
        if mode:
            self.mode = mode
        self.phase = phase
        if phase == "ReadyCheck":
            self.rc = {"state": "InProgress", "playerResponse": "None", "timer": 3.0}
            await self.event("/lol-matchmaking/v1/ready-check", self.rc)
        if phase == "ChampSelect":
            self.session = self.new_session(turn, planning)
            await self.event("/lol-champ-select/v1/session", self.session)
        if phase == "Lobby":
            await self.event("/lol-lobby/v2/lobby", self.lobby())
        await self.event("/lol-gameflow/v1/gameflow-phase", phase)

    def lobby(self):
        qid, gm, _map, _name = QUEUES[self.mode]
        return {
            "gameConfig": {"queueId": qid, "gameMode": gm, "isCustom": False,
                           "showPositionSelector": self.mode in ("draft", "classicrift")},
            "localMember": {"isLeader": True, "firstPositionPreference": self.positions[0],
                            "secondPositionPreference": self.positions[1],
                            "playerSlots": self.slots if self.mode == "swiftplay" else [],
                            "summonerName": "Jogador", "puuid": "puuid-me"},
        }

    def action(self, aid):
        for grp in (self.session or {}).get("actions", []):
            for a in grp:
                if a["id"] == aid:
                    return a
        return None


def make_app(password):
    m = Mock()
    expected = "Basic " + base64.b64encode(f"riot:{password}".encode()).decode()

    used_conns = {}  # conexões que já serviram REST (guarda o objeto para o id não ser reaproveitado)

    @web.middleware
    async def auth(request, handler):
        if not request.path.startswith("/mock/") and request.headers.get("Authorization") != expected:
            return web.json_response({"message": "unauthorized"}, status=401)
        # Como o cliente real: upgrade para WebSocket numa conexão keep-alive já usada = 404.
        is_ws = request.headers.get("Upgrade", "").lower() == "websocket"
        if is_ws and id(request.transport) in used_conns:
            return web.json_response({"message": "Invalid URI format"}, status=404)
        if not is_ws:
            used_conns[id(request.transport)] = request.transport
        return await handler(request)

    async def record(request):
        body = None
        if request.can_read_body:
            try:
                body = await request.json()
            except Exception:
                body = None
        m.calls.append({"method": request.method, "path": request.path, "body": body})
        return body

    def need_session():
        if m.phase != "ChampSelect" or not m.session:
            raise web.HTTPNotFound(text='{"message":"no session"}', content_type="application/json")

    async def session_changed():
        await m.event("/lol-champ-select/v1/session", m.session)

    async def ws(request):
        sock = web.WebSocketResponse()
        await sock.prepare(request)
        async for msg in sock:
            if msg.data and "OnJsonApiEvent" in msg.data:
                m.sockets.add(sock)
        m.sockets.discard(sock)
        return sock

    async def phase(request):
        return web.json_response(m.phase)

    async def gameflow_session(request):
        qid, gm, map_id, name = QUEUES[m.mode]
        return web.json_response({"phase": m.phase, "map": {"id": map_id, "gameMode": gm},
                                  "gameData": {"queue": {"id": qid, "gameMode": gm, "mapId": map_id, "description": name,
                                                         "showPositionSelector": m.mode in ("draft", "classicrift")}}})

    async def queue(request):
        qid = int(request.match_info["qid"])
        for mode, (q, gm, map_id, name) in QUEUES.items():
            if q == qid:
                return web.json_response({"id": q, "gameMode": gm, "mapId": map_id, "description": name,
                                          "showPositionSelector": mode in ("draft", "classicrift"),
                                          "showQuickPlaySlotSelection": mode == "swiftplay"})
        return web.json_response({"message": "no queue"}, status=404)

    async def ready_check(request):
        if m.phase != "ReadyCheck":
            return web.json_response({"message": "not in ready check"}, status=404)
        return web.json_response(m.rc)

    async def rc_answer(request):
        await record(request)
        m.rc["playerResponse"] = "Accepted" if request.path.endswith("accept") else "Declined"
        await m.event("/lol-matchmaking/v1/ready-check", m.rc)
        return web.Response(status=204)

    async def session(request):
        need_session()
        return web.json_response(m.session)

    async def pickable(request):
        return web.json_response(CLASSIC if m.mode == "classicrift" else PICKABLE)

    async def bannable(request):
        return web.json_response([] if m.empty_bans else BANNABLE)

    async def subset(request):
        need_session()
        return web.json_response(SUBSET if m.session.get("allowSubsetChampionPicks") else [])

    async def patch_action(request):
        body = await record(request) or {}
        if m.refuse:
            return web.json_response({"httpStatus": 500, "message": "Recusado pelo mock"}, status=500)
        a = m.action(int(request.match_info["aid"]))
        if not a:
            return web.json_response({"message": "no action"}, status=404)
        a["championId"] = body.get("championId", a["championId"])
        if body.get("completed") and a["championId"]:
            a["completed"], a["isInProgress"] = True, False
            if a["type"] == "pick":
                m.me()["championId"] = a["championId"]
        await session_changed()
        return web.Response(status=204)

    async def complete_action(request):
        body = await record(request)
        if body is not None:  # como o cliente real: /complete não aceita corpo
            return web.json_response({"message": "unexpected body"}, status=400)
        a = m.action(int(request.match_info["aid"]))
        if not a or not a.get("championId"):
            return web.json_response({"message": "invalid"}, status=500)
        if m.mode == "practicetool":  # simula cliente que responde 204 ao /complete sem concluir
            return web.Response(status=204)
        a["completed"], a["isInProgress"] = True, False
        if a["type"] == "pick":
            m.me()["championId"] = a["championId"]
        await session_changed()
        return web.Response(status=204)

    async def my_selection(request):
        need_session()
        body = await record(request) or {}
        me = m.me()
        for k in ("spell1Id", "spell2Id", "selectedSkinId"):
            if k in body:
                me[k] = body[k]
        await session_changed()
        return web.Response(status=204)

    async def reroll(request):
        need_session()
        await record(request)
        if not m.session["rerollsRemaining"]:
            return web.json_response({"message": "no rerolls"}, status=400)
        m.session["rerollsRemaining"] -= 1
        me = m.me()
        m.session["benchChampions"].append({"championId": me["championId"], "isPriority": False})
        me["championId"] = 1
        await session_changed()
        return web.Response(status=204)

    async def bench_swap(request):
        need_session()
        await record(request)
        cid = int(request.match_info["cid"])
        bench = m.session["benchChampions"]
        idx = next((i for i, b in enumerate(bench) if b["championId"] == cid), None)
        if idx is None:
            return web.json_response({"message": "not on bench"}, status=400)
        me = m.me()
        bench[idx] = {"championId": me["championId"], "isPriority": False}
        me["championId"] = cid
        await session_changed()
        return web.Response(status=204)

    async def swap_verb(request):
        need_session()
        await record(request)
        key = {"champion-swaps": "trades", "pick-order-swaps": "pickOrderSwaps",
               "position-swaps": "positionSwaps"}[request.match_info["kind"]]
        sid, verb = int(request.match_info["sid"]), request.match_info["verb"]
        sw = next((x for x in m.session[key] if x["id"] == sid), None)
        if not sw:
            return web.json_response({"message": "no swap"}, status=404)
        sw["state"] = {"request": "SENT", "accept": "ACCEPTED", "decline": "DECLINED", "cancel": "CANCELLED"}[verb]
        await session_changed()
        return web.Response(status=204)

    async def skins(request):
        need_session()
        cid = m.me()["championId"] or 22
        return web.json_response([
            {"id": cid * 1000, "name": "Padrão", "unlocked": True, "disabled": False,
             "tilePath": f"/lol-game-data/assets/v1/champion-tiles/{cid}/{cid * 1000}.jpg", "childSkins": []},
            {"id": cid * 1000 + 1, "name": "Skin rara", "unlocked": False, "disabled": False,
             "tilePath": f"/lol-game-data/assets/v1/champion-tiles/{cid}/{cid * 1000 + 1}.jpg",
             "childSkins": [{"id": cid * 1000 + 2, "name": "Croma", "unlocked": True, "disabled": False,
                             "chromaPreviewPath": "/lol-game-data/assets/v1/chroma.png", "colors": ["#ff0000"]}]},
        ])

    async def owned(request):
        return web.json_response([
            {"id": 1, "freeToPlay": False, "ownership": {"owned": True, "rental": {"rented": False}}},
            {"id": 22, "freeToPlay": True, "ownership": {"owned": False, "rental": {"rented": False}}},
            {"id": 84, "freeToPlay": False, "ownership": {"owned": False, "rental": {"rented": False}}},
            {"id": 103, "freeToPlay": False, "ownership": {"owned": True, "rental": {"rented": False}}},
            {"id": 266, "freeToPlay": False, "ownership": {"owned": False, "rental": {"rented": True}}},
        ])

    # ---- runas ----
    async def styles(request):
        return web.json_response(STYLES)

    async def perks(request):
        return web.json_response(PERKS)

    async def pages(request):
        return web.json_response(m.pages)

    def page_by_id(request):
        pid = int(request.match_info["pid"])
        p = next((x for x in m.pages if x["id"] == pid), None)
        if not p:
            raise web.HTTPNotFound(text='{"message":"no page"}', content_type="application/json")
        return p

    async def page_get(request):
        return web.json_response(page_by_id(request))

    async def page_put(request):
        p = page_by_id(request)
        body = await record(request) or {}
        if not p["isEditable"]:
            return web.json_response({"message": "not editable"}, status=400)
        if body.get("id") != p["id"] or len(body.get("selectedPerkIds") or []) != 9:
            return web.json_response({"message": "bad page"}, status=400)
        p.update({k: body[k] for k in ("name", "primaryStyleId", "subStyleId", "selectedPerkIds") if k in body})
        return web.Response(status=201)

    async def current_page(request):
        if request.method == "PUT":
            pid = await record(request)
            if not any(x["id"] == pid for x in m.pages):
                return web.json_response({"message": "no page"}, status=404)
            for x in m.pages:
                x["current"] = x["id"] == pid
            await m.event("/lol-perks/v1/currentpage", pid)
            return web.Response(status=204)
        return web.json_response(next(x for x in m.pages if x["current"]))

    async def recommended(request):
        return web.json_response(RECOMMENDED)

    async def quick_perks(request):
        c, p = request.match_info["cid"], request.match_info["pos"]
        return web.json_response(f"perks-{c}-{p}")

    # ---- lobby ----
    async def lobby(request):
        if m.phase not in ("Lobby", "Matchmaking"):
            return web.json_response({"message": "no lobby"}, status=404)
        return web.json_response(m.lobby())

    async def lobby_positions(request):
        body = await record(request) or {}
        m.positions = [body.get("firstPreference", "UNSELECTED"), body.get("secondPreference", "UNSELECTED")]
        await m.event("/lol-lobby/v2/lobby", m.lobby())
        return web.Response(status=204)

    async def lobby_slots(request):
        body = await record(request)
        if not isinstance(body, list) or len(body) != 2:
            return web.json_response({"message": "bad slots"}, status=400)
        m.slots = body
        await m.event("/lol-lobby/v2/lobby", m.lobby())
        return web.Response(status=201)

    async def search(request):
        await record(request)
        await m.set_phase("Matchmaking" if request.method == "POST" else "Lobby")
        return web.Response(status=204)

    async def search_info(request):
        if m.phase != "Matchmaking":
            return web.json_response({"message": "not searching"}, status=404)
        return web.json_response({"timeInQueue": 12.0, "estimatedQueueTime": 95.0, "searchState": "Searching"})

    async def search_state(request):
        return web.json_response({"searchState": "Searching" if m.phase == "Matchmaking" else "Invalid"})

    async def summary(request):
        return web.json_response(CHAMPS)

    async def spells(request):
        return web.json_response(SPELLS)

    async def icon(request):
        return web.Response(body=tiny_png(int(request.match_info["cid"])), content_type="image/png")

    async def any_asset(request):
        if not request.path.lower().endswith((".png", ".jpg")):
            return web.json_response({"message": "not found"}, status=404)
        return web.Response(body=tiny_png(len(request.path)), content_type="image/png")

    async def mock_phase(request):
        b = await request.json()
        m.empty_bans = bool(b.get("emptyBans"))
        m.refuse = bool(b.get("refuse"))
        m.last_pick = bool(b.get("lastPick"))
        await m.set_phase(b["phase"], b.get("turn", "none"), b.get("mode"), bool(b.get("planning")))
        return web.json_response({"ok": True})

    async def mock_calls(request):
        if request.method == "DELETE":
            m.calls.clear()
            return web.json_response({"ok": True})
        return web.json_response(m.calls)

    async def mock_session(request):
        return web.json_response({"session": m.session, "pages": m.pages, "slots": m.slots, "positions": m.positions})

    async def invitations(request):
        return web.json_response(m.invites)

    async def invitation_verb(request):
        await record(request)
        iid = request.match_info["iid"]
        inv = next((i for i in m.invites if i["invitationId"] == iid and i["state"] == "Pending"), None)
        if not inv:
            return web.json_response({"message": "no invitation"}, status=404)
        m.invites.remove(inv)
        await m.event("/lol-lobby/v2/received-invitations", m.invites)
        if request.match_info["verb"] == "accept":
            await m.set_phase("Lobby", mode="aram")
        return web.Response(status=204)

    async def play_again(request):
        await record(request)
        if m.phase not in ("WaitingForStats", "PreEndOfGame", "EndOfGame"):
            return web.json_response({"message": "not post game"}, status=400)
        await m.set_phase("Lobby")
        return web.Response(status=204)

    async def reconnect(request):
        await record(request)
        if m.phase != "Reconnect":
            return web.json_response({"message": "nothing to reconnect"}, status=400)
        await m.set_phase("InProgress")
        return web.Response(status=204)

    async def summoner(request):
        return web.json_response({"summonerId": int(request.match_info["sid"]), "gameName": "Amigo", "tagLine": "BR1"})

    async def mock_invite(request):
        b = await request.json()
        m.invites.append({"invitationId": b.get("id", "inv-1"), "fromSummonerId": 555, "state": "Pending",
                          "fromSummonerName": "", "gameConfig": {"queueId": 450, "gameMode": "ARAM"}})
        await m.event("/lol-lobby/v2/received-invitations", m.invites)
        return web.json_response({"ok": True})

    cs = "/lol-champ-select/v1/session"
    app = web.Application(middlewares=[auth])
    app.add_routes([
        web.get("/", ws),
        web.get("/lol-gameflow/v1/gameflow-phase", phase),
        web.get("/lol-gameflow/v1/session", gameflow_session),
        web.get("/lol-game-queues/v1/queues/{qid}", queue),
        web.get("/lol-matchmaking/v1/ready-check", ready_check),
        web.post("/lol-matchmaking/v1/ready-check/accept", rc_answer),
        web.post("/lol-matchmaking/v1/ready-check/decline", rc_answer),
        web.get(cs, session),
        web.get("/lol-champ-select/v1/pickable-champion-ids", pickable),
        web.get("/lol-champ-select/v1/bannable-champion-ids", bannable),
        web.get("/lol-lobby-team-builder/champ-select/v1/subset-champion-list", subset),
        web.patch(cs + "/actions/{aid}", patch_action),
        web.post(cs + "/actions/{aid}/complete", complete_action),
        web.patch(cs + "/my-selection", my_selection),
        web.post(cs + "/my-selection/reroll", reroll),
        web.post(cs + "/bench/swap/{cid}", bench_swap),
        web.post(cs + "/{kind:champion-swaps|pick-order-swaps|position-swaps}/{sid}/{verb:request|accept|decline|cancel}",
                 swap_verb),
        web.get("/lol-champ-select/v1/skin-carousel-skins", skins),
        web.get("/lol-champions/v1/owned-champions-minimal", owned),
        web.get("/lol-perks/v1/styles", styles),
        web.get("/lol-perks/v1/perks", perks),
        web.get("/lol-perks/v1/pages", pages),
        web.get("/lol-perks/v1/pages/{pid}", page_get),
        web.put("/lol-perks/v1/pages/{pid}", page_put),
        web.get("/lol-perks/v1/currentpage", current_page),
        web.put("/lol-perks/v1/currentpage", current_page),
        web.get("/lol-perks/v1/recommended-pages/champion/{cid}/position/{pos}/map/{map}", recommended),
        web.get("/lol-perks/v1/quick-play-selections/champion/{cid}/position/{pos}", quick_perks),
        web.get("/lol-lobby/v2/lobby", lobby),
        web.put("/lol-lobby/v2/lobby/members/localMember/position-preferences", lobby_positions),
        web.put("/lol-lobby/v1/lobby/members/localMember/player-slots", lobby_slots),
        web.post("/lol-lobby/v2/lobby/matchmaking/search", search),
        web.delete("/lol-lobby/v2/lobby/matchmaking/search", search),
        web.get("/lol-lobby/v2/lobby/matchmaking/search-state", search_state),
        web.get("/lol-matchmaking/v1/search", search_info),
        web.get("/lol-game-data/assets/v1/champion-summary.json", summary),
        web.get("/lol-game-data/assets/v1/summoner-spells.json", spells),
        web.get("/lol-game-data/assets/v1/champion-icons/{cid}.png", icon),
        web.get("/lol-game-data/assets/{tail:.+}", any_asset),
        web.get("/lol-lobby/v2/received-invitations", invitations),
        web.post("/lol-lobby/v2/received-invitations/{iid}/{verb:accept|decline}", invitation_verb),
        web.post("/lol-lobby/v2/play-again", play_again),
        web.post("/lol-gameflow/v1/reconnect", reconnect),
        web.get("/lol-summoner/v1/summoners/{sid}", summoner),
        web.post("/mock/invite", mock_invite),
        web.post("/mock/phase", mock_phase),
        web.get("/mock/calls", mock_calls),
        web.delete("/mock/calls", mock_calls),
        web.get("/mock/session", mock_session),
        web.get("/mock/release", mock_release),
        web.get("/mock/dl/{name}", mock_download),
    ])

    async def close_sockets(app):
        for s in list(m.sockets):
            await s.close()

    app.on_shutdown.append(close_sockets)
    return app


# Release falso do GitHub (botão "Atualizar" do PC): RIFT_REMOTE_UPDATE_API=http://.../mock/release
MOCK_RELEASE_VERSION = "99.0.0"
MOCK_SETUP = b"MZ instalador falso do teste"


async def mock_release(request):
    v, base = MOCK_RELEASE_VERSION, f"http://{request.host}/mock/dl/"
    name = f"RiftRemote-Setup-{v}.exe"
    return web.json_response({
        "tag_name": "v" + v, "draft": False, "prerelease": False,
        "html_url": f"https://github.com/exemplo/RiftRemote/releases/tag/v{v}",
        "assets": [{"name": name, "browser_download_url": base + "setup.exe", "size": len(MOCK_SETUP)},
                   {"name": name + ".sha256", "browser_download_url": base + "setup.exe.sha256", "size": 90}],
    })


async def mock_download(request):
    name = request.match_info["name"]
    if name == "setup.exe":
        return web.Response(body=MOCK_SETUP, content_type="application/octet-stream")
    if name == "setup.exe.sha256":
        return web.Response(text=hashlib.sha256(MOCK_SETUP).hexdigest() + "  setup.exe\n")
    if name == "errado.sha256":
        return web.Response(text="0" * 64 + "  setup.exe\n")
    raise web.HTTPNotFound()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18790)
    ap.add_argument("--lockfile", required=True)
    ap.add_argument("--password", default="mock-senha-123")
    a = ap.parse_args()
    with open(a.lockfile, "w", encoding="utf-8") as f:
        f.write(f"LeagueClient:{os.getpid()}:{a.port}:{a.password}:http")
    try:
        web.run_app(make_app(a.password), host="127.0.0.1", port=a.port, print=None)
    finally:
        try:
            os.remove(a.lockfile)
        except OSError:
            pass


if __name__ == "__main__":
    main()
