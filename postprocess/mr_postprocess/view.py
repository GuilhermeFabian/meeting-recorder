"""Visualizador das imagens por evento com a transcrição (IND-1219, IND-1225).

``mr-view <pasta>`` lê ``<pasta>/index.json`` (saída do extrator de imagens)
e a resposta do Deepgram da mesma gravação (``<pasta>/transcript.json``, do
contrato D3, ou ``NOME.json`` ao lado do vídeo), e grava
``<pasta>/visualizador.html``: uma página estática, com os dados embutidos, que
abre direto do disco (``file://``), sem servidor nem rede. As imagens e o vídeo
são referenciados por caminho relativo, então a página continua funcionando
se a pasta da gravação for movida inteira. Com ``--servir``, a mesma página é
servida em ``http://127.0.0.1``, só com os arquivos da gravação.

A tela segue o documento ``ux`` da IND-1224 (D13): imagem à esquerda e, à
direita, uma seção por evento com as falas dele.

Layout padrão das pastas (o do MeetingRecorder)::

    ~/Videos/MeetingRecorder/NOME.mkv
    ~/Videos/MeetingRecorder/NOME.json            (Deepgram)
    ~/Videos/MeetingRecorder/frames/NOME/transcript.json   (a mesma resposta, D3)
    ~/Videos/MeetingRecorder/frames/NOME/index.json
    ~/Videos/MeetingRecorder/frames/NOME/NNN_HH-MM-SS_{antes,depois}.webp

Cada evento tem um instante ``t`` (``before_t``, logo antes da mudança). A fala
é dividida por esses instantes: o trecho do evento k vai de ``t[k]`` até
``t[k+1]`` (o que se falou com aquela tela à vista); o que veio antes do
primeiro evento fica com ele. Na página, cada evento da lista traz as frases
dele, e um clique numa frase leva ao evento dono dela.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from bisect import bisect_right
from pathlib import Path

INDEX_NAME = "index.json"
TRANSCRIPT_NAME = "transcript.json"
ALL_EVENTS_NAME = "events_all.json"
OUT_NAME = "visualizador.html"
TEMPLATE = Path(__file__).with_name("viewer.html")
DATA_MARK = "/*__MR_DATA__*/null"
# Tamanho da análise do protótipo, em que a ``box`` está; o extrator novo grava
# o tamanho real em ``events_all.json`` (``size.analysis``).
DEFAULT_ANALYSIS = (480, 300)
IMG_SUFFIX = {"before": "antes", "after": "depois"}
VIDEO_EXTS = (".mkv", ".mp4", ".webm")


# --------------------------------------------------------------------------
# Transcrição


def _speaker(x) -> int:
    try:
        return int(x or 0)
    except (TypeError, ValueError):
        return 0


def phrases(response: dict | None) -> list[dict]:
    """Frases com tempo e falante, em ordem.

    Usa as frases dos parágrafos do Deepgram (a unidade mais fina com
    pontuação); sem parágrafos, as *utterances*; sem elas, as palavras
    agrupadas por falante e pausa.
    """
    if not response:
        return []
    results = response.get("results") or {}
    out: list[dict] = []
    alts = [(ch.get("alternatives") or [{}])[0] for ch in results.get("channels") or []]
    for alt in alts:
        for para in (alt.get("paragraphs") or {}).get("paragraphs") or []:
            spk = _speaker(para.get("speaker"))
            for s in para.get("sentences") or []:
                text = (s.get("text") or "").strip()
                if text:
                    out.append({"s": float(s["start"]), "e": float(s["end"]), "spk": spk, "text": text})
    if not out:
        for u in results.get("utterances") or []:
            text = (u.get("transcript") or "").strip()
            if text:
                out.append({"s": float(u["start"]), "e": float(u["end"]),
                            "spk": _speaker(u.get("speaker")), "text": text})
    if not out:
        for alt in alts:
            cur = None
            for w in alt.get("words") or []:
                spk = _speaker(w.get("speaker"))
                word = w.get("punctuated_word") or w.get("word") or ""
                if cur and cur["spk"] == spk and float(w["start"]) - cur["e"] < 1.5:
                    cur["text"] += " " + word
                    cur["e"] = float(w["end"])
                else:
                    cur = {"s": float(w["start"]), "e": float(w["end"]), "spk": spk, "text": word}
                    out.append(cur)
    out.sort(key=lambda p: (p["s"], p["e"]))
    return out


def assign(phr: list[dict], times: list[float]) -> None:
    """Grava em cada frase o índice do evento dono (``ev``): o último evento
    com ``t <= início da frase``; antes do primeiro evento, o evento 0."""
    for p in phr:
        p["ev"] = max(bisect_right(times, p["s"]) - 1, 0) if times else -1


# --------------------------------------------------------------------------
# Eventos e arquivos


def _image(folder: Path, e: dict, which: str, k: int) -> str | None:
    """Nome do arquivo de imagem, relativo à pasta.

    O ``index.json`` do protótipo aponta para ``frames/eNNN_before.webp``, mas
    as imagens foram renomeadas para ``NNN_HH-MM-SS_antes.webp``: procura o
    nome gravado e, se não existir, o do padrão novo pelo número do evento.
    """
    name = e.get(which + "_img")
    if name:
        for cand in (name, Path(name).name):
            if (folder / cand).is_file():
                return Path(cand).as_posix()
    num = int(e.get("id", k)) + 1
    hits = sorted(folder.glob(f"{num:03d}_*_{IMG_SUFFIX[which]}.*"))
    return hits[0].name if hits else None


def analysis_size(folder: Path) -> tuple[int, int]:
    p = folder / ALL_EVENTS_NAME
    try:
        w, h = json.loads(p.read_text())["size"]["analysis"]
        return int(w), int(h)
    except (OSError, ValueError, KeyError, TypeError):
        return DEFAULT_ANALYSIS


def events(folder: Path) -> list[dict]:
    raw = json.loads((folder / INDEX_NAME).read_text())
    if isinstance(raw, dict):
        raw = raw.get("events") or []
    aw, ah = analysis_size(folder)
    out = []
    for k, e in enumerate(raw):
        bt = float(e.get("before_t", e.get("before", 0)))
        at = float(e.get("after_t", e.get("after", bt)))
        box = e.get("box")
        rel = None
        if box and len(box) == 4:
            x0, y0, x1, y1 = (float(v) for v in box)
            rel = [round(min(max(v, 0.0), 1.0), 4) for v in (x0 / aw, y0 / ah, x1 / aw, y1 / ah)]
        out.append({
            "t": bt, "at": at,
            "before": _image(folder, e, "before", k), "after": _image(folder, e, "after", k),
            "box": rel, "type": e.get("type"), "scroll": e.get("scroll_px") or 0,
        })
    out.sort(key=lambda x: x["t"])
    return out


def _recording_name(folder: Path) -> str:
    return folder.resolve().name


def find_sibling(folder: Path, exts: tuple[str, ...]) -> Path | None:
    """Arquivo da gravação com o mesmo nome da pasta: dentro dela ou duas
    pastas acima (``<dir>/frames/NOME`` -> ``<dir>/NOME.ext``)."""
    name = _recording_name(folder)
    base = folder.resolve()
    for d in (base, base.parent, base.parent.parent):
        for ext in exts:
            p = d / (name + ext)
            if p.is_file():
                return p
    return None


def find_transcript(folder: Path) -> Path | None:
    """``transcript.json`` da pasta (D3) ou ``NOME.json`` da gravação."""
    p = Path(folder) / TRANSCRIPT_NAME
    return p if p.is_file() else find_sibling(folder, (".json",))


def video_duration(video: Path | None) -> float | None:
    """Duração pelo ffprobe, para a linha do tempo de gravação sem transcrição."""
    if not video or not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", str(video)],
            capture_output=True, text=True, timeout=20, check=False).stdout
        return float(out.strip()) or None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def build_data(folder: Path, transcript: Path | None = None, video: Path | None = None) -> dict:
    folder = Path(folder)
    if not (folder / INDEX_NAME).is_file():
        raise FileNotFoundError(f"{folder / INDEX_NAME} não existe")
    evs = events(folder)
    tpath = transcript or find_transcript(folder)
    response = json.loads(Path(tpath).read_text()) if tpath else None
    phr = phrases(response)
    assign(phr, [e["t"] for e in evs])
    vpath = video or find_sibling(folder, VIDEO_EXTS)
    duration = None
    if response:
        duration = (response.get("metadata") or {}).get("duration")
    if not duration:
        duration = video_duration(vpath)
    return {
        "name": _recording_name(folder),
        "events": evs,
        "phrases": phr,
        "transcript": Path(tpath).name if tpath else None,
        "video": os.path.relpath(Path(vpath).resolve(), folder.resolve()) if vpath else None,
        "video_abs": str(Path(vpath).resolve()) if vpath else None,
        "duration": duration,
    }


def _embed(data: dict) -> str:
    s = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    # Dentro de <script>: "</" fecharia a tag; U+2028/9 quebram JS antigo.
    return s.replace("</", "<\\/").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def render(data: dict) -> str:
    html = TEMPLATE.read_text()
    if DATA_MARK not in html:
        raise RuntimeError("modelo do visualizador sem o marcador de dados")
    title = re.sub(r"[<>&\"']", "", data["name"])
    return html.replace(DATA_MARK, _embed(data)).replace("__MR_TITLE__", title)


def write(folder: Path, data: dict, out: Path | None = None) -> Path:
    out = Path(out) if out else Path(folder) / OUT_NAME
    tmp = out.with_suffix(".tmp")
    tmp.write_text(render(data))
    os.replace(tmp, out)
    return out


# --------------------------------------------------------------------------
# Servidor local (--servir)


def make_server(folder: Path, page: Path, video: Path | None, port: int = 0) -> ThreadingHTTPServer:
    """Servidor em 127.0.0.1 que entrega só a página, os arquivos da pasta da
    gravação e o vídeo dela (com ``Range``, para o vídeo pular de ponto).

    A raiz é a pasta comum à pasta das imagens e ao vídeo, para que os caminhos
    relativos da página (``../../NOME.mkv``) valham também por HTTP; o resto
    dessa raiz (outras gravações) responde 404.
    """
    folder = Path(folder).resolve()
    page = Path(page).resolve()
    video = Path(video).resolve() if video else None
    allowed_dirs = [folder, page.parent]
    allowed_files = {page} | ({video} if video else set())
    root = Path(os.path.commonpath([folder, page.parent] + ([video.parent] if video else [])))

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(root), **kw)

        def log_message(self, fmt, *args):  # silencioso: só erros vão ao stderr
            pass

        def _target(self) -> Path | None:
            p = Path(self.translate_path(self.path)).resolve()
            if p in allowed_files or (p.is_file() and any(d == p.parent for d in allowed_dirs)):
                return p
            return None

        def send_head(self):
            p = self._target()
            if p is None or not p.is_file():
                self.send_error(HTTPStatus.NOT_FOUND)
                return None
            size = p.stat().st_size
            ctype = self.guess_type(str(p))
            if p.suffix == ".mkv":
                ctype = "video/x-matroska"
            rng = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
            f = open(p, "rb")
            if rng and (rng.group(1) or rng.group(2)):
                a, b = rng.groups()
                if a:
                    start, end = int(a), min(int(b) if b else size - 1, size - 1)
                else:
                    start, end = max(size - int(b), 0), size - 1
                if start >= size or start > end:
                    f.close()
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return None
                f.seek(start)
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                length = end - start + 1
            else:
                self.send_response(HTTPStatus.OK)
                length = size
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self._left = length
            return f

        def copyfile(self, source, outputfile):
            left = getattr(self, "_left", None)
            while left is None or left > 0:
                buf = source.read(65536 if left is None else min(65536, left))
                if not buf:
                    break
                try:
                    outputfile.write(buf)
                except (BrokenPipeError, ConnectionResetError):
                    break
                if left is not None:
                    left -= len(buf)

        def list_directory(self, path):
            self.send_error(HTTPStatus.NOT_FOUND)
            return None

    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.page_url = "http://127.0.0.1:%d/%s" % (
        srv.server_address[1], "/".join(page.relative_to(root).parts))
    return srv


# --------------------------------------------------------------------------
# CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="mr-view",
        description="Gera e abre o visualizador das imagens por evento com a transcrição.",
    )
    ap.add_argument("pasta", type=Path,
                    help="pasta das imagens (frames/NOME), com index.json; "
                         "ou o vídeo NOME.mkv (usa frames/NOME ao lado)")
    ap.add_argument("--transcricao", type=Path,
                    help="JSON do Deepgram (padrão: transcript.json da pasta ou NOME.json ao lado do vídeo)")
    ap.add_argument("--video", type=Path, help="vídeo da gravação (padrão: NOME.mkv ao lado)")
    ap.add_argument("--saida", type=Path, help=f"arquivo HTML (padrão: <pasta>/{OUT_NAME})")
    ap.add_argument("--nao-abrir", action="store_true", help="só gera o HTML, sem abrir o navegador")
    ap.add_argument("--servir", nargs="?", type=int, const=0, metavar="PORTA",
                    help="serve a página em http://127.0.0.1 (porta livre, ou PORTA) até Ctrl+C, "
                         "em vez de abrir por file://")
    return ap


def resolve_folder(p: Path) -> Path:
    p = Path(p).expanduser()
    if p.is_file() and p.suffix in VIDEO_EXTS:
        return p.parent / "frames" / p.stem
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    folder = resolve_folder(args.pasta)
    try:
        data = build_data(folder, args.transcricao, args.video)
    except (OSError, ValueError) as exc:
        print(f"mr-view: {exc}", file=sys.stderr)
        return 2
    out = write(folder, data, args.saida)
    n_img = sum(1 for e in data["events"] if e["before"] or e["after"])
    print(f"{out}: {len(data['events'])} eventos ({n_img} com imagem), "
          f"{len(data['phrases'])} frases" + ("" if data["transcript"] else " (sem transcrição)")
          + ("" if data["video"] else ", sem vídeo"))
    if args.servir is not None:
        video = Path(data["video_abs"]) if data["video_abs"] else None
        try:
            srv = make_server(folder, out, video, args.servir)
        except OSError as exc:
            print(f"mr-view: não consegui abrir a porta: {exc}", file=sys.stderr)
            return 2
        print(f"servindo em {srv.page_url} (Ctrl+C encerra)", flush=True)
        if not args.nao_abrir:
            webbrowser.open(srv.page_url)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
        return 0
    if not args.nao_abrir:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
