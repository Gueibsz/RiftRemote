# Como contribuir

1. Abra uma issue (bug ou sugestão) antes de mudanças grandes.
2. Prepare o ambiente (Windows, Python 3.10 ou mais novo):
   ```
   python -m venv .venv
   .venv\Scripts\pip install -r requirements.txt pyinstaller esprima
   ```
3. Teste antes do pull request (no Git Bash):
   ```
   bash test/run_test.sh
   python test/test_installer.py
   ```
   O `run_test.sh` sobe um **mock do cliente do LoL** (`test/mock_lcu.py`) e o agente, e verifica
   cada modo de jogo, a segurança das rotas e a página. **Não teste comandos no cliente real em
   partidas com outros jogadores**: use o mock, ou o Modo de Treino para conferir no cliente.
   O `test_installer.py` testa o instalador e o desinstalador numa pasta temporária, sem mexer no
   registro, nos atalhos nem no seu token.
4. Para conferir o executável: `python build_exe.py` e depois `AGENT=dist/RiftRemote.exe bash test/run_test.sh`.

O CI roda esses mesmos testes em cada push e pull request na `main`.

## Regras do projeto

- **Só repassar comandos que o usuário tocou.** Nada de auto-pick, instalock, leitura de
  informação oculta (ex.: escolhas ou intenções do time inimigo) ou qualquer coisa que dê vantagem
  em gameplay. Aceitar a partida automaticamente só como toggle explícito.
- **Tudo na rede local.** Nada de servidor, conta, telemetria ou serviço na nuvem. Só saem da rede
  o `--ntfy-topic` (opcional e desligado por padrão) e o botão **Procurar atualização** da janela do
  PC, que consulta o GitHub apenas quando é clicado. Nada pode procurar atualização sozinho.
- **Privacidade:** não mostrar nem gravar nomes, ids de jogadores ou chat (os relatórios de
  diagnóstico passam por `scrub`).
- Toda rota nova exige o token, valida os parâmetros contra o que o cliente oferece naquele momento
  e entra no teste "nenhum 500" do `run_test.sh`.
- Endpoint novo da LCU: acrescente o comportamento no `test/mock_lcu.py` e um teste.
- Textos da interface em português do Brasil.
- Código original. Não inclua binários de terceiros, caminhos pessoais, segredos (a chave de
  assinatura do APK em `android/keystore/` nunca vai para o repositório) nem dados da sua máquina.

Ao contribuir, você concorda que sua contribuição fica sob a licença MIT do projeto.
