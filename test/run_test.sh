#!/usr/bin/env bash
# Teste de ponta a ponta: sobe o mock da LCU + o agente e verifica o comportamento.
# Uso: bash test/run_test.sh        (variáveis opcionais: PYTHON, MOCK_PORT, AGENT_PORT)
set -u
cd "$(dirname "$0")/.."
ROOT="$(pwd)"

if [ -n "${PYTHON:-}" ]; then PY="$PYTHON"
elif [ -x "$ROOT/.venv/Scripts/python.exe" ]; then PY="$ROOT/.venv/Scripts/python.exe"
elif [ -x "$ROOT/.venv/bin/python" ]; then PY="$ROOT/.venv/bin/python"
elif python3 -c 'import sys' >/dev/null 2>&1; then PY=python3
else PY=python; fi

MOCK_PORT=${MOCK_PORT:-18790}
AGENT_PORT=${AGENT_PORT:-18791}
DISC_PORT=${DISC_PORT:-18792}
BASE="http://127.0.0.1:$AGENT_PORT"
MOCK="http://127.0.0.1:$MOCK_PORT"
TMP="$(mktemp -d)"
# Python nativo no Windows precisa de caminhos C:/... (Git Bash usa /tmp/...)
winpath() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else echo "$1"; fi; }
LOCK="$(winpath "$TMP/lockfile")"
TOKFILE="$(winpath "$TMP/token")"
JAR="$TMP/cookies.txt"
export PYTHONIOENCODING=utf-8 PYTHONUTF8=1

PASS=0; FAIL=0; MOCK_PID=""; AGENT_PID=""
ok()   { PASS=$((PASS+1)); echo "  OK    $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  FALHA $1"; }
check(){ if [ "$2" = "$3" ]; then ok "$1"; else bad "$1 (esperado '$3', veio '$2')"; fi; }

cleanup() {
  [ -n "$AGENT_PID" ] && kill "$AGENT_PID" 2>/dev/null
  [ -n "$MOCK_PID" ] && kill "$MOCK_PID" 2>/dev/null
  wait 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
# py_json EXPR: lê JSON do stdin e imprime eval(EXPR) com d = objeto
py_json() { "$PY" -c "import json,sys
try: d=json.load(sys.stdin)
except Exception: d=None
try: print($1)
except Exception as e: print('ERRO', e)"; }
state() { curl -s -b "$JAR" "$BASE/api/state" | py_json "$1"; }
# wait_for DESCRICAO COMANDO VALOR_ESPERADO [segundos]
wait_for() {
  local i=0 got="" n=$(( ${4:-10} * 5 ))
  while [ $i -lt $n ]; do
    got="$(eval "$2" 2>/dev/null)"
    [ "$got" = "$3" ] && { ok "$1"; return 0; }
    sleep 0.2; i=$((i+1))
  done
  bad "$1 (esperado '$3', veio '$got')"; return 1
}
start_mock() {
  "$PY" test/mock_lcu.py --port "$MOCK_PORT" --lockfile "$LOCK" >>"$TMP/mock.log" 2>&1 &
  MOCK_PID=$!
}
calls() { curl -s "$MOCK/mock/calls" | py_json "$1"; }
mock_phase() { curl -s -X POST "$MOCK/mock/phase" -H 'Content-Type: application/json' -d "$1" >/dev/null; }
post() { curl -s -b "$JAR" -X POST -H 'Content-Type: application/json' -d "$2" "$BASE$1"; }

echo "== Rift Remote: teste de ponta a ponta (python: $PY)"
"$PY" -c "import aiohttp" 2>/dev/null || { echo "aiohttp não instalado para $PY (pip install -r requirements.txt)"; exit 2; }

echo "-- sintaxe Python"
"$PY" -m py_compile rift_remote.py test/mock_lcu.py && ok "py_compile" || bad "py_compile"

echo "-- subindo mock e agente"
start_mock
# AGENT pode apontar para o executável gerado (ex.: AGENT=dist/RiftRemote.exe)
if [ -n "${AGENT:-}" ]; then AGENT_CMD=("$AGENT"); echo "   agente: $AGENT"; else AGENT_CMD=("$PY" rift_remote.py); fi
AGENT_ARGS=(--host 127.0.0.1 --port "$AGENT_PORT" --lockfile "$LOCK" --token-file "$TOKFILE" --headless --discovery-port "$DISC_PORT"
            --capture-dir "$(winpath "$TMP/captures")")
# --log-file: o .exe não tem console, então as mensagens vão para arquivo
# RIFT_REMOTE_UPDATE_API: o botão "Atualizar" consulta o release falso do mock, não o GitHub.
RIFT_REMOTE_UPDATE_API="$MOCK/mock/release" "${AGENT_CMD[@]}" "${AGENT_ARGS[@]}" --log-file "$(winpath "$TMP/agent.log")" >/dev/null 2>&1 &
AGENT_PID=$!
wait_for "agente respondendo" "code $BASE/" "401" 15
TOKEN="$(cat "$TMP/token" 2>/dev/null)"
[ ${#TOKEN} -ge 16 ] && ok "token gerado no arquivo" || bad "token gerado no arquivo"

echo "-- autenticação"
check "401 sem token (/api/state)"         "$(code "$BASE/api/state")" "401"
check "401 sem token (/api/champs)"        "$(code "$BASE/api/champs")" "401"
check "401 sem token (POST /api/accept)"   "$(code -X POST "$BASE/api/accept")" "401"
check "401 com token errado (header)"      "$(code -H 'X-Token: errado' "$BASE/api/state")" "401"
check "401 com token errado (cookie)"      "$(code -b 'lc=errado' "$BASE/api/state")" "401"
check "401 com token errado (/?t=)"        "$(code "$BASE/?t=errado")" "401"
HDRS="$(curl -s -D - -o /dev/null -c "$JAR" "$BASE/?t=$TOKEN")"
check "login /?t=TOKEN redireciona (302)"  "$(echo "$HDRS" | head -1 | awk '{print $2}')" "302"
echo "$HDRS" | grep -i '^set-cookie: lc=' | grep -qi 'httponly' && ok "cookie HttpOnly" || bad "cookie HttpOnly"
echo "$HDRS" | grep -i '^set-cookie: lc=' | grep -qi 'samesite=strict' && ok "cookie SameSite=Strict" || bad "cookie SameSite=Strict"
check "página com cookie (200)"            "$(code -b "$JAR" "$BASE/")" "200"
curl -s -b "$JAR" "$BASE/" | grep -q 'Rift Remote' && ok "página contém o app" || bad "página contém o app"
PAGEID="$(curl -s -b "$JAR" "$BASE/" | grep -o "const PAGE_ID = '[0-9a-f]*'" | grep -o "[0-9a-f]\{12\}")"
check "página e estado têm a mesma versão (celular recarrega após atualizar o PC)" "$(curl -s -b "$JAR" "$BASE/api/state" | py_json "d['page'] == '$PAGEID' and len('$PAGEID') == 12")" "True"
check "manifest público do PWA"            "$(code "$BASE/?asset=manifest")" "200"
check "ícone do PWA é PNG"                 "$(curl -s "$BASE/?asset=icon-192" | head -c 4 | od -An -c | tr -d ' ')" "211PNG"
check "janela do PC abre no modo PC (/#pc)" "$(curl -s -o /dev/null -w '%{redirect_url}' "$BASE/?t=$TOKEN&view=pc" | sed 's#.*/#/#')" "/#pc"
check "login com &pair=1 vai para /#pair" "$(curl -s -o /dev/null -w '%{redirect_url}' "$BASE/?t=$TOKEN&pair=1" | sed 's#.*/#/#')" "/#pair"
check "401 sem token (/api/pair)"          "$(code "$BASE/api/pair")" "401"
check "/api/pair sem link no modo 127.0.0.1" "$(curl -s -b "$JAR" "$BASE/api/pair" | py_json "d['url']")" "None"
"${AGENT_CMD[@]}" "${AGENT_ARGS[@]}" --log-file "$(winpath "$TMP/second.log")" >/dev/null 2>&1
check "segunda execução detecta a primeira e sai" "$(grep -c 'já está rodando' "$TMP/second.log")" "1"
echo "-- app Android: ping, descoberta e APK"
check "/api/ping identifica o app" "$(curl -s -H "X-Token: $TOKEN" "$BASE/api/ping" | py_json "d['app'], len(d['id'])")" "rift-remote 16"
check "/api/ping sem token = 401" "$(code "$BASE/api/ping")" "401"
check "id do PC não contém o token" "$(curl -s -H "X-Token: $TOKEN" "$BASE/api/ping" | py_json "'$TOKEN' in json.dumps(d)")" "False"
# Desafio do app Android: o PC prova que conhece o token sem o celular precisar enviá-lo.
NONCE="0123456789abcdef0123456789abcdef"
HELLO="$(curl -s "$BASE/api/hello?n=$NONCE")"
check "/api/hello responde sem token, com o id do PC" "$(echo "$HELLO" | py_json "d['app'], len(d['id'])")" "rift-remote 16"
check "/api/hello prova o token (HMAC do desafio)" "$(echo "$HELLO" | py_json "__import__('hmac').new(b'$TOKEN', b'rift-remote-hello:$NONCE', 'sha256').hexdigest() == d['proof']")" "True"
check "/api/hello não revela o token" "$(echo "$HELLO" | py_json "'$TOKEN' in json.dumps(d)")" "False"
check "/api/hello com desafio inválido = 400" "$(code "$BASE/api/hello?n=curto")" "400"
check "/api/hello sem desafio = 400" "$(code "$BASE/api/hello")" "400"
# Pareamento pela câmera: QR riftremote://pair?u=<link do PC> abre o app Android.
check "link do QR do app (riftremote://)" "$("$PY" -c "import rift_remote as l; print(l.app_pair_url('http://10.0.0.5:8787/?t=abc'))")" "riftremote://pair?u=http%3A%2F%2F10.0.0.5%3A8787%2F%3Ft%3Dabc"
check "/api/paired sem token = 401" "$(code "$BASE/api/paired")" "401"
P0="$(curl -s -b "$JAR" "$BASE/api/paired" | py_json "d['n']")"
curl -s -o /dev/null -A "Mozilla/5.0 Chrome RiftRemoteApp/2" "$BASE/?t=$TOKEN"
check "janela do PC percebe o app pareando" "$(curl -s -b "$JAR" "$BASE/api/paired" | py_json "d['n'] - $P0")" "1"
curl -s -o /dev/null -A "Mozilla/5.0 Chrome" "$BASE/?t=$TOKEN"
check "navegador comum não conta como app pareado" "$(curl -s -b "$JAR" "$BASE/api/paired" | py_json "d['n'] - $P0")" "1"
curl -s -o /dev/null -A "RiftRemoteApp/2" "$BASE/?t=errado"
check "token errado não conta como pareado" "$(curl -s -b "$JAR" "$BASE/api/paired" | py_json "d['n'] - $P0")" "1"
# Ordem da seleção no celular: escolhas dos campeões, sua escolha, solicitações de troca.
check "layout: campeões, sua escolha e trocas, nessa ordem" "$(curl -s -b "$JAR" "$BASE/" | "$PY" -c "import re,sys
h=sys.stdin.read(); o=lambda i: int(re.search(r'id=\"'+i+r'\" class=\"[^\"]*\bo(\d)', h).group(1))
print(o('pickPanel') < o('teamPanel') < o('mePanel') < o('swapPanel'))")" "True"
curl -s -b "$JAR" "$BASE/" | grep -q 'id="turnBanner"' && ok "página tem a faixa 'Sua vez'" || bad "página tem a faixa 'Sua vez'"

echo "-- atualização (release falso do mock)"
check "comparação de versões" "$("$PY" -c "import rift_remote as l; v=l.version_tuple; print(v('v2.10.0') > v('2.9.9'), v('2.4.2') == (2,4,2), v('beta'), v('v1.2'))")" "True True None None"
check "release sem instalador ou prévio é ignorado" "$("$PY" -c "import rift_remote as l
print(l.pick_release({'tag_name':'v3.0.0','prerelease':True}), l.pick_release({'tag_name':'v3.0.0','assets':[]})['exe'] == '')")" "None True"
check "/api/update/check sem token = 401" "$(code "$BASE/api/update/check")" "401"
check "/api/update/check acha a versão nova" "$(curl -s -b "$JAR" "$BASE/api/update/check" | py_json "d['ok'], d['latest'], d['newer']")" "True 99.0.0 True"
check "fora do app instalado não oferece instalar" "$(curl -s -b "$JAR" "$BASE/api/update/check" | py_json "d['canInstall']")" "False"
check "instalar fora do app instalado = 409" "$(code -b "$JAR" -X POST -H 'Content-Type: application/json' -d '{}' "$BASE/api/update/install")" "409"
check "POST /api/update/install com Origin estranha = 403" "$(code -b "$JAR" -X POST -H 'Origin: http://evil.example' -H 'Content-Type: application/json' -d '{}' "$BASE/api/update/install")" "403"
UPD="$("$PY" - "$MOCK" "$(winpath "$TMP/upd")" <<'PYEOF'
import asyncio, sys
import rift_remote as l
base, folder = sys.argv[1], sys.argv[2]
rel = {"version": "99.0.0", "name": "RiftRemote-Setup-99.0.0.exe", "exe": base + "/mock/dl/setup.exe", "sha": base + "/mock/dl/setup.exe.sha256"}
p = asyncio.run(l.download_update(rel, folder))
ok = p.read_bytes().startswith(b"MZ")
try:
    asyncio.run(l.download_update(dict(rel, sha=base + "/mock/dl/errado.sha256"), folder)); bad = "aceitou"
except ValueError:
    bad = "recusou"
import pathlib
print(ok, bad, [f.name for f in pathlib.Path(folder).iterdir()])
PYEOF
)"
check "download confere o SHA-256 (certo aceita, errado recusa e não deixa sobra)" "$UPD" "True recusou []"
DISC="$("$PY" - "$DISC_PORT" <<'PYEOF'
import json, socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(3)
s.sendto(b"errado", ("127.0.0.1", int(sys.argv[1])))
s.sendto(b"RIFTREMOTE?", ("127.0.0.1", int(sys.argv[1])))
d = json.loads(s.recvfrom(2048)[0]); print(d["app"], d["port"], "token" in json.dumps(d).lower())
PYEOF
)"
check "descoberta UDP responde app e porta" "$DISC" "rift-remote $AGENT_PORT False"
APKC="$(code -H "X-Token: $TOKEN" "$BASE/download/rift-remote.apk")"
case "$APKC" in 200|404) ok "download do APK responde ($APKC)";; *) bad "download do APK ($APKC)";; esac
check "download do APK sem token = 401" "$(code "$BASE/download/rift-remote.apk")" "401"
check "download do APK com ?t=errado = 401" "$(code "$BASE/download/rift-remote.apk?t=errado")" "401"
check "?t= não vale para outras rotas" "$(code "$BASE/api/state?t=$TOKEN")" "401"
check "POST com Origin estranha = 403"     "$(code -b "$JAR" -X POST -H 'Origin: http://evil.example' -H 'Content-Type: application/json' -d '{}' "$BASE/api/accept")" "403"

echo "-- estado inicial"
wait_for "conectado à LCU, fase Lobby" "state \"d['connected'], d['phase']\"" "True Lobby" 15
check "autoAccept começa desligado" "$(state "d['autoAccept']")" "False"

echo "-- busca de partida"
post /api/search '{"start":true}' >/dev/null
wait_for "POST search chegou ao mock" "calls \"[c['method'] for c in d if c['path'].endswith('/matchmaking/search')]\"" "['POST']"
wait_for "fase Matchmaking com tempo na fila" "state \"d['phase'], d['search']['timeInQueue']\"" "Matchmaking 12"
post /api/search '{"start":false}' >/dev/null
wait_for "DELETE search (cancelar) chegou ao mock" "calls \"[c['method'] for c in d if c['path'].endswith('/matchmaking/search')]\"" "['POST', 'DELETE']"

echo "-- auto-aceite"
check "liga aceitar automaticamente" "$(post /api/auto '{"on":true}' | py_json "d['autoAccept']")" "True"
mock_phase '{"phase":"ReadyCheck"}'
wait_for "auto-aceite enviou accept na fase ReadyCheck" "calls \"sum(1 for c in d if c['path']=='/lol-matchmaking/v1/ready-check/accept')\"" "1"
wait_for "estado mostra 'Accepted' (aguardando os outros)" "state \"d['readyCheck']['response']\"" "Accepted"
sleep 0.5
check "accept enviado uma única vez" "$(calls "sum(1 for c in d if c['path']=='/lol-matchmaking/v1/ready-check/accept')")" "1"
post /api/auto '{"on":false}' >/dev/null

echo "-- seleção de campeões (escolha)"
curl -s -X DELETE "$MOCK/mock/calls" >/dev/null
mock_phase '{"phase":"ChampSelect","turn":"pick"}'
wait_for "minha vez de escolher (mine.type=pick)" "state \"d['champSelect']['mine']['type'], d['champSelect']['mine']['id']\"" "pick 13"
check "available = pickable-champion-ids" "$(state "d['champSelect']['available']")" "[1, 22, 103, 266]"
check "5 slots do meu time com rota"      "$(state "[p['pos'] for p in d['champSelect']['myTeam']]")" "['top', 'jungle', 'middle', 'bottom', 'utility']"
check "bans dos dois times"               "$(state "d['champSelect']['bans']['mine'], d['champSelect']['bans']['theirs']")" "[84] [1]"
check "temporizador"                       "$(state "round(d['champSelect']['timeLeft'])")" "30"
check "hover numa ação que não é minha = 409" "$(code -b "$JAR" -X POST -H 'Content-Type: application/json' -d '{"actionId":11,"championId":103}' "$BASE/api/hover")" "409"
check "hover responde ok" "$(post /api/hover '{"actionId":13,"championId":103}' | py_json "d['ok']")" "True"
check "hover chegou ao mock (PATCH)" "$(calls "[(c['method'],c['path'],c['body']) for c in d][0]")" "('PATCH', '/lol-champ-select/v1/session/actions/13', {'championId': 103})"
wait_for "estado reflete o hover" "state \"d['champSelect']['mine']['championId']\"" "103"
check "lock responde ok" "$(post /api/lock '{"actionId":13,"championId":103}' | py_json "d['ok']")" "True"
check "lock chegou ao mock (POST complete)" "$(calls "[c['path'] for c in d if c['method']=='POST']")" "['/lol-champ-select/v1/session/actions/13/complete']"
wait_for "após o lock não é mais minha vez" "state \"d['champSelect']['mine'], d['champSelect']['myTeam'][2]['championId']\"" "None 103"

echo "-- seleção de campeões (ban)"
mock_phase '{"phase":"ChampSelect","turn":"ban"}'
wait_for "minha vez de banir usa bannable-champion-ids" "state \"d['champSelect']['mine']['type'], d['champSelect']['available']\"" "ban [1, 22, 84, 103, 266]"
check "bans inimigos ocultos durante a fase de bans" "$(state "d['champSelect']['bans']['theirs']")" "[]"

echo "-- modos de jogo: lobby"
msess() { curl -s "$MOCK/mock/session" | py_json "$1"; }
pcode() { code -b "$JAR" -X POST -H 'Content-Type: application/json' -d "$2" "$BASE$1"; }
lastcall() { calls "[(c['method'],c['path'],c['body']) for c in d if c['path'].startswith('$1')][-1]"; }
mock_phase '{"phase":"Lobby","mode":"draft"}'
wait_for "lobby ranqueado mostra a fila e as rotas" "state \"d['lobby']['kind'], d['lobby']['name'], d['lobby']['showPositions'], d['lobby']['quickPlay']\"" "classic Ranqueada Solo/Duo True False"
check "escolher rotas responde ok" "$(post /api/positions '{"first":"MIDDLE","second":"TOP"}' | py_json "d['ok']")" "True"
check "rotas chegaram ao cliente" "$(lastcall /lol-lobby/v2/lobby/members)" "('PUT', '/lol-lobby/v2/lobby/members/localMember/position-preferences', {'firstPreference': 'MIDDLE', 'secondPreference': 'TOP'})"
wait_for "estado reflete as rotas" "state \"d['lobby']['positions']['first'], d['lobby']['positions']['second']\"" "MIDDLE TOP"
check "rota inválida = 400" "$(pcode /api/positions '{"first":"MEIO"}')" "400"
mock_phase '{"phase":"Lobby","mode":"swiftplay"}'
wait_for "Jogo Dinâmico: lobby pede campeões" "state \"d['lobby']['kind'], d['lobby']['quickPlay'], len(d['lobby']['slots'])\"" "swiftplay True 2"
check "campeões disponíveis (seus, grátis e alugados)" "$(curl -s -b "$JAR" "$BASE/api/owned")" "[1, 22, 103, 266]"
check "slot do Jogo Dinâmico responde ok" "$(post /api/slots '{"index":0,"championId":103,"position":"MIDDLE"}' | py_json "d['ok']")" "True"
check "slot gravado com skin e runas rápidas" "$(msess "d['slots'][0]['championId'], d['slots'][0]['skinId'], d['slots'][0]['positionPreference'], d['slots'][0]['perks']")" "103 103000 MIDDLE perks-103-middle"
post /api/slots '{"index":1,"championId":1,"position":"JUNGLE"}' >/dev/null
check "selva recebe Golpear" "$(msess "d['slots'][1]['spell1'], d['slots'][1]['spell2']")" "11 4"
check "slot inválido = 400" "$(pcode /api/slots '{"index":5,"championId":1,"position":"TOP"}')" "400"
check "comando de seleção fora da seleção = 409" "$(pcode /api/spells '{"spell1":4,"spell2":14}')" "409"

echo "-- modos de jogo: Summoner's Rift (escolha alternada)"
curl -s -X DELETE "$MOCK/mock/calls" >/dev/null
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"draft"}'
wait_for "modo detectado: escolha alternada" "state \"d['champSelect']['mode']['kind'], d['champSelect']['mode']['queueId']\"" "draft 420"
check "feitiços do Summoner's Rift" "$(state "[o['id'] for o in d['champSelect']['spellOptions']]")" "[4, 14, 7, 11]"
check "trocas oferecidas pelo cliente" "$(state "[(s['kind'], s['cell'], s['state']) for s in d['champSelect']['swaps']]")" "[('pickOrder', 0, 'AVAILABLE'), ('position', 3, 'RECEIVED')]"
check "página de runas atual" "$(state "d['champSelect']['runePage']")" "{'id': 101, 'name': 'Minha página', 'keystone': 8005, 'editable': True}"
check "trocar feitiços responde ok" "$(post /api/spells '{"spell1":4,"spell2":11}' | py_json "d['ok']")" "True"
check "feitiços chegaram ao cliente" "$(lastcall /lol-champ-select/v1/session/my-selection)" "('PATCH', '/lol-champ-select/v1/session/my-selection', {'spell1Id': 4, 'spell2Id': 11})"
check "feitiço de outro modo = 400" "$(pcode /api/spells '{"spell1":4,"spell2":32}')" "400"
check "feitiços repetidos = 400" "$(pcode /api/spells '{"spell1":4,"spell2":4}')" "400"
check "aceitar troca de rota responde ok" "$(post /api/swap '{"kind":"position","id":8,"verb":"accept"}' | py_json "d['ok']")" "True"
check "troca de rota chegou ao cliente" "$(lastcall /lol-champ-select/v1/session/position-swaps)" "('POST', '/lol-champ-select/v1/session/position-swaps/8/accept', None)"
check "pedir troca de ordem responde ok" "$(post /api/swap '{"kind":"pickOrder","id":7,"verb":"request"}' | py_json "d['ok']")" "True"
check "ação de troca fora do estado = 409" "$(pcode /api/swap '{"kind":"pickOrder","id":7,"verb":"accept"}')" "409"
check "tipo de troca inválido = 400" "$(pcode /api/swap '{"kind":"x","id":7,"verb":"accept"}')" "400"
wait_for "estado mostra o pedido enviado" "state \"[(s['kind'], s['state']) for s in d['champSelect']['swaps']]\"" "[('pickOrder', 'SENT')]"

echo "-- runas, skins e imagens"
check "runas: páginas, árvores e recomendadas" "$(curl -s -b "$JAR" "$BASE/api/runes?champion=103&position=middle" | py_json "len(d['pages']), len(d['styles']), len(d['recommended']), d['perks']['8005']['desc']")" "2 5 1 Efeito 8005"
check "recomendada vira lista de ids (o cliente manda objetos)" "$(curl -s -b "$JAR" "$BASE/api/runes?champion=103&position=middle" | py_json "d['recommended'][0]['selectedPerkIds'], d['recommended'][0]['label']")" "[8112, 8126, 8140, 8135, 9101, 9104, 5008, 5010, 5001] Dano de combo"
REC='{"pageId":101,"primaryStyleId":8100,"subStyleId":8000,"selectedPerkIds":[8112,8126,8140,8135,9101,9104,5008,5010,5001],"name":"Ahri meio"}'
check "gravar runa recomendada responde ok" "$(post /api/runes/save "$REC" | py_json "d['ok']")" "True"
check "página editada no cliente" "$(msess "d['pages'][0]['name'], d['pages'][0]['primaryStyleId'], d['pages'][0]['selectedPerkIds'][0]")" "Ahri meio 8100 8112"
check "página usada depois de gravar" "$(lastcall /lol-perks/v1/currentpage)" "('PUT', '/lol-perks/v1/currentpage', 101)"
check "secundárias da mesma fileira = 400" "$(pcode /api/runes/save '{"pageId":101,"primaryStyleId":8100,"subStyleId":8000,"selectedPerkIds":[8112,8126,8140,8135,9101,9111,5008,5010,5001]}')" "400"
check "runa fora da árvore = 400" "$(pcode /api/runes/save '{"pageId":101,"primaryStyleId":8100,"subStyleId":8000,"selectedPerkIds":[8005,8126,8140,8135,9101,9104,5008,5010,5001]}')" "400"
check "página com 8 runas = 400" "$(pcode /api/runes/save '{"pageId":101,"primaryStyleId":8100,"subStyleId":8000,"selectedPerkIds":[8112,8126,8140,8135,9101,9104,5008,5010]}')" "400"
check "página fixa não é editada = 409" "$(pcode /api/runes/save "${REC/101/102}")" "409"
check "usar outra página responde ok" "$(post /api/runes/current '{"pageId":102}' | py_json "d['ok']")" "True"
check "página atual trocada" "$(msess "[p['current'] for p in d['pages']]")" "[False, True]"
check "skins e cromas com posse" "$(curl -s -b "$JAR" "$BASE/api/skins" | py_json "[(s['id'] % 1000, s['owned'], bool(s.get('chroma'))) for s in d]")" "[(0, True, False), (1, False, False), (2, True, True)]"
check "escolher skin responde ok" "$(post /api/skin '{"skinId":22002}' | py_json "d['ok']")" "True"
check "imagem do cliente via proxy" "$(code -b "$JAR" "$BASE/api/asset?p=/lol-game-data/assets/v1/perk-images/p8005.png")" "200"
check "proxy de imagem recusa outra API" "$(code -b "$JAR" "$BASE/api/asset?p=/lol-champ-select/v1/session")" "404"
check "proxy de imagem recusa .." "$(code -b "$JAR" "$BASE/api/asset?p=/lol-game-data/assets/../../lol-perks/v1/pages.png")" "404"
check "proxy de imagem exige token" "$(code "$BASE/api/asset?p=/lol-game-data/assets/v1/perk-images/p8005.png")" "401"

echo "-- modos de jogo: planejamento"
curl -s -X DELETE "$MOCK/mock/calls" >/dev/null
mock_phase '{"phase":"ChampSelect","turn":"none","mode":"draft","planning":true}'
wait_for "planejamento: intenção liberada antes da vez" "state \"d['champSelect']['mine'], d['champSelect']['intent']['actionId'], d['champSelect']['available']\"" "None 13 [1, 22, 103, 266]"
check "declarar intenção responde ok" "$(post /api/intent '{"actionId":13,"championId":22}' | py_json "d['ok']")" "True"
check "intenção chegou ao cliente (sem travar)" "$(calls "[(c['method'],c['path'],c['body']) for c in d]")" "[('PATCH', '/lol-champ-select/v1/session/actions/13', {'championId': 22})]"
check "intenção em outra ação = 409" "$(pcode /api/intent '{"actionId":11,"championId":22}')" "409"
check "lock no planejamento = 409" "$(pcode /api/lock '{"actionId":13,"championId":22}')" "409"

echo "-- modos de jogo: escolha às cegas"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"blind"}'
wait_for "escolha às cegas sem bans nem inimigos" "state \"d['champSelect']['mode']['kind'], d['champSelect']['bans']['enabled'], d['champSelect']['theirTeam'], d['champSelect']['mine']['id']\"" "blind False [] 13"
check "às cegas: sem aviso de primeiro/último" "$(state "d['champSelect']['firstPick']")" "None"

echo "-- modos de jogo: ARAM"
curl -s -X DELETE "$MOCK/mock/calls" >/dev/null
mock_phase '{"phase":"ChampSelect","turn":"none","mode":"aram"}'
wait_for "ARAM: campeão sorteado, banco e reroll" "state \"d['champSelect']['mode']['kind'], d['champSelect']['me']['championId'], d['champSelect']['bench'], d['champSelect']['reroll']\"" "aram 22 [{'championId': 84, 'priority': False}] {'allowed': True, 'remaining': 1}"
check "ARAM: feitiços do modo" "$(state "[o['id'] for o in d['champSelect']['spellOptions']]")" "[4, 14, 7, 32]"
check "ARAM: troca com aliado (só as válidas)" "$(state "[(s['kind'], s['cell'], s['state']) for s in d['champSelect']['swaps']]")" "[('trade', 1, 'AVAILABLE')]"
check "ARAM: sem grade de escolha" "$(state "d['champSelect']['mine'], d['champSelect']['available']")" "None []"
check "pegar do banco responde ok" "$(post /api/bench '{"championId":84}' | py_json "d['ok']")" "True"
check "troca com o banco chegou ao cliente" "$(lastcall /lol-champ-select/v1/session/bench)" "('POST', '/lol-champ-select/v1/session/bench/swap/84', None)"
wait_for "meu campeão veio do banco e o antigo foi para o banco" "state \"d['champSelect']['me']['championId'], [b['championId'] for b in d['champSelect']['bench']]\"" "84 [22]"
check "campeão fora do banco = 409" "$(pcode /api/bench '{"championId":103}')" "409"
check "reroll responde ok" "$(post /api/reroll '{}' | py_json "d['ok']")" "True"
wait_for "reroll gastou a rolagem" "state \"d['champSelect']['reroll']['remaining'], d['champSelect']['me']['championId']\"" "0 1"
check "reroll sem rolagens = 409" "$(pcode /api/reroll '{}')" "409"
check "pedir troca com aliado responde ok" "$(post /api/swap '{"kind":"trade","id":5,"verb":"request"}' | py_json "d['ok']")" "True"
check "pedido de troca chegou ao cliente" "$(lastcall /lol-champ-select/v1/session/champion-swaps)" "('POST', '/lol-champ-select/v1/session/champion-swaps/5/request', None)"

echo "-- modos de jogo: ARAM: Desordem"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"mayhem"}'
wait_for "Desordem: só as opções sorteadas" "state \"d['champSelect']['mode']['kind'], d['champSelect']['subset'], d['champSelect']['available'], d['champSelect']['mine']['id']\"" "mayhem True [22, 103, 266] 13"
check "Desordem: banco com as sobras do time" "$(state "d['champSelect']['bench']")" "[{'championId': 84, 'priority': True}, {'championId': 1, 'priority': False}]"
check "Desordem: pedido de troca recebido" "$(state "[(s['kind'], s['id'], s['state']) for s in d['champSelect']['swaps']]")" "[('trade', 5, 'RECEIVED')]"
check "Desordem: escolher entre as opções" "$(post /api/lock '{"actionId":13,"championId":103}' | py_json "d['ok']")" "True"
check "recusar troca responde ok" "$(post /api/swap '{"kind":"trade","id":5,"verb":"decline"}' | py_json "d['ok']")" "True"

echo "-- modos de jogo: Arena"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"arena"}'
wait_for "Arena: dupla, sem inimigos e sem runas" "state \"d['champSelect']['mode']['kind'], len(d['champSelect']['myTeam']), d['champSelect']['theirTeam'], d['champSelect']['runes'], d['champSelect']['runePage']\"" "arena 2 [] False None"
check "Arena: feitiços fixos (sem seletor)" "$(state "d['champSelect']['spellOptions'], d['champSelect']['me']['spell1']")" "[] 2202"
check "Arena: minha vez de escolher" "$(state "d['champSelect']['mine']['id'], d['champSelect']['mine']['type']")" "12 pick"
check "Arena: feitiço não disponível = 400" "$(pcode /api/spells '{"spell1":4,"spell2":14}')" "400"
check "Arena: opção Bravura na minha vez" "$(state "d['champSelect']['bravery']")" "True"
check "Arena: marcar Bravura responde ok" "$(post /api/hover '{"actionId":12,"championId":-3}' | py_json "d['ok']")" "True"
check "Arena: confirmar Bravura responde ok" "$(post /api/lock '{"actionId":12,"championId":-3}' | py_json "d['ok']")" "True"
check "Arena: Bravura chegou ao cliente (-3)" "$(msess "[a['championId'] for g in d['session']['actions'] for a in g if a['id']==12][0]")" "-3"

echo "-- banimento: cliente sem lista de banimento"
mock_phase '{"phase":"ChampSelect","turn":"ban","mode":"draft","emptyBans":true}'
wait_for "ban com lista vazia mostra todos os campeões" "state \"d['champSelect']['mine']['type'], d['champSelect']['available'], d['champSelect']['bravery']\"" "ban [1, 22, 84, 103, 266] False"
check "Bravura fora da Arena = 400" "$(pcode /api/hover '{"actionId":3,"championId":-3}')" "400"
check "confirmar ban responde ok" "$(post /api/lock '{"actionId":3,"championId":103}' | py_json "d['ok']")" "True"
check "ban chegou ao cliente" "$(msess "[a['championId'] for g in d['session']['actions'] for a in g if a['id']==3][0]")" "103"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"draft"}'
wait_for "escolha normal sem Bravura" "state \"d['champSelect']['mine']['type'], d['champSelect']['bravery']\"" "pick False"
check "Bravura em escolha normal = 400" "$(pcode /api/lock '{"actionId":13,"championId":-3}')" "400"

echo "-- modos de jogo: Rift Clássico"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"classicrift"}'
wait_for "Rift Clássico detectado com feitiços próprios" "state \"d['champSelect']['mode']['kind'], d['champSelect']['mode']['mapId'], [o['id'] for o in d['champSelect']['spellOptions']]\"" "classicrift 453 [4, 71, 73]"
check "Rift Clássico: meu time escolhe primeiro" "$(state "d['champSelect']['firstPick']")" "True"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"classicrift","lastPick":true}'
wait_for "lado vermelho: meu time escolhe por último" "state \"d['champSelect']['firstPick']\"" "False"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"classicrift"}'
wait_for "de volta ao Rift Clássico" "state \"d['champSelect']['firstPick']\"" "True"
check "Rift Clássico: só campeões clássicos para escolher" "$(state "d['champSelect']['available']")" "[60001, 60022]"
mock_phase '{"phase":"ChampSelect","turn":"ban","mode":"classicrift"}'
wait_for "Rift Clássico: só clássicos para banir" "state \"d['champSelect']['mine']['type'], d['champSelect']['available']\"" "ban [60001]"
mock_phase '{"phase":"ChampSelect","turn":"ban","mode":"classicrift","emptyBans":true}'
wait_for "Rift Clássico sem lista de ban: só clássicos" "state \"d['champSelect']['mine']['type'], d['champSelect']['available']\"" "ban [60001, 60022]"
mock_phase '{"phase":"ChampSelect","turn":"ban","mode":"draft","emptyBans":true}'
wait_for "outros modos sem lista de ban: sem clássicos" "state \"d['champSelect']['mode']['kind'], d['champSelect']['available']\"" "draft [1, 22, 84, 103, 266]"

echo "-- modos de jogo: Modo de Treino"
curl -s -X DELETE "$MOCK/mock/calls" >/dev/null
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"practicetool"}'
wait_for "Modo de Treino: minha vez (ação de id 0)" "state \"d['champSelect']['mode']['gameMode'], d['champSelect']['mine']['id'], d['champSelect']['mine']['type']\"" "PRACTICETOOL 0 pick"
check "Modo de Treino: feitiços e runas disponíveis" "$(state "[o['id'] for o in d['champSelect']['spellOptions']], d['champSelect']['runes']")" "[4, 14, 7, 11] True"
check "hover na ação 0 responde ok" "$(post /api/hover '{"actionId":0,"championId":22}' | py_json "d['ok']")" "True"
wait_for "campeão marcado aparece antes de confirmar" "state \"d['champSelect']['me']['championId'], d['champSelect']['me']['hover']\"" "0 22"
check "feitiços antes de confirmar" "$(post /api/spells '{"spell1":4,"spell2":11}' | py_json "d['ok']")" "True"
check "confirmar na ação 0 responde ok" "$(post /api/lock '{"actionId":0,"championId":22}' | py_json "d['ok']")" "True"
check "confirmação enviada sem corpo" "$(calls "[(c['method'],c['path'],c['body']) for c in d if c['path'].endswith('/complete')][-1]")" "('POST', '/lol-champ-select/v1/session/actions/0/complete', None)"
check "sem efeito, confirma de outra forma" "$(lastcall /lol-champ-select/v1/session/actions/0)" "('PATCH', '/lol-champ-select/v1/session/actions/0', {'championId': 22, 'completed': True})"
wait_for "campeão confirmado no Modo de Treino" "state \"d['champSelect']['mine'], d['champSelect']['me']['championId']\"" "None 22"

echo "-- gravação de diagnóstico"
check "ligar gravação" "$(post /api/capture '{"on":true}' | py_json "d['capture']")" "True"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"mayhem"}'
CAPF="$TMP/captures/KIWI-champselect-777.json"
wait_for "sessão gravada em arquivo" "test -s '$CAPF' && echo sim" "sim"
check "gravação esconde nomes, ids e chat" "$(grep -c 'Jogador\|puuid-\|segredo\|BR1' "$CAPF")" "0"
check "gravação guarda a estrutura do modo" "$("$PY" -c "import json,sys; d=json.load(open(sys.argv[1],encoding='utf-8')); print(d['raw']['allowSubsetChampionPicks'], d['summary']['subset'], d['raw']['myTeam'][0]['gameName'])" "$(winpath "$CAPF")")" "True True ***"
check "desligar gravação" "$(post /api/capture '{"on":false}' | py_json "d['capture']")" "False"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"draft"}'
wait_for "de volta ao Summoner's Rift" "state \"d['champSelect']['mode']['kind']\"" "draft"

echo "-- convites, jogar de novo e reconectar"
mock_phase '{"phase":"None"}'
check "sem convites" "$(state "d['invites']")" "[]"
curl -s -X POST "$MOCK/mock/invite" -H 'Content-Type: application/json' -d '{"id":"inv-1"}' >/dev/null
wait_for "convite recebido com nome e fila" "state \"d['invites']\"" "[{'id': 'inv-1', 'from': 'Amigo', 'queue': 'ARAM'}]"
check "convite que não existe = 409" "$(pcode /api/invite '{"id":"inv-9","accept":true}')" "409"
check "aceitar convite responde ok" "$(post /api/invite '{"id":"inv-1","accept":true}' | py_json "d['ok']")" "True"
check "aceite chegou ao cliente" "$(lastcall /lol-lobby/v2/received-invitations)" "('POST', '/lol-lobby/v2/received-invitations/inv-1/accept', None)"
wait_for "entrou no lobby do amigo" "state \"d['phase'], d['invites']\"" "Lobby []"
curl -s -X POST "$MOCK/mock/invite" -H 'Content-Type: application/json' -d '{"id":"inv-2"}' >/dev/null
wait_for "segundo convite" "state \"len(d['invites'])\"" "1"
check "recusar convite responde ok" "$(post /api/invite '{"id":"inv-2","accept":false}' | py_json "d['ok']")" "True"
wait_for "convite recusado some e fica no lobby" "state \"d['phase'], d['invites']\"" "Lobby []"
check "jogar de novo fora do fim de jogo = 409" "$(pcode /api/play-again '{}')" "409"
mock_phase '{"phase":"EndOfGame"}'
wait_for "fim de jogo permite jogar de novo" "state \"d['phase'], d['postGame']\"" "EndOfGame True"
check "jogar de novo responde ok" "$(post /api/play-again '{}' | py_json "d['ok']")" "True"
wait_for "voltou ao lobby" "state \"d['phase'], d['postGame']\"" "Lobby False"
check "reconectar sem partida = 409" "$(pcode /api/reconnect '{}')" "409"
mock_phase '{"phase":"Reconnect"}'
wait_for "fase de reconexão" "state \"d['phase']\"" "Reconnect"
check "reconectar responde ok" "$(post /api/reconnect '{}' | py_json "d['ok']")" "True"
wait_for "voltou para a partida" "state \"d['phase']\"" "InProgress"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"draft"}'
wait_for "de volta à seleção" "state \"d['champSelect']['mode']['kind']\"" "draft"

echo "-- diagnóstico automático (sempre ligado, só em erro)"
nerr() { ls "$TMP"/captures/erro-*-"$1".json 2>/dev/null | wc -l | tr -d ' '; }
check "sem erro, sem relatório" "$(nerr recusado)" "0"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"draft","refuse":true}'
wait_for "seleção pronta" "state \"d['champSelect']['mine']['type']\"" "pick"
post /api/hover '{"actionId":13,"championId":22}' >/dev/null
wait_for "comando recusado gera relatório" "nerr recusado" "1"
ERRF="$(ls "$TMP"/captures/erro-*-recusado.json | head -1)"
check "relatório esconde nomes, ids e chat" "$(grep -c 'Jogador\|puuid-\|segredo\|BR1' "$ERRF")" "0"
check "relatório traz pedido, resposta, sessão e log" "$("$PY" -c "import json,sys; d=json.load(open(sys.argv[1],encoding='utf-8')); print(d['detail']['request'], d['detail']['status'], 'mock' in d['detail']['answer'], d['champSelect']['raw']['myTeam'][0]['gameName'], d['champSelect']['summary']['mine']['id'], any('recusou' in l for l in d['log']))" "$(winpath "$ERRF")")" "PATCH /lol-champ-select/v1/session/actions/13 500 True *** 13 True"
post /api/hover '{"actionId":13,"championId":22}' >/dev/null; sleep 1
check "mesmo erro repetido não vira outro arquivo" "$(nerr recusado)" "1"
check "erro da página é aceito" "$(post /api/report '{"msg":"TypeError: x is null","where":"index:1:2","view":"ios"}' | py_json "d['ok']")" "True"
wait_for "erro da página gera relatório" "nerr pagina" "1"
mock_phase '{"phase":"ChampSelect","turn":"pick","mode":"draft"}'
wait_for "cliente volta a aceitar" "post /api/hover '{\"actionId\":13,\"championId\":22}' | py_json \"d['ok']\"" "True"

echo "-- campeões e ícones (proxy + cache)"
check "lista de campeões" "$(curl -s -b "$JAR" "$BASE/api/champs" | py_json "sorted(c['name'] for c in d if not c['classic'])")" "['Aatrox', 'Ahri', 'Akali', 'Annie', 'Ashe']"
check "versões clássicas marcadas" "$(curl -s -b "$JAR" "$BASE/api/champs" | py_json "[c['id'] for c in d if c['classic']]")" "[60001, 60022]"
check "ícone via proxy (200)" "$(code -b "$JAR" "$BASE/api/icon/103")" "200"
check "ícone inválido = 404" "$(code -b "$JAR" "$BASE/api/icon/abc")" "404"

echo "-- WebSocket"
WSOUT="$("$PY" - "$AGENT_PORT" "$TOKEN" "$MOCK_PORT" <<'EOF'
import asyncio, json, sys, aiohttp
port, token, mport = sys.argv[1], sys.argv[2], sys.argv[3]
async def main():
    async with aiohttp.ClientSession(cookies={"lc": token}) as s:
        async with s.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
            first = json.loads((await ws.receive(timeout=5)).data)
            print("inicial", first["connected"], first["phase"])
            await s.post(f"http://127.0.0.1:{mport}/mock/phase", json={"phase": "InProgress"})
            while True:
                m = json.loads((await ws.receive(timeout=5)).data)
                if m["phase"] == "InProgress":
                    print("push", m["phase"]); break
        try:
            async with aiohttp.ClientSession() as s2:
                async with s2.ws_connect(f"http://127.0.0.1:{port}/ws"):
                    print("sem-token conectou")
        except aiohttp.WSServerHandshakeError as e:
            print("sem-token", e.status)
asyncio.run(main())
EOF
)"
echo "$WSOUT" | grep -q '^inicial True ChampSelect' && ok "WebSocket entrega o estado inicial" || bad "WebSocket entrega o estado inicial ($WSOUT)"
echo "$WSOUT" | grep -q '^push InProgress' && ok "WebSocket entrega mudança de fase" || bad "WebSocket entrega mudança de fase"
echo "$WSOUT" | grep -q '^sem-token 401' && ok "WebSocket sem token = 401" || bad "WebSocket sem token = 401"

echo "-- LoL fechado (mock desligado)"
kill "$MOCK_PID" 2>/dev/null; wait "$MOCK_PID" 2>/dev/null; MOCK_PID=""
rm -f "$TMP/lockfile"
wait_for "estado vira 'LoL fechado'" "state \"d['connected']\"" "False" 15
ANY500=0
for ep in "GET /api/state" "GET /api/champs" "GET /api/icon/1" "GET /api/icon/999" "GET /" "GET /api/hello?n=$NONCE" "GET /api/paired" "GET /api/update/check" "POST /api/update/install" \
          "GET /api/runes" "GET /api/skins" "GET /api/owned" "GET /api/asset?p=/lol-game-data/assets/v1/x.png"           "POST /api/accept" "POST /api/decline" "POST /api/search" "POST /api/hover" "POST /api/lock" "POST /api/auto"           "POST /api/spells" "POST /api/skin" "POST /api/bench" "POST /api/reroll" "POST /api/swap" "POST /api/intent"           "POST /api/runes/current" "POST /api/runes/save" "POST /api/positions" "POST /api/slots" "POST /api/capture" "POST /api/report" "POST /api/invite" "POST /api/play-again" "POST /api/reconnect"; do
  set -- $ep
  if [ "$1" = GET ]; then c="$(code -b "$JAR" "$BASE$2")"
  else c="$(code -b "$JAR" -X POST -H 'Content-Type: application/json' -d '{"actionId":13,"championId":1,"start":true}' "$BASE$2")"; fi
  [ "$c" = "500" ] && { ANY500=1; bad "$ep retornou 500"; }
  echo "        $ep -> $c"
done
[ $ANY500 = 0 ] && ok "nenhum endpoint retornou 500 com o LoL fechado"
check "comando com LoL fechado = 503" "$(code -b "$JAR" -X POST -d '{}' "$BASE/api/accept")" "503"

echo "-- reconexão automática"
start_mock
wait_for "reconectou quando o LoL voltou" "state \"d['connected']\"" "True" 20
B64="$(printf 'riot:mock-senha-123' | base64)"
if grep -q "remote-auth\|mock-senha\|$B64" "$TMP/agent.log"; then bad "log do agente não vaza a senha da LCU"; else ok "log do agente não vaza a senha da LCU"; fi
if grep -qF -- "$TOKEN" "$TMP/agent.log"; then bad "log do agente não grava o token de pareamento"; else ok "log do agente não grava o token de pareamento"; fi
check "erros no log escondem Authorization" "$("$PY" -c "import rift_remote as l; print('cmlvd' in l.safe_err(Exception('Authorization: Basic $B64')))")" "False"
check "nenhum erro de WebSocket com o cliente no log" "$(grep -c 'WSServerHandshakeError' "$TMP/agent.log")" "0"

echo "-- sintaxe do JavaScript da página"
"$PY" - "$TMP" <<'EOF'
import re, sys, pathlib
sys.path.insert(0, ".")
import rift_remote as lc
out = pathlib.Path(sys.argv[1])
for name, html in (("index", lc.INDEX_HTML), ("locked", lc.LOCKED_HTML)):
    for i, js in enumerate(re.findall(r"<script>(.*?)</script>", html, re.S)):
        (out / f"page_{name}_{i}.js").write_text(js, encoding="utf-8")
EOF
if command -v node >/dev/null 2>&1; then
  for f in "$TMP"/page_*.js; do
    if node --check "$(winpath "$f")"; then ok "node --check $(basename "$f")"; else bad "node --check $(basename "$f")"; fi
  done
elif "$PY" -c "import esprima" >/dev/null 2>&1; then
  echo "  (node não encontrado; usando esprima como alternativa)"
  for f in "$TMP"/page_*.js; do
    if "$PY" -c "import esprima,sys; esprima.parseScript(open(sys.argv[1],encoding='utf-8').read())" "$(winpath "$f")"; then
      ok "esprima $(basename "$f")"; else bad "esprima $(basename "$f")"; fi
  done
else
  echo "  AVISO node não encontrado: instale o Node.js para validar o JS com node --check"
fi

echo
echo "== Resultado: $PASS ok, $FAIL falha(s)"
if [ $FAIL -gt 0 ]; then echo "-- log do agente:"; tail -30 "$TMP/agent.log"; exit 1; fi
exit 0
