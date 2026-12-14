"""Pós-processamento completo de uma gravação (IND-1247/IND-1250).

Uso: ``mr-postprocess VIDEO.mkv``, o comando do ``post_record_command``::

    "post_record_command": ["mr-postprocess", "{path}"]

Roda, nesta ordem e cada uma num processo próprio:

1. ``mr-transcribe --frames-dir <pasta do vídeo>/frames VIDEO``;
2. ``mr-extract VIDEO`` (imagens por evento em ``frames/NOME/``);
3. ``mr-view --nao-abrir frames/NOME``, só se a extração deixou o
   ``frames/NOME/index.json``.

As etapas são independentes: a falha de uma (sem chave do Deepgram, sem numpy)
não impede as outras. A saída é o código da primeira etapa que falhou, ou 0 se
todas deram certo ou foram puladas. ``2`` é erro de uso do próprio comando.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Callable, Sequence

EXIT_USAGE = 2

Runner = Callable[[Sequence[str]], int]


def _run(argv: Sequence[str]) -> int:
    """Roda uma etapa e devolve o código de saída (127 se não deu para iniciar)."""
    try:
        return subprocess.run(list(argv), stdin=subprocess.DEVNULL).returncode
    except OSError as exc:
        print(f"mr-postprocess: não iniciou {argv[0]}: {exc}", file=sys.stderr)
        return 127


def _step(module: str, *args: str) -> list[str]:
    # Mesmo interpretador e mesmo pacote deste processo: funciona instalado
    # (dist-packages) e direto do checkout (postprocess/bin, com PYTHONPATH).
    return [sys.executable, "-m", f"mr_postprocess.{module}", *args]


def steps(video: Path) -> tuple[list[str], list[str], Path]:
    """Comandos da transcrição e da extração, e a pasta das imagens."""
    frames_root = video.parent / "frames"
    frames = frames_root / video.stem
    return (_step("transcribe", "--frames-dir", str(frames_root), str(video)),
            _step("extract", str(video)),
            frames)


def postprocess(video: Path, run: Runner = _run, log=None) -> int:
    log = log or (lambda m: print(f"mr-postprocess: {m}", file=sys.stderr, flush=True))
    transcribe, extract, frames = steps(video)
    rc = 0

    def do(name: str, argv: Sequence[str]) -> None:
        nonlocal rc
        code = run(argv)
        if code != 0:
            log(f"{name} saiu com {code}")
            if rc == 0:
                rc = code

    log(str(video))
    do("mr-transcribe", transcribe)
    do("mr-extract", extract)
    if (frames / "index.json").is_file():
        do("mr-view", _step("view", "--nao-abrir", str(frames)))
    else:
        log(f"sem {frames / 'index.json'}: visualizador não gerado")
    log(f"fim ({rc})")
    return rc


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] in ("-h", "--help"):
        print("uso: mr-postprocess GRAVACAO.mkv\n\n"
              "Transcrição (Deepgram), imagens por evento e visualizador de uma gravação.",
              file=sys.stderr)
        return 0 if args[:1] in (["-h"], ["--help"]) else EXIT_USAGE
    video = Path(args[0]).absolute()
    if not video.is_file():
        print(f"mr-postprocess: vídeo não encontrado: {video}", file=sys.stderr)
        return EXIT_USAGE
    return postprocess(video)


if __name__ == "__main__":
    sys.exit(main())
