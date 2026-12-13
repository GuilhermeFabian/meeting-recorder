"""Transcreve uma gravação com o Deepgram pré-gravado (IND-1217/IND-1223).

Uso: ``mr-transcribe VIDEO.mkv [--force] [--config F] ...``

Fluxo:

1. Pula se já existe ``VIDEO.json`` ao lado do vídeo (não paga duas vezes).
2. Pula gravações mais curtas que ``min_duration_seconds``.
3. Extrai o áudio com ffmpeg (mono, 16 kHz, Opus em Ogg) num diretório
   temporário: um áudio de 1 h fica em ~15 MB, o vídeo tem centenas de MB.
4. Envia ao Deepgram (``nova-3``, ``pt-BR``, diarização, utterances,
   smart_format) e grava ``VIDEO.txt``, ``VIDEO.srt``,
   ``frames/VIDEO/transcript.json`` (contrato D3 da IND-1215) e, por último,
   ``VIDEO.json`` (a resposta crua). O ``.json`` ao lado do vídeo é a marca
   de "pronto": só aparece se tudo deu certo.
5. Avisa com ``notify-send``.

A chave vem, nesta ordem: do arquivo indicado (``--key-file`` ou
``deepgram_key_file`` na config); da variável ``DEEPGRAM_API_KEY``; do
primeiro arquivo existente em ``DEFAULT_KEY_FILES``. Arquivo só com
permissão 600. O programa nunca escreve a chave em log, mensagem de erro ou
arquivo de saída.

Códigos de saída: 0 feito ou pulado; 2 erro de uso/config; 3 sem chave;
4 falha do ffmpeg; 5 falha do Deepgram.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import formats

log = logging.getLogger("mr-transcribe")

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "mr-postprocess"
DEFAULT_CONFIG_PATH = CONFIG_DIR / "config.json"

KEY_ENV = "DEEPGRAM_API_KEY"
# Sem arquivo indicado nem variável: o primeiro destes que existir.
DEFAULT_KEY_FILES = (
    CONFIG_DIR / "deepgram.key",
    Path.home() / ".config" / "agent-fleet" / "deepgram.key",
)

DEFAULTS: dict = {
    # None = variável de ambiente ou DEFAULT_KEY_FILES.
    "deepgram_key_file": None,
    # Pasta das imagens por gravação (contrato D3). None = <pasta do vídeo>/frames.
    "frames_dir": None,
    "deepgram_url": "https://api.deepgram.com/v1/listen",
    "model": "nova-3",
    "language": "pt-BR",
    # Gravações curtas (teste, chamada que caiu) não valem a cobrança.
    "min_duration_seconds": 60,
    "request_timeout_seconds": 900,
    "retries": 2,
    "notify": True,
}

EXIT_OK, EXIT_USAGE, EXIT_NO_KEY, EXIT_FFMPEG, EXIT_DEEPGRAM = 0, 2, 3, 4, 5


class TranscribeError(Exception):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- config

def load_config(path: Path | None) -> dict:
    cfg = dict(DEFAULTS)
    path = path or DEFAULT_CONFIG_PATH
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TranscribeError(f"config inválida em {path}: {exc}", EXIT_USAGE)
        if not isinstance(data, dict):
            raise TranscribeError(f"config inválida em {path}: esperava um objeto", EXIT_USAGE)
        unknown = set(data) - set(DEFAULTS)
        if unknown:
            log.warning("chaves desconhecidas na config ignoradas: %s", ", ".join(sorted(unknown)))
        cfg.update({k: v for k, v in data.items() if k in DEFAULTS})
    return cfg


def read_key(path: str) -> str:
    """Lê a chave do Deepgram. Nunca inclui o conteúdo em mensagens."""
    p = Path(path).expanduser()
    try:
        st = p.stat()
    except FileNotFoundError:
        raise TranscribeError(f"sem chave do Deepgram: {p} não existe", EXIT_NO_KEY)
    if not stat.S_ISREG(st.st_mode):
        raise TranscribeError(f"chave do Deepgram: {p} não é um arquivo", EXIT_NO_KEY)
    if st.st_mode & 0o077:
        raise TranscribeError(
            f"chave do Deepgram: {p} tem permissão {stat.S_IMODE(st.st_mode):o}; "
            f"use chmod 600", EXIT_NO_KEY)
    key = p.read_text(encoding="utf-8").strip()
    if not key or any(c.isspace() for c in key):
        raise TranscribeError(f"chave do Deepgram: {p} vazio ou com mais de um valor", EXIT_NO_KEY)
    return key


def resolve_key(cfg: dict, env: dict | None = None) -> str:
    """Arquivo indicado > ``DEEPGRAM_API_KEY`` > ``DEFAULT_KEY_FILES``."""
    env = os.environ if env is None else env
    if cfg.get("deepgram_key_file"):
        return read_key(cfg["deepgram_key_file"])
    value = (env.get(KEY_ENV) or "").strip()
    if value:
        if any(c.isspace() for c in value):
            raise TranscribeError(f"chave do Deepgram: {KEY_ENV} com mais de um valor", EXIT_NO_KEY)
        return value
    for path in DEFAULT_KEY_FILES:
        if path.exists():
            return read_key(str(path))
    tried = ", ".join(str(p) for p in DEFAULT_KEY_FILES)
    raise TranscribeError(f"sem chave do Deepgram: defina {KEY_ENV} ou crie {tried}", EXIT_NO_KEY)


# --------------------------------------------------------------------------- mídia

def probe_duration(video: Path) -> float:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video)],
            check=True, capture_output=True, text=True, timeout=120).stdout.strip()
        return float(out)
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
        raise TranscribeError(f"ffprobe não leu a duração de {video}: {exc}", EXIT_FFMPEG)


def extract_audio(video: Path, dest: Path) -> None:
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
           "-i", str(video), "-vn", "-map", "0:a:0", "-ac", "1", "-ar", "16000",
           "-c:a", "libopus", "-b:a", "32k", "-application", "voip", str(dest)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except (subprocess.SubprocessError, OSError) as exc:
        raise TranscribeError(f"ffmpeg falhou: {exc}", EXIT_FFMPEG)
    if proc.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
        tail = (proc.stderr or "").strip().splitlines()[-3:]
        raise TranscribeError(f"ffmpeg falhou ({proc.returncode}): {' | '.join(tail)}", EXIT_FFMPEG)


# --------------------------------------------------------------------------- Deepgram

def build_url(cfg: dict) -> str:
    params = {
        "model": cfg["model"],
        "language": cfg["language"],
        "diarize": "true",
        "utterances": "true",
        "smart_format": "true",
        "punctuate": "true",
        "paragraphs": "true",
    }
    return f"{cfg['deepgram_url']}?{urllib.parse.urlencode(params)}"


def call_deepgram(audio: Path, key: str, cfg: dict) -> bytes:
    url = build_url(cfg)
    body = audio.read_bytes()
    attempts = int(cfg["retries"]) + 1
    last = ""
    for attempt in range(1, attempts + 1):
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Authorization": f"Token {key}",
            "Content-Type": "audio/ogg",
        })
        try:
            with urllib.request.urlopen(req, timeout=float(cfg["request_timeout_seconds"])) as resp:
                data = resp.read()
            json.loads(data)  # resposta tem que ser JSON válido antes de gravar
            return data
        except urllib.error.HTTPError as exc:
            detail = _error_detail(exc)
            last = f"HTTP {exc.code}{detail}"
            if exc.code < 500 and exc.code != 429:
                break  # 4xx (chave errada, parâmetro inválido): repetir não ajuda
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = f"{type(exc).__name__}: {exc}"
        if attempt < attempts:
            log.warning("Deepgram falhou (%s); tentativa %d de %d", last, attempt + 1, attempts)
            time.sleep(min(30, 5 * attempt))
    raise TranscribeError(f"Deepgram falhou: {last}", EXIT_DEEPGRAM)


def _error_detail(exc: urllib.error.HTTPError) -> str:
    try:
        payload = json.loads(exc.read() or b"{}")
    except (ValueError, OSError):
        return ""
    msg = payload.get("err_msg") or payload.get("message") or payload.get("err_code")
    return f" ({str(msg)[:200]})" if msg else ""


# --------------------------------------------------------------------------- saída

def outputs_for(video: Path, cfg: dict | None = None) -> dict[str, Path]:
    out = {ext: video.with_suffix(f".{ext}") for ext in ("json", "txt", "srt")}
    frames = (cfg or {}).get("frames_dir")
    frames = Path(frames).expanduser() if frames else video.parent / "frames"
    out["transcript"] = frames / video.stem / "transcript.json"
    return out


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, 0o664 & ~_umask())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _umask() -> int:
    mask = os.umask(0)
    os.umask(mask)
    return mask


def write_outputs(video: Path, raw: bytes, cfg: dict | None = None) -> dict[str, Path]:
    response = json.loads(raw)
    out = outputs_for(video, cfg)
    _write_atomic(out["txt"], formats.to_txt(response).encode("utf-8"))
    _write_atomic(out["srt"], formats.to_srt(response).encode("utf-8"))
    # Contrato D3: a pasta da gravação (a mesma das imagens) leva a transcrição.
    out["transcript"].parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(out["transcript"], raw)
    _write_atomic(out["json"], raw)  # por último: marca de concluído
    return out


def notify(cfg: dict, summary: str, body: str = "", urgency: str = "normal") -> None:
    if not cfg.get("notify"):
        return
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.run(["notify-send", "-a", "MeetingRecorder", "-u", urgency, summary, body],
                       capture_output=True, timeout=10)
    except (subprocess.SubprocessError, OSError):
        pass  # notificação é cortesia; sem sessão gráfica não é erro


# --------------------------------------------------------------------------- fluxo

def transcribe(video: Path, cfg: dict, force: bool = False) -> str:
    """Executa a transcrição. Devolve 'done' ou o motivo do pulo."""
    video = video.expanduser().resolve()
    if not video.is_file():
        raise TranscribeError(f"vídeo não encontrado: {video}", EXIT_USAGE)
    out = outputs_for(video, cfg)
    if out["json"].exists() and not force:
        if not out["transcript"].exists():
            # Transcrita antes do contrato D3: completa a pasta sem chamar o Deepgram.
            out["transcript"].parent.mkdir(parents=True, exist_ok=True)
            _write_atomic(out["transcript"], out["json"].read_bytes())
            log.info("já transcrito; copiado para %s", out["transcript"])
        else:
            log.info("já transcrito, pulando: %s", out["json"])
        return "skip:exists"

    lock_path = video.parent / f".{video.stem}.transcribe.lock"
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            log.info("outra transcrição de %s em andamento, pulando", video.name)
            return "skip:locked"
        try:
            if out["json"].exists() and not force:
                return "skip:exists"
            duration = probe_duration(video)
            min_dur = float(cfg["min_duration_seconds"])
            if duration < min_dur:
                log.info("gravação de %.0f s abaixo do mínimo de %.0f s, pulando", duration, min_dur)
                return "skip:short"
            key = resolve_key(cfg)
            started = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="mr-transcribe-") as tmp:
                audio = Path(tmp) / "audio.ogg"
                log.info("extraindo áudio de %s (%.0f s)", video.name, duration)
                extract_audio(video, audio)
                log.info("enviando %.1f MB ao Deepgram", audio.stat().st_size / 1e6)
                raw = call_deepgram(audio, key, cfg)
            write_outputs(video, raw, cfg)
            log.info("transcrição pronta em %.0f s: %s", time.monotonic() - started, out["txt"])
            return "done"
        finally:
            lock_path.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mr-transcribe",
                                description="Transcreve uma gravação do MeetingRecorder com o Deepgram.")
    p.add_argument("video", type=Path, help="arquivo .mkv da gravação")
    p.add_argument("--config", type=Path, help=f"config JSON (padrão {DEFAULT_CONFIG_PATH})")
    p.add_argument("--key-file", help=f"arquivo da chave do Deepgram (permissão 600); "
                                      f"sem ele, {KEY_ENV} ou {DEFAULT_KEY_FILES[0]}")
    p.add_argument("--frames-dir", help="pasta das pastas por gravação (padrão: frames/ ao lado do vídeo)")
    p.add_argument("--min-duration", type=float, help="duração mínima em segundos")
    p.add_argument("--language", help="idioma (padrão pt-BR)")
    p.add_argument("--model", help="modelo (padrão nova-3)")
    p.add_argument("--force", action="store_true", help="transcreve mesmo que já exista o .json")
    p.add_argument("--no-notify", action="store_true", help="não chama o notify-send")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s mr-transcribe %(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
    except TranscribeError as exc:
        log.error("%s", exc)
        return exc.code
    for opt, key in (("key_file", "deepgram_key_file"), ("frames_dir", "frames_dir"),
                     ("min_duration", "min_duration_seconds"),
                     ("language", "language"), ("model", "model")):
        if getattr(args, opt) is not None:
            cfg[key] = getattr(args, opt)
    if args.no_notify:
        cfg["notify"] = False

    name = args.video.name
    try:
        result = transcribe(args.video, cfg, force=args.force)
    except TranscribeError as exc:
        log.error("%s", exc)
        urgency = "normal" if exc.code == EXIT_NO_KEY else "critical"
        notify(cfg, "Transcrição falhou", f"{name}: {exc}", urgency=urgency)
        return exc.code
    if result == "done":
        notify(cfg, "Transcrição pronta", f"{args.video.with_suffix('.txt').name}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
