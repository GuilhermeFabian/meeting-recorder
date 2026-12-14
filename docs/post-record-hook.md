# Hook pós-gravação (`post_record_command`)

Fork da Indelevel Studios (IND-1216). A cada gravação **salva**, o MeetingRecorder
roda um comando com o caminho do arquivo final. Gravações descartadas (pelo
usuário, por serem curtas demais) ou que falharam ao finalizar não disparam nada.

```json
"post_record_command": ["mr-postprocess", "{path}"]
```

- É uma lista de argumentos (argv), não uma linha de shell: o nome do arquivo
  nunca passa por um shell. Uma string no lugar da lista é ignorada com um aviso no log.
- Todo `{path}` é trocado pelo caminho absoluto do `.mkv`/`.mp4` final, inclusive
  dentro de um argumento maior (`"--video={path}"`).
- O comando sai do `Controller._run_complete` em sessão própria, sem stdin, e o
  app não espera por ele. Uma thread recolhe o processo e registra o código de saída.
- Se o comando não existir, falhar ao iniciar ou sair com erro, só há uma linha
  `WARNING` no log (`journalctl --user -u meeting-recorder`). A gravação já está salva.
- `[]` (padrão) desliga o hook.

O `mr-postprocess` (transcrição, imagens por evento e visualizador; ver
`postprocess/README.md`) vem no deb do fork: `./packaging/build-deb.sh` gera
`dist/meeting-recorder_<versão>+ind.<data do commit>.<sha7>_all.deb`, com o app,
o pacote `mr_postprocess`, os comandos `mr-postprocess`, `mr-transcribe`,
`mr-extract` e `mr-view` em `/usr/bin` e o `python3-numpy` em `Depends`. A
versão fica acima da 0.3.5 do upstream e de todo deb anterior do fork, então
`sudo apt install ./dist/<deb>` instala por cima, sem downgrade. Para voltar ao
pacote do upstream: `sudo apt install --allow-downgrades <deb 0.3.5>`.

## Comando que sobrevive ao reinício do serviço

O serviço `meeting-recorder` usa o `KillMode` padrão do systemd: ao parar ou
reiniciar o serviço, todos os processos dele morrem, inclusive um hook ainda
rodando. Para um pós-processamento longo (transcrição, extração de imagens),
rode-o numa unidade própria com `systemd-run`:

```json
"post_record_command": ["systemd-run", "--user", "--collect", "--quiet",
                        "mr-postprocess", "{path}"]
```

A saída do comando fica no journal dessa unidade (`journalctl --user -t mr-postprocess`
ou pelo nome `run-*.service` que aparece no log).

## Aplicar no pacote instalado (0.3.5, `/usr/lib/python3/dist-packages`)

O pacote do sistema (`meeting-recorder` 0.3.5, dono `root`) é o que os serviços
de `bcr` e `bcrnoc` rodam. O patch `packaging/post-record-command.patch` foi
conferido contra os arquivos instalados (`patch --dry-run` aplica limpo; o
`controller.py`, o `config.py` e o `default_config.json` instalados são
idênticos à tag `v0.3.5`). Escrever ali exige `sudo`.

### Opção A: patch no pacote do sistema (vale para os dois usuários)

```sh
cd <clone do fork>          # https://github.com/indelevel-studios/meeting-recorder, branch main
sudo patch -p1 -b -d /usr/lib/python3/dist-packages --dry-run < packaging/post-record-command.patch
sudo patch -p1 -b -d /usr/lib/python3/dist-packages < packaging/post-record-command.patch
```

`-b` guarda os originais como `*.orig` ao lado. Depois, para cada usuário
(`bcr` e `bcrnoc`), **fora de uma reunião** (reiniciar durante uma gravação a encerra):

```sh
systemctl --user restart meeting-recorder
journalctl --user -u meeting-recorder -n 5
```

Um `apt upgrade` do `meeting-recorder` sobrescreve o patch: reaplique depois de
atualizar (ou instale o fork).

**Desfazer:**

```sh
sudo patch -R -p1 -d /usr/lib/python3/dist-packages < packaging/post-record-command.patch
# ou: sudo apt install --reinstall meeting-recorder && sudo rm /usr/lib/python3/dist-packages/meeting_recorder/hooks.py
sudo rm -f /usr/lib/python3/dist-packages/meeting_recorder/*.orig
systemctl --user restart meeting-recorder   # em cada usuário
```

Sem o patch, o campo `post_record_command` na config é simplesmente ignorado.

### Opção B: sem sudo, por usuário (drop-in com `PYTHONPATH`)

Cada usuário aponta o próprio serviço para uma cópia do fork. O `PYTHONPATH`
vem antes do `dist-packages`, então o pacote do sistema fica intacto.

```sh
git clone https://github.com/indelevel-studios/meeting-recorder.git ~/.local/lib/meeting-recorder-fork
mkdir -p ~/.config/systemd/user/meeting-recorder.service.d
printf '[Service]\nEnvironment=PYTHONPATH=%s\n' "$HOME/.local/lib/meeting-recorder-fork" \
  > ~/.config/systemd/user/meeting-recorder.service.d/fork.conf
systemctl --user daemon-reload && systemctl --user restart meeting-recorder
```

Atenção: isso roda o fork inteiro (`main`, hoje 0.3.6 + hook), não só o hook.

**Desfazer:** `rm ~/.config/systemd/user/meeting-recorder.service.d/fork.conf`,
`systemctl --user daemon-reload && systemctl --user restart meeting-recorder`.

## Ligar o hook

Em `~/.config/meeting-recorder/config.json` de cada usuário (crie com
`meeting-recorder config` se não existir), acrescente a chave
`post_record_command`. Para desligar, volte a `[]` ou apague a chave; a config é
relida a cada início do serviço.

## Verificação

- `python3 tests/run_tests.py`: `tests/test_hooks.py` cobre o disparo com o
  caminho final, a troca de `{path}`, o disparo único, o não disparo no descarte,
  o não bloqueio e as falhas (comando inexistente e saída ≠ 0).
- Gravação real curta (`meeting-recorder record`, só microfone) com
  `XDG_CONFIG_HOME` apontando para uma config de teste: o comando recebeu o
  caminho do `.mkv` final já gravado.
