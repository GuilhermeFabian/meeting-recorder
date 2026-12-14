# mr-postprocess

Pós-processamento das gravações do MeetingRecorder, chamado pelo
`post_record_command` do app. Python 3.10+ e `ffmpeg`/`ffprobe`. O
`mr-transcribe` usa só a biblioteca padrão; o `mr-extract` precisa do numpy
(`sudo apt install python3-numpy`). `notify-send` é opcional.

## `mr-postprocess`: tudo de uma vez (o comando do hook)

```sh
mr-postprocess ~/Videos/MeetingRecorder/Chrome_2026-12-08_11-02-36.mkv
```

Roda `mr-transcribe`, `mr-extract` e `mr-view --nao-abrir` (este só se a
extração deixou o `frames/NOME/index.json`), cada um num processo próprio e
com a mesma pasta `frames/`. Uma etapa que falha (sem chave do Deepgram, sem
numpy) não impede as outras. Saída: o código da primeira etapa que falhou, ou
`0` se tudo deu certo ou foi pulado; `2` é erro de uso.

O deb do fork (`./packaging/build-deb.sh`) instala os quatro comandos em
`/usr/bin`, o pacote `mr_postprocess` e o `python3-numpy` (`Depends`). Com ele,
o hook é só:

```json
"post_record_command": ["mr-postprocess", "{path}"]
```

(ou com `systemd-run`, ver `docs/post-record-hook.md`). Sem instalar, o
`postprocess/bin/mr-postprocess` faz o mesmo direto do checkout.

## `mr-transcribe`: transcrição com o Deepgram

```sh
mr-transcribe ~/Videos/MeetingRecorder/Chrome_2026-12-08_11-02-36.mkv
```

1. Pula o vídeo que já tem `.json` ao lado (use `--force` para refazer). Se
   faltar o `frames/NOME/transcript.json`, ele é copiado desse `.json`, sem
   nova chamada ao Deepgram.
2. Pula gravações abaixo de `min_duration_seconds` (padrão 60 s).
3. Extrai o áudio (mono, 16 kHz, Opus 32 kbit/s: ~11 MB por hora) num
   diretório temporário.
4. Envia ao Deepgram pré-gravado: `nova-3`, `pt-BR`, `diarize`,
   `utterances`, `smart_format`, `punctuate`, `paragraphs` (palavras com tempo
   e falante vêm na resposta).
5. Grava ao lado do vídeo, no padrão dos arquivos existentes:
   - `NOME.txt`: `[HH:MM:SS] Falante N: …`, falas seguidas do mesmo falante
     num parágrafo;
   - `NOME.srt`: um bloco por fala, `Falante N: …`;
   - `frames/NOME/transcript.json`: a resposta crua do Deepgram na pasta da
     gravação, junto das imagens (contrato D3 da IND-1215);
   - `NOME.json`: a resposta crua do Deepgram, gravada por último (marca de
     concluído).
6. Avisa com `notify-send`.

Códigos de saída: `0` feito ou pulado, `2` uso/config, `3` sem chave,
`4` ffmpeg, `5` Deepgram. Sem chave, nada é enviado e nada é gravado.

### Chave do Deepgram

A chave nunca fica no repositório. Ela vem, nesta ordem:

1. do arquivo indicado em `--key-file` ou em `deepgram_key_file` na config;
2. da variável de ambiente `DEEPGRAM_API_KEY`;
3. do primeiro arquivo que existir entre `~/.config/mr-postprocess/deepgram.key`
   e `~/.config/agent-fleet/deepgram.key`.

```sh
mkdir -p ~/.config/mr-postprocess
install -m 600 /dev/null ~/.config/mr-postprocess/deepgram.key
# cole a chave no arquivo (uma linha, sem aspas)
```

O programa recusa arquivo legível por grupo ou outros (exige `chmod 600`) e
não escreve a chave em log, notificação nem arquivo de saída. Prefira o
arquivo: uma variável passada por `systemd-run --setenv` fica gravada na
definição da unidade.

### Configuração (opcional)

`~/.config/mr-postprocess/config.json` (todas as chaves são opcionais):

```json
{
  "deepgram_key_file": "~/.config/mr-postprocess/deepgram.key",
  "frames_dir": "~/Videos/MeetingRecorder/frames",
  "model": "nova-3",
  "language": "pt-BR",
  "min_duration_seconds": 60,
  "request_timeout_seconds": 900,
  "retries": 2,
  "notify": true
}
```

`request_timeout_seconds` limita a espera por resposta de cada chamada;
`retries` é o número de novas tentativas depois de timeout, erro de rede,
HTTP 429 ou 5xx (espera de 5 s, 10 s…). Erros 4xx (chave recusada, parâmetro
inválido) não são repetidos. Em qualquer falha nenhum arquivo é gravado.

As opções `--key-file`, `--frames-dir`, `--min-duration`, `--language`, `--model`,
`--no-notify` e `--config` têm precedência sobre o arquivo.

### Instalar e ligar ao app

Pelo deb do fork, os comandos já ficam em `/usr/bin` (seção
`mr-postprocess` acima). Sem instalar nada, pelo wrapper do checkout:

```sh
ln -s "$PWD/postprocess/bin/mr-postprocess" ~/.local/bin/mr-postprocess
ln -s "$PWD/postprocess/bin/mr-transcribe" ~/.local/bin/mr-transcribe
ln -s "$PWD/postprocess/bin/mr-view" ~/.local/bin/mr-view
```

No `~/.config/meeting-recorder/config.json`, com o hook da IND-1216. O
`systemd-run --user --collect` tira a transcrição do cgroup do serviço, para
que reiniciar o app não a mate no meio; use o caminho absoluto, porque a
unidade não herda o `PATH` do shell:

```json
"post_record_command": ["systemd-run", "--user", "--collect",
                        "/home/USUARIO/.local/bin/mr-transcribe", "{path}"]
```

A saída vai para o journal do usuário, na unidade `run-*.service` que o
`systemd-run` cria (`journalctl --user -u 'run-*' --since today`).

Desfazer: esvaziar `post_record_command` e apagar o symlink. O serviço roda
para cada usuário (`bcr`, `bcrnoc`): a chave e a config ficam no `~/.config`
de cada um.

## `mr-extract`: imagens de antes e depois por evento

```sh
mr-extract ~/Videos/MeetingRecorder/Chrome_2026-12-08_11-02-36.mkv
# -> ~/Videos/MeetingRecorder/frames/Chrome_2026-12-08_11-02-36/
```

Determinístico (ffmpeg + numpy, sem LLM). Para cada mudança da tela, grava
`NNN_HH-MM-SS_antes.webp` e `NNN_HH-MM-SS_depois.webp`, mais:

- `index.json`: os eventos com imagem, no formato do protótipo da IND-1215
  (`start`, `end`, `dur`, `before`, `after`, `box`, `area`, `type`
  `local`/`scroll`/`page`, `persistent`, `scroll_px`, `changed_frac`,
  `before_t`, `after_t`, `id`, `before_img`, `after_img`);
- `events_all.json`: todos os eventos, inclusive os descartados (com o motivo
  em `ui`), o tamanho da análise e do vídeo e os parâmetros usados. É o que o
  visualizador (`mr-view`) lê.

Como funciona:

1. Passagem grossa: o ffmpeg decodifica a 1 fps, em cinza, 480x300, por pipe
   (sem arquivo bruto; os quadros ficam comprimidos em memória, ~150 MB para
   80 min). A tela é dividida em blocos de 30 px; um segundo conta quando 2 ou
   mais blocos mudam fora das regiões de vídeo (câmeras, que mudam em 40% dos
   segundos de uma janela de 31 s).
2. Eventos: trechos seguidos (pausa de até 2 s) viram um evento; "antes" é o
   início e "depois" é o fim + 2 s. Só os que deixam a tela diferente
   (`persistent`) ganham imagem.
3. Passagem fina: para cada evento, o ffmpeg lê 4 s a 10 fps e escolhe o
   último quadro antes da mudança (`before_t`) e o primeiro estável depois
   (`after_t`).

Melhorias sobre o protótipo (todas desligadas com `--prototipo`):

- **Divisão de eventos longos** (`--sem-divisao` desliga): um trecho é cortado
  quando passa de rolagem para mudança (ou o contrário), quando a mudança
  escala (hover e depois clique) e quando, depois de uma pausa, ela aparece
  noutra região. O subevento pequeno logo antes de um maior (`preambulo`) não
  ganha imagem: o "antes" do maior já mostra o resultado dele.
- **Rolagem com deslocamento grande** (`--sem-rolagem` volta ao teste do
  protótipo, até 60 px): cada bloco que mudou procura, na mesma coluna, onde
  estava no quadro anterior (até 60% da altura); o deslocamento mais votado é
  conferido em todos os blocos que mudaram. Acha a rolagem de um painel dentro
  de uma tela parada (a "Biblioteca de aulas").
- **Menos eventos de interface** (`--sem-filtro-interface` desliga): não
  ganham imagem o destaque de miniatura e a moldura em volta das câmeras
  (`borda_de_video`), o controle flutuante que aparece e some, como os
  botões do Meet (`volta_ao_antes`, os dois lados), e o `preambulo`.

A pasta é a da gravação (contrato D3 da IND-1215): o `transcript.json` do
`mr-transcribe` e o `visualizador.html` do `mr-view` ficam junto, e o
extrator nunca mexe neles. O `index.json` é gravado por último e marca a
extração feita: com ele presente, o comando pula (saída 0), a não ser com
`--force`, que refaz apagando só os `NNN_*.webp`, o `index.json` e o
`events_all.json`.

Opções: `-o PASTA` (padrão `frames/<nome>` ao lado do vídeo), `--force`,
`--roi x0,y0,x1,y1` (só esse retângulo, em pixels do vídeo), `--ignorar
x0,y0,x1,y1` (repetível), `-j N` (ffmpeg em paralelo) e os limites
(`mr-extract --help`). Saídas: `0` feito ou pulado, `1` falha do ffmpeg,
`2` uso (vídeo inexistente, sem ffmpeg ou sem numpy).

### Comparação com o protótipo

Nas duas gravações de 08/12 (11-02-36, 55 min; 13-00-05, 82 min):

| | protótipo | `--prototipo` | padrão |
|---|---|---|---|
| 11-02-36: eventos / com imagem | 174 / 161 | 174 / 161 | 265 / 203 |
| 13-00-05: eventos / com imagem | 329 / 307 | 329 / 307 | 482 / 357 |

`--prototipo` reproduz o `index.json` de referência campo a campo, inclusive
`before_t`/`after_t` (tolerância zero). No padrão, mais imagens vêm da
divisão de eventos longos. Os eventos do protótipo que ficam sem imagem são
quase todos destaque de miniatura e botões do Meet. Cada gravação leva de 3
a 6 min, com uns 300 MB de memória.

Pendências conhecidas:

- conteúdo que muda dentro de uma região de vídeo animada (um jogo
  compartilhado) pode cair como `borda_de_video`;
- num diálogo que troca de conteúdo ou numa troca de layout do Meet (galeria
  para apresentação), o evento às vezes sai como `scroll` (as imagens saem do
  mesmo jeito);
- alguns destaques de miniatura no modo galeria ainda ganham imagem;
- o lado que fecha um controle flutuante só é descartado dentro da janela de
  4 s.

Desfazer: apagar a pasta `frames/<nome>`; o vídeo nunca é alterado.

## `mr-view`: imagens por evento com a transcrição

```sh
mr-view ~/Videos/MeetingRecorder/frames/Chrome_2026-12-08_11-02-36
mr-view ~/Videos/MeetingRecorder/Chrome_2026-12-08_11-02-36.mkv   # mesmo efeito
```

Lê o `index.json` da pasta de imagens (saída do extrator) e a transcrição da
mesma gravação, grava `visualizador.html` na pasta das imagens e o abre no
navegador (`--nao-abrir` só grava). A página é estática, com os dados
embutidos: abre direto do disco, sem servidor e sem rede. Imagens e vídeo vão
por caminho relativo; depois de mover a pasta da gravação inteira, a página
continua funcionando. Para refazer depois de uma transcrição nova, rode de novo.

Arquivos procurados (o nome da pasta é o nome da gravação), no padrão do
MeetingRecorder: a transcrição em `transcript.json` na pasta das imagens
(contrato D3) ou `NOME.json`, e o vídeo `NOME.mkv`, na pasta das imagens ou
duas pastas acima (`--transcricao` e `--video` mudam isso). Sem transcrição, a
página mostra só os eventos, e a duração vem do vídeo (`ffprobe`); sem vídeo, o
botão Vídeo avisa.

`--servir [PORTA]` serve a mesma página em `http://127.0.0.1` (porta livre por
padrão) até `Ctrl+C`. O servidor entrega só a página, os arquivos da pasta da
gravação e o vídeo dela (com `Range`, para pular de ponto); outras gravações e
listagens de pasta dão 404.

Na página (desenho no documento `ux` da IND-1224):

- À esquerda, a imagem do evento; à direita, uma seção por evento (miniatura,
  hora, tipo, número de falas) seguida das falas dele, agrupadas por falante.
  Cada frase pertence ao último evento com `before_t` até o início dela. Só o
  evento atual fica destacado; ao navegar, só a lista rola, nunca a página.
- `→`/`←` próximo/anterior evento, `Home`/`End`; clique numa linha de evento
  ou numa frase vai à imagem daquele momento; `#e=N` no endereço abre no
  evento N.
- `Espaço` alterna as imagens de antes e de depois da mudança (`A`/`D`); a
  região alterada fica com borda vermelha (`R` liga/desliga). Clique na imagem
  ou `Z` amplia em tamanho real; `Esc` volta.
- Linha do tempo com eixo de horas, prévia da imagem ao passar o mouse, marcas
  da busca; com o foco nela, `←`/`→` andam 1 evento e `PageUp`/`PageDown`, 10.
- `/` busca (sem diferenciar acento nem maiúscula), `Enter`/`Shift+Enter` ou
  ↑ ↓ percorrem as ocorrências e vão às imagens; `Esc` limpa.
- `V` abre o vídeo 2 s antes do evento; se o navegador não tocar o arquivo, a
  janela mostra o comando `mpv --start=...` para abrir num player. `?` lista
  os atalhos.

## Testes

```sh
python3 postprocess/tests/run_tests.py
```

Sem rede e sem chave: um servidor local faz o papel do Deepgram e os vídeos de
teste são gerados pelo ffmpeg. O do `mr-extract` é uma tela sintética de 40 s
com câmera, hover, diálogo, rolagem de 80 px, controle flutuante e troca de
página; o modo `--prototipo` é comparado com uma cópia literal do protótipo.
Os testes do `mr-view` usam uma gravação sintética (as reais são reuniões com
clientes e não entram no repositório).
O `test_pipeline.py` roda o `postprocess/bin/mr-postprocess` de ponta a ponta
num vídeo sintético de 8 s. Depois de instalar o deb,
`python3 packaging/smoke-postprocess.py` (fora do checkout, por exemplo em
`/tmp`) dispara o hook `["mr-postprocess", "{path}"]` pelo
`meeting_recorder.hooks` e confere as imagens e o visualizador; o CI faz isso
no job do pacote.
