# Política de segurança

## Versões com suporte

Só a versão mais recente (a do branch `main` e o último release) recebe correções.

## Como reportar uma vulnerabilidade

**Não abra uma issue pública** para problemas de segurança. Use o recurso **"Report a vulnerability"** (aba *Security* > *Advisories*) deste repositório no GitHub, que cria um relato privado.

Inclua, se puder:

- versão do Rift Remote (aparece no título do instalador) e do Windows / Android / iOS;
- o que acontece e como reproduzir;
- o impacto (ex.: alguém na mesma rede controla o cliente sem o token).

**Não mande** o seu token (`?t=...`), o link de pareamento, o QR code nem o arquivo `~/.rift_remote_token`. Se ele vazou, rode `RiftRemote.exe --new-token` e pareie o celular de novo.

Você deve receber uma resposta em até 14 dias. Depois da correção, o problema é descrito nas notas do release.

## O que é considerado vulnerabilidade

- Acesso a qualquer rota (`/api/*`, `/ws`, download do APK) sem o token, ou o token vazando por log, descoberta UDP, URL de outro site ou relatório de diagnóstico.
- Uma página de outro site conseguindo mandar comandos para o PC (CSRF, `Origin` aceito indevidamente, WebSocket de outra origem).
- Acesso pela rede a rotas da API local do cliente do LoL (LCU) além das que o app expõe, ou a arquivos do PC.
- Relatórios de diagnóstico (`captures/erro-*.json`) com nomes, ids de jogadores ou chat.
- O app Android aceitando comandos ou pareamento de um PC que não foi pareado.

Fora do escopo: a conexão em casa ser HTTP sem criptografia (documentado no README; use o Tailscale fora de casa) e alertas do SmartScreen ou de antivírus sobre o executável sem assinatura de código.
