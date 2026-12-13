# mr-postprocess

Pós-processamento das gravações do MeetingRecorder, chamado pelo
`post_record_command` do app. Só biblioteca padrão do Python 3.10+, mais
`ffmpeg`/`ffprobe`; `notify-send` é opcional.

## `mr-transcribe`: transcrição com o Deepgram

```sh
mr-transcribe ~/Videos/MeetingRecorder/Chrome_2026-12-08_11-02-36.mkv
```

1. Pula o vídeo que já tem `.json` ao lado (use `--force` para refazer).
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
   - `NOME.json`: a resposta crua do Deepgram, gravada por último (marca de
     concluído).
6. Avisa com `notify-send`.

Códigos de saída: `0` feito ou pulado, `2` uso/config, `3` sem chave,
`4` ffmpeg, `5` Deepgram. Sem chave, nada é enviado e nada é gravado.

### Chave do Deepgram

A chave fica num arquivo só do usuário, nunca no repositório:

```sh
mkdir -p ~/.config/mr-postprocess
install -m 600 /dev/null ~/.config/mr-postprocess/deepgram.key
# cole a chave no arquivo (uma linha, sem aspas)
```

O programa recusa o arquivo se ele for legível por grupo ou outros, e não
escreve a chave em log, notificação nem arquivo de saída.

### Configuração (opcional)

`~/.config/mr-postprocess/config.json` (todas as chaves são opcionais):

```json
{
  "deepgram_key_file": "~/.config/mr-postprocess/deepgram.key",
  "model": "nova-3",
  "language": "pt-BR",
  "min_duration_seconds": 60,
  "request_timeout_seconds": 900,
  "retries": 2,
  "notify": true
}
```

As opções `--key-file`, `--min-duration`, `--language`, `--model`,
`--no-notify` e `--config` têm precedência sobre o arquivo.

### Instalar e ligar ao app

Sem instalar nada, pelo wrapper do checkout:

```sh
ln -s "$PWD/postprocess/bin/mr-transcribe" ~/.local/bin/mr-transcribe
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

## Testes

```sh
python3 postprocess/tests/run_tests.py
```

Sem rede e sem chave: um servidor local faz o papel do Deepgram e o vídeo de
teste é gerado pelo ffmpeg.
