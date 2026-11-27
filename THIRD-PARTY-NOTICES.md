# Avisos de terceiros

O código do Rift Remote é original e está sob a licença MIT (veja `LICENSE`). O repositório não
inclui código-fonte nem binários de terceiros. Os executáveis publicados nos releases levam junto as
bibliotecas abaixo, cada uma sob a sua própria licença.

## App do PC (`RiftRemote.exe` e o instalador)

Empacotado com o **PyInstaller** (GPL-2.0 com exceção para o bootloader, que permite distribuir o
executável gerado sob qualquer licença). Inclui o interpretador **Python** (PSF License).

| Biblioteca | Licença | Uso |
|---|---|---|
| [aiohttp](https://github.com/aio-libs/aiohttp) | Apache-2.0 | Servidor HTTP/WebSocket e conexão com a LCU |
| multidict, yarl, frozenlist, aiosignal, propcache | Apache-2.0 | Dependências do aiohttp |
| aiohappyeyeballs | PSF-2.0 | Dependência do aiohttp |
| attrs | MIT | Dependência do aiohttp |
| idna | BSD-3-Clause | Dependência do aiohttp |
| [qrcode](https://github.com/lincolnloop/python-qrcode) | BSD-3-Clause | QR code de pareamento |
| [pywebview](https://github.com/r0x0r/pywebview) | BSD-3-Clause | Janela do PC (usa o WebView2 do Windows) |
| pythonnet, clr_loader | MIT | Dependências do pywebview no Windows |
| proxy_tools, bottle | MIT | Dependências do pywebview |
| cffi | MIT-0 | Dependência do pythonnet |
| pycparser | BSD-3-Clause | Dependência do cffi |
| typing_extensions | PSF-2.0 | Dependência de várias bibliotecas |

O **Microsoft Edge WebView2 Runtime** não é distribuído: o app usa o que já vem no Windows.

## App Android (`rift-remote.apk`)

| Biblioteca | Licença | Uso |
|---|---|---|
| [OkHttp](https://github.com/square/okhttp) e Okio | Apache-2.0 | WebSocket e HTTP com o PC |
| Kotlin Standard Library | Apache-2.0 | Linguagem |
| AndroidX / Android SDK | Apache-2.0 / Android SDK License | Base do app |
| Google Code Scanner (`play-services-code-scanner`) | [Android SDK License](https://developer.android.com/studio/terms) | Leitor de QR code (o Google Play Services faz a leitura; o app não pede permissão de câmera) |

## Ferramentas de build (não vão nos executáveis)

- Eclipse Temurin JDK 17 (GPL-2.0 com Classpath Exception), Android SDK command-line tools e
  build-tools (Android SDK License) e Gradle (Apache-2.0), baixados por `android/setup_toolchain.py`.
- esprima (BSD-2-Clause), usado só nos testes para conferir a sintaxe do JavaScript da página.

## Marcas

Rift Remote não é afiliado, patrocinado nem endossado pela Riot Games. League of Legends e Riot Games
são marcas registradas da Riot Games, Inc. A API local do cliente (LCU) não é documentada nem
garantida pela Riot Games.
