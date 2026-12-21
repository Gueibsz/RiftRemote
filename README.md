<div align="center">

<img src="docs/images/logo.png" width="96" alt="Ícone do Rift Remote">

# Rift Remote

**Controle remoto local do cliente do League of Legends pelo celular (Android ou iPhone), para Windows 10/11.**

[![Release](https://img.shields.io/github/v/release/Gueibsz/RiftRemote?label=vers%C3%A3o)](https://github.com/Gueibsz/RiftRemote/releases/latest)
[![CI](https://github.com/Gueibsz/RiftRemote/actions/workflows/ci.yml/badge.svg)](https://github.com/Gueibsz/RiftRemote/actions/workflows/ci.yml)
[![Licença: MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-blue.svg)](LICENSE)
[![Código aberto](https://img.shields.io/badge/c%C3%B3digo-aberto-brightgreen.svg)](#-código-aberto-licença-e-créditos)
![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D6)
![Android e iPhone](https://img.shields.io/badge/celular-Android%20%7C%20iPhone-3DDC84)

[Download](#-download) · [Recursos](#-recursos) · [Capturas](#%EF%B8%8F-capturas-de-tela) · [Compilar](#%EF%B8%8F-compilar-a-partir-do-código) · [English](#-english)

<img src="docs/images/selecao-trocas.jpg" width="300" alt="Seleção de campeões no celular, com o painel de trocas">

</div>

> [!WARNING]
> A API local do cliente (LCU) **não é documentada nem garantida pela Riot Games**. Ela pode mudar ou deixar de funcionar a qualquer atualização do jogo. **O uso é por sua conta e risco**, sem garantia de nenhum tipo (veja a [LICENSE](LICENSE)). Rift Remote não é afiliado nem endossado pela Riot Games. League of Legends é marca da Riot Games, Inc.

Aceite partidas, busque ou cancele a fila e faça bans e escolhas pelo celular. O celular avisa quando a partida é encontrada e quando é a sua vez, mesmo com a tela bloqueada (no app Android).

```
[Cliente do LoL] --API local (LCU)--> [Rift Remote no PC] --Wi-Fi (HTTP/WebSocket)--> [app Android / navegador]
```

## ✨ Por que o Rift Remote

- **Tudo local.** O celular fala direto com o seu PC na rede de casa: sem nuvem, sem conta e sem telemetria.
- **Só o que você tocou.** O app repassa ao cliente apenas os comandos que você deu. Não tem auto-pick, instalock, leitura de informação oculta nem nada que dê vantagem em gameplay. Aceitar automaticamente existe só como toggle explícito.
- **Cada modo do jeito dele.** Escolha alternada, às cegas, Jogo Dinâmico, Rift Clássico, ARAM, ARAM: Desordem e Arena mostram só as opções que valem naquele modo.
- **Protegido por token.** Cada PC gera a própria chave na primeira vez; sem o QR code ou o link, ninguém controla o seu cliente.
- **Diagnóstico sem dados pessoais.** Quando algo falha, o app grava um relatório no PC, sem nomes de jogadores nem chat. Nada é enviado.

## 📥 Download

1. Baixe o **`RiftRemote-Setup-<versão>.exe`** na página de [Releases](https://github.com/Gueibsz/RiftRemote/releases/latest) e confira o SHA-256 publicado junto:
   ```powershell
   Get-FileHash .\RiftRemote-Setup-2.5.0.exe -Algorithm SHA256
   ```
2. Execute o instalador e clique em **Instalar**. Ele instala só para o seu usuário, sem pedir administrador, e cria o atalho no Menu Iniciar (e, se quiser, na Área de Trabalho).
   - *"O Windows protegeu o computador"*: **Mais informações → Executar assim mesmo**. O instalador não tem assinatura de código paga.
3. Abra o League of Legends e o **Rift Remote**. Na primeira vez, o Firewall do Windows pergunta: marque a rede que você usa em casa e clique em **Permitir**.

O app Android (`rift-remote.apk`) já vem dentro do instalador e também está no release, com o SHA-256 e a impressão digital do certificado de assinatura.

**Atualizar:** na janela do Rift Remote, clique em **Procurar atualização**. Se houver versão nova, clique em **Atualizar para X.Y.Z**: o app baixa o instalador do release no GitHub, confere o SHA-256 publicado junto, fecha, instala por cima na mesma pasta e abre de novo sozinho (o celular reconecta sozinho). O app só consulta o GitHub quando você clica. Também dá para rodar o instalador novo por cima, à mão: não precisa desinstalar. O APK novo vai dentro do instalador: no celular, instale-o de novo pelo **Conectar celular (APK)** quando a versão do app Android mudar.

### 📱 Conectar o celular

**Android, com o app (recomendado)**
1. No mesmo Wi-Fi do PC, clique em **Conectar celular (APK)** na janela do Rift Remote. Na etapa **1 · Baixar o app**, aponte a câmera para o QR code e instale o `rift-remote.apk`. O Android vai pedir para permitir a instalação: Configurações → Instalar apps desconhecidos.
2. Na janela do PC, toque em **2 · Parear** e aponte a **câmera** do celular para o código: toque no link e o **Rift Remote** abre e pareia sozinho. A janela do PC mostra **Celular pareado** e fecha o código. (Se a câmera não oferecer abrir o link, abra o app e toque em **Ler QR code**.)
3. Permita as notificações e, quando o app perguntar, deixe-o rodar **sem restrição de bateria**. Sem isso, o Android pode fechá-lo em segundo plano.

Das próximas vezes, basta abrir o Rift Remote no PC. O celular reconecta sozinho, mesmo se o IP do PC mudar, porque procura o PC no Wi-Fi.

No app: a notificação de partida encontrada tem **Aceitar** e **Recusar** (funciona com a tela bloqueada); a de sua vez abre a seleção de campeões. O menu **⋮** recarrega, pareia com outro PC, liga ou desliga os avisos e libera a bateria. Uma notificação fixa e discreta mostra o status; o botão **Desligar avisos** dela encerra a conexão em segundo plano.

**iPhone (ou Android sem o app):** clique em **Conectar celular (Navegador)** e leia o QR code com a câmera. Detalhes em [iPhone: use o navegador](#iphone-ou-sem-o-app-use-o-navegador).

**Mandar para amigos:** envie o link do release ou o `RiftRemote-Setup-<versão>.exe`. Cada PC gera a própria chave de acesso: o QR code de um PC não serve em outro, e o seu link não vai junto.

**Desinstalar:** Configurações → Apps → Apps instalados → **Rift Remote** → Desinstalar. Remove o programa, os atalhos, o registro em Apps instalados, os dados do app (log, cache da janela, relatórios) e a chave de pareamento (`~/.rift_remote_token`). Só a regra do Firewall do Windows (criada quando você clicou em Permitir) fica: apague em Firewall do Windows → Permitir um app, se quiser.

## 🚀 Recursos

- **Partida encontrada:** **Aceitar / Recusar** no celular, também pela notificação do app Android com a tela bloqueada.
- **Fila:** fila atual, rotas (ranqueada/normal), campeões do Jogo Dinâmico, **Buscar / Cancelar busca**.
- **Seleção de campeões:** bans, planejamento, escolha e confirmação, com **🎲 Aleatório** em todos os modos.
- **Seu campeão:** feitiços do modo, skins e cromas, e runas (trocar de página, aplicar uma recomendada ou editar).
- **Trocas:** um cartão **Solicitações de troca** no fim da seleção, com rota e ordem de escolha e a troca de campeão do ARAM e da Desordem. Um pedido recebido também aparece como atalho no topo.
- **Convites, Jogar de novo e Reconectar.**
- **Janela do PC:** só configurações (**Aceitar automaticamente**, **Testar som e vibração**, **Conectar celular**). Fechar a janela encerra o app.

### O que as telas mostram

| Fase do jogo | Tela |
|---|---|
| LoL fechado | Aviso; atualiza sozinha quando o cliente abre |
| Menu / Lobby | Fila atual, rotas (ranqueada/normal), campeões do Jogo Dinâmico, Buscar / Cancelar busca |
| Procurando | Tempo na fila e botão Cancelar |
| Partida encontrada | Aceitar / Recusar e depois "aguardando os outros" |
| Seleção de campeões | De cima para baixo: modo e temporizador; as **escolhas dos campeões** (na sua vez, a grade, e depois seu time, o inimigo e os bans); **sua escolha** (feitiços, skin e runas); e as **solicitações de troca**. Na sua vez, uma faixa **"Sua vez de escolher!"** (ou de banir) pisca no topo com o tempo restante. Tocar = selecionar (hover); **Confirmar** = travar, depois de confirmar na janela |
| Em partida / fim de jogo | Card simples |

O toggle **Aceitar automaticamente** fica na própria tela.

### Cada modo do jeito que ele funciona

O app lê do cliente qual é a fila e o que a seleção permite, e mostra só as opções que valem:

| Modo | O que aparece |
|---|---|
| **Summoner's Rift** (escolha alternada / ranqueada) | Rotas no lobby, bans, **planejamento** (declarar a intenção antes da sua vez), escolha, pedidos de troca de **ordem** e de **rota** |
| **Escolha às cegas** | Escolha sem bans e sem time inimigo |
| **Jogo Dinâmico** | No lobby: campeão e rota de cada um dos 2 slots (com as runas rápidas do cliente) |
| **Rift Clássico** | Igual ao Summoner's Rift, com os feitiços próprios do modo e só as **versões clássicas** dos campeões (para escolher e banir); nos outros modos elas não aparecem |
| **ARAM** | Campeão sorteado, **banco** (toque para trocar), **Sortear de novo** com as rolagens que você tem, troca de campeão com aliados |
| **ARAM: Desordem** | Só as **opções sorteadas** para você (não os ~170 campeões), banco com as sobras do time e trocas com aliados |
| **Arena** | Sua dupla (sem time inimigo), sem runas e sem seletor de feitiços. **Bravura** aparece como a primeira opção (o jogo sorteia o campeão) |

**🎲 Aleatório:** na sua vez de escolher ou banir, sorteia um dos campeões disponíveis e só marca; você
ainda confirma. No ARAM sorteia um campeão do banco (com confirmação) e no Jogo Dinâmico um campeão seu
para o slot. Se o cliente não informar a lista de banimento, o app mostra todos os campeões que ainda
não foram banidos nem escolhidos.

Em todos os modos que têm, o cartão do seu campeão abre:
- **Feitiços:** só os permitidos no modo (ex.: Marca no ARAM, Golpear no Rift).
- **Skin:** as suas skins e cromas; as que você não tem aparecem apagadas.
- **Runas:** trocar a página em uso, aplicar uma das **recomendadas** pelo cliente para o campeão e a rota,
  ou montar a página no editor (árvore principal, secundária com 2 runas de fileiras diferentes e
  fragmentos). O cliente limita o número de páginas, então o app **grava numa página editável que já
  existe**, sempre depois de você confirmar. Páginas fixas só podem ser usadas, não editadas.

**Trocas** (escolha alternada e Rift Clássico): um cartão com duas colunas, **Rota** (Top, JG, Mid,
Adc, Sup) e **Ordem de escolha** (#1 a #5). Na frente de cada aliado fica o botão **Pedir troca**; se
alguém pedir para trocar com você, o mesmo botão vira **Aceitar** (com ✕ para recusar), e o app Android
avisa. Troca de campeão (ARAM, Desordem) aparece no topo com **Aceitar / Recusar**. No topo da seleção
também aparece se **seu time escolhe primeiro** ou **por último**.

**Convites, fim de jogo e reconexão**
- **Convites para jogar:** quando um amigo te chama para o grupo, aparece no topo quem convidou e a
  fila, com **Aceitar / Recusar**. O app Android avisa com uma notificação (o nome só aparece com o
  celular desbloqueado).
- **Jogar de novo:** no fim da partida, volta para o lobby com o mesmo grupo.
- **Reconectar:** se o jogo fechou no meio da partida, volta para ela.

**Diagnóstico automático:** sempre que algo dá errado (o cliente recusa um comando, a confirmação
não pega, a lista de banimento vem vazia, um erro na página do celular), o app grava no PC um
relatório em `%LOCALAPPDATA%\RiftRemote\captures\erro-*.json`: o que foi pedido, a resposta do
cliente, a sessão do lobby/seleção daquele momento e o log recente, **sem nomes, ids de jogador nem
chat**. Nada é enviado: se algo falhar com um amigo, peça para ele mandar esses arquivos. O app
guarda só os 30 mais recentes, e o mesmo erro repetido vira um arquivo só.

## 🖼️ Capturas de tela

<table>
<tr>
<td align="center"><img src="docs/images/lobby.jpg" width="240" alt="Lobby com as rotas e o botão Buscar partida"><br>Lobby</td>
<td align="center"><img src="docs/images/partida-encontrada.jpg" width="240" alt="Partida encontrada com Aceitar e Recusar"><br>Partida encontrada</td>
<td align="center"><img src="docs/images/selecao-trocas.jpg" width="240" alt="Seleção de campeões com o painel de trocas"><br>Seleção e trocas</td>
</tr>
<tr>
<td align="center"><img src="docs/images/runas.jpg" width="240" alt="Páginas de runas e recomendadas"><br>Runas</td>
<td align="center" colspan="2"><img src="docs/images/janela-pc.jpg" width="320" alt="Janela do PC com Aceitar automaticamente e Conectar celular"><br>Janela do PC</td>
</tr>
</table>

As capturas foram feitas com o mock da LCU usado nos testes (`test/mock_lcu.py`), por isso os campeões aparecem como quadrados coloridos.

## iPhone (ou sem o app): use o navegador

Clique em **Conectar celular (Navegador)** e leia o QR code com a câmera. Abra no **Safari** (iPhone)
ou no **Chrome** (Android); o Brave pode perder a chave do link. Para ficar como app:

- **iPhone:** Compartilhar → **Adicionar à Tela de Início**. O Rift Remote abre em tela cheia pelo
  ícone (a página mostra essa dica na primeira vez).
- **Android:** menu ⋮ → **Adicionar à tela inicial**.

Limites do iPhone: o iOS pausa a página quando ela sai da frente, então não há aviso com a tela
bloqueada nem vibração em segundo plano; ao voltar para o app ele reconecta sozinho. Também não há
descoberta automática do PC: o pareamento é sempre pelo QR code. Para avisos com a tela bloqueada,
dá para usar `--ntfy-topic` com o app ntfy (veja abaixo), que passa pela internet.

## ⌨️ Opções de linha de comando

Para rodar pelo código-fonte (Python 3.10 ou mais novo):

```powershell
pip install -r requirements.txt
```
```powershell
python rift_remote.py
```

Com o `pywebview` instalado abre a janela própria; sem ele (ou com `--browser`), abre o navegador. `--headless` roda só o servidor.


| Flag | Padrão | Descrição |
|---|---|---|
| `--port` | `8787` | Porta HTTP |
| `--host` | `0.0.0.0` | Interface de escuta. `127.0.0.1` = só o próprio PC (use com Tailscale Serve) |
| `--lockfile` | auto | Lockfile do cliente (também a variável `LOL_LOCKFILE`). Se informado, usa **só** ele |
| `--auto-accept` | desligado | Começa com "Aceitar automaticamente" ligado |
| `--ntfy-topic` | — | Push via [ntfy.sh](https://ntfy.sh) na partida encontrada e na sua vez |
| `--new-token` | — | Gera um token novo (celulares e links antigos precisam parear de novo) |
| `--headless` | — | Só o servidor, sem janela nem navegador (alias: `--no-browser`) |
| `--browser` | — | Usa o navegador do PC em vez da janela própria |
| `--discovery-port` | `8788` | Porta UDP para o app Android achar o PC no Wi-Fi (`0` desliga) |
| `--log-file` | — | Grava as mensagens neste arquivo |
| `--capture` | desligado | Grava toda sessão de lobby/seleção (desenvolvimento); erros são gravados sempre |

As flags valem também para o executável, por exemplo `RiftRemote.exe --auto-accept`. O .exe não
tem console: as mensagens vão para `%LOCALAPPDATA%\RiftRemote\rift_remote.log`.

O cliente é encontrado assim: `--lockfile` / `LOL_LOCKFILE` (se informados, só eles);
senão `C:\Riot Games\League of Legends\lockfile` (e `D:\...`),
`/Applications/League of Legends.app/Contents/LoL/lockfile` e, por fim, o processo
`LeagueClientUx`: o lockfile da pasta onde o LoL está instalado, ou `--app-port` e
`--remote-auth-token` em clientes antigos. Se o LoL fechar ou reabrir, o app reconecta sozinho.

### Push com ntfy (opcional, para quem não usa o app Android)

1. Instale o app **ntfy** e assine um tópico difícil de adivinhar, por exemplo `lol-k38fh2x9`.
2. Rode `RiftRemote.exe --ntfy-topic lol-k38fh2x9`.

Os tópicos do ntfy.sh são públicos para quem souber o nome; a mensagem diz só "Partida
encontrada!", "Sua vez!" ou "Convite para jogar" (sem o nome de quem convidou). Junto com o botão
**Procurar atualização** (só quando você clica), é o único recurso que sai da sua rede, e só se você ligar.

## Acesso fora de casa (Tailscale)

Não abra portas no roteador. Use o [Tailscale](https://tailscale.com) (VPN privada e gratuita):

1. Instale o Tailscale no PC e no celular, com a mesma conta.
2. Simples: rode normalmente e pareie com `http://<IP-100.x-do-PC>:8787/?t=TOKEN`
   (no app: **Colar link**).
3. Mais fechado (recomendado): escute só no PC e publique na tailnet com HTTPS:
   ```powershell
   .\RiftRemote.exe --host 127.0.0.1
   ```
   ```powershell
   tailscale serve --bg 8787
   ```
   Pareie com `https://<nome-do-pc>.<sua-tailnet>.ts.net/?t=TOKEN`.

A procura automática pelo Wi-Fi não funciona pelo Tailscale; nele o endereço é fixo e não precisa.

## 🔒 Segurança e privacidade

- **Tudo local:** sem servidor de terceiros, sem conta, sem banco de dados, sem telemetria.
  A exceção é o botão **Procurar atualização**: só quando clicado, ele consulta o último release
  em `api.github.com` (sem enviar dados seus além do pedido em si) e, ao atualizar, baixa o instalador
  de `github.com/Gueibsz/RiftRemote/releases`, conferindo o SHA-256 antes de rodá-lo.
  As notificações do app Android vêm direto do PC, sem Firebase.
- **Token:** aleatório, salvo em `~/.rift_remote_token` com permissão 600 (o token de
  `~/.league_companion_token` é aproveitado). É exigido em todas as rotas, exceto `/`. A comparação
  é em tempo constante.
- **Pareamento:** o QR code contém o token. Quem tiver o link ou o QR controla seu cliente. Não
  compartilhe; se vazar, rode com `--new-token` e pareie de novo.
- **Cookie** `HttpOnly` + `SameSite=Strict`. Comandos (POST) e WebSocket recusam `Origin` de outro
  site (403).
- **Comandos de seleção** só valem para a ação que é sua e está em andamento. Banco, rolagens,
  trocas e feitiços são conferidos com o que o cliente oferece naquele momento, e as runas com as
  regras das árvores, antes de chegar ao cliente.
- **Imagens do cliente** (ícones de feitiços, runas e skins) passam pelo PC só de
  `/lol-game-data/assets/`; nenhuma outra rota da LCU é exposta.
- **Descoberta no Wi-Fi** (UDP 8788): o PC responde só com a porta, o nome do computador e um id
  derivado do token por hash. O token não sai por ela, e o celular só se conecta a um PC já pareado.
  Antes de mandar o token a um endereço, o app Android pede ao PC que prove conhecê-lo (desafio
  aleatório respondido com HMAC em `/api/hello`): outro aparelho da rede que se passe pelo PC não
  recebe o token.
- **Log:** o link com o token não é gravado no arquivo de log; o pareamento fica na janela do PC.
- **HTTP na rede local:** a conexão em casa não é criptografada; o app Android permite HTTP por
  isso. Fora de casa use o Tailscale (WireGuard, e HTTPS com `tailscale serve`).
- **LCU:** o certificado do cliente do LoL é ignorado só na conexão com `127.0.0.1`. A senha da LCU
  nunca aparece no log.
- O manifest e o ícone da versão web ficam públicos em `/?asset=...` porque o navegador os busca
  sem cookie; não contêm dados. O download do APK aceita `?t=TOKEN`, porque o gerenciador de
  downloads do Android pode não enviar o cookie.

Para relatar uma falha de segurança, use o relato privado descrito no [SECURITY.md](SECURITY.md).

## ⚠️ Limitações e o que o app NÃO faz

- Só repassa comandos que **você** tocou. Não tem auto-pick, instalock, leitura de informação
  oculta nem nada que dê vantagem em gameplay. Bans inimigos só aparecem quando o próprio cliente
  os mostra.
- Aceitar automaticamente existe apenas como toggle explícito.
- Não mostra chat nem nomes de jogadores da partida (só o nome de quem te convidou para o grupo),
  e não cria páginas de runas novas (edita uma existente).
- O Jogo Dinâmico e a Desordem foram montados a partir da API do cliente; se algo não bater numa
  partida real, o diagnóstico automático grava o que aconteceu.
- O PC precisa estar ligado com o Rift Remote aberto. Fechar a janela encerra o app.
- App só para Android (APK instalado à mão). No iPhone, use o navegador (Tela de Início), sem aviso
  com a tela bloqueada.
- Depende de endpoints não oficiais da LCU, que podem mudar.

## 🛠️ Compilar a partir do código

Tudo roda no Windows, com Python 3.10+ e o Git Bash (para os testes). Nenhuma ferramenta é instalada no sistema.

```powershell
python -m venv .venv
```
```powershell
.\.venv\Scripts\pip install -r requirements.txt pyinstaller esprima
```

**1. App Android (APK)**

```powershell
python android/setup_toolchain.py
```
```powershell
python android/build_apk.py
```

O `setup_toolchain.py` baixa uma vez o JDK 17, o Android SDK e o Gradle 8.9 para `%LOCALAPPDATA%\RiftRemoteBuild` (aceitando as licenças do Temurin e do Android SDK). O `build_apk.py` gera `dist/rift-remote.apk`. Na primeira vez ele cria uma chave de assinatura em `android/keystore/`, que fica fora do Git. **Guarde essa pasta:** sem ela, uma versão nova do APK não instala por cima da antiga. Os releases oficiais são assinados com a chave do projeto, guardada nos secrets do repositório; um APK compilado por você terá outra chave e não instala por cima do oficial.

**2. App do PC (.exe)**

```powershell
python build_exe.py
```

Gera `dist/RiftRemote.exe`, com janela própria e com o APK embutido se `dist/rift-remote.apk` existir. Por isso, gere o APK antes.

**3. Instalador**

```powershell
python build_installer.py
```

Gera `dist/RiftRemote-Setup-<versão>.exe` a partir do `dist/RiftRemote.exe`. É um único .exe feito com PyInstaller: mostra o aviso, instala em `%LOCALAPPDATA%\Programs\Rift Remote`, cria os atalhos e registra em "Apps instalados". Para automação: `--silent`, `--dir PASTA`, `--no-desktop`, `--no-shortcuts`.

**Releases:** o workflow [`release.yml`](.github/workflows/release.yml) roda a cada tag `v*`: confere a versão, roda os testes, compila o APK, o .exe e o instalador, testa o .exe e publica os arquivos com o SHA-256. O [`ci.yml`](.github/workflows/ci.yml) roda os testes e o build em cada push e pull request na `main`.

## 🧪 Testes

```powershell
bash test/run_test.sh
```

Sobe `test/mock_lcu.py` (imita a LCU: lockfile `http`, Basic auth, WebSocket de eventos, `/mock/phase`
e `/mock/calls`; recusa WebSocket em conexão reaproveitada, como o cliente real) e o agente.
Verifica:
- autenticação e login;
- estado, busca, auto-aceite e seleção de campeões (pick e ban, hover e lock);
- cada modo: rotas, Jogo Dinâmico, escolha alternada com planejamento e trocas, às cegas, ARAM
  (banco, reroll, troca), Desordem (opções sorteadas), Arena e Rift Clássico;
- feitiços por modo, skins, runas (validação da página, página fixa, recomendadas) e o proxy de imagens;
- gravação de diagnóstico e relatório automático de erros sem dados pessoais;
- WebSocket;
- ping, desafio do app Android (`/api/hello`), descoberta UDP e download do APK;
- nenhum 500 com o LoL fechado, e reconexão;
- logs sem senha;
- sintaxe do JS da página (`node --check`, ou `esprima` sem Node).

No Windows, rode pelo Git Bash (com `PYTHON=.venv/Scripts/python` se usar o venv). Para testar o executável: `AGENT=dist/RiftRemote.exe bash test/run_test.sh`.

O instalador e o desinstalador têm testes próprios, numa pasta temporária, sem mexer no PC:

```powershell
python test/test_installer.py
```

## 🤝 Contribuindo

Sugestões e correções são bem-vindas. Leia o [CONTRIBUTING.md](CONTRIBUTING.md) antes: ele explica como rodar os testes e as regras do projeto (nada que dê vantagem em gameplay, nada de nuvem).

## 📄 Código aberto, licença e créditos

O Rift Remote é **software livre e de código aberto**, distribuído sob a [licença MIT](LICENSE). Na prática, você pode:

- **usar** o app de graça;
- **estudar e modificar** o código-fonte;
- **redistribuir** cópias, originais ou modificadas, inclusive em projetos comerciais.

A única condição é manter o aviso de copyright e o texto da licença nas cópias. O software é fornecido **"como está", sem garantia de nenhum tipo**. Todo o código está neste repositório, sem partes fechadas e sem telemetria. As licenças das bibliotecas usadas (aiohttp, qrcode, pywebview, OkHttp e outras) estão em [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).

Nenhum binário de terceiros fica no repositório: o JDK, o Android SDK e o Gradle são baixados por `android/setup_toolchain.py` na hora de compilar. O ícone é original. Rift Remote não é afiliado nem endossado pela Riot Games; League of Legends e as imagens do jogo exibidas pelo app (lidas do próprio cliente instalado) pertencem à Riot Games, Inc.

---

## 🌎 English

**Rift Remote** is a **local** remote control for the League of Legends client: accept matches, start or cancel queue, and ban and pick champions from your phone (Android app or any phone browser, including iPhone). The Android app alerts you when a match is found and when it is your turn, even with the screen locked.

> [!WARNING]
> The League Client API (LCU) is **not documented or guaranteed by Riot Games** and may change or break with any update. **Use at your own risk**, with no warranty of any kind. Rift Remote is not affiliated with or endorsed by Riot Games.

- **Download:** get `RiftRemote-Setup-<version>.exe` from [Releases](https://github.com/Gueibsz/RiftRemote/releases/latest), check the SHA-256, and run it. It installs per user, without admin rights. SmartScreen may warn because the installer is not code-signed: **More info → Run anyway**.
- **Connect your phone:** in the PC window, use **Conectar celular (APK)** for the Android app or **Conectar celular (Navegador)** for the browser or iPhone, and scan the QR code. Phone and PC must be on the same network (or use [Tailscale](https://tailscale.com) away from home).
- **Local only:** no cloud, no account, no telemetry. A random token protects every route; anyone with your QR code or link controls your client, so do not share it.
- **No gameplay advantage:** it only forwards commands you tapped. No auto-pick, instalock or hidden-information reading. Auto-accept exists only as an explicit toggle.
- **Every mode:** Draft, Blind, Swiftplay, Classic Rift, ARAM, ARAM: Mayhem and Arena, each showing only what that mode allows. Spells, skins, runes, swaps, random pick, party invites, Play again and Reconnect are supported.
- **Build from source:** see [Compilar a partir do código](#%EF%B8%8F-compilar-a-partir-do-código) (Windows, Python 3.10+). Tests run against a mock of the LCU: `bash test/run_test.sh`.
- **License:** [MIT](LICENSE). Third-party licenses: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). Security reports: [SECURITY.md](SECURITY.md).

The app interface is in Portuguese (Brazil).
