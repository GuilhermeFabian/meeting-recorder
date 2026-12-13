"""Visualizador das imagens por evento com a transcrição (IND-1219, v1).

``mr-view <pasta>`` lê ``<pasta>/index.json`` (saída do extrator de imagens)
e o ``.json`` do Deepgram da mesma gravação, e grava
``<pasta>/visualizador.html``: uma página estática, com os dados embutidos, que
abre direto do disco (``file://``), sem servidor nem rede. As imagens e o vídeo
são referenciados por caminho relativo, então a página continua funcionando
se a pasta da gravação for movida inteira.

Layout padrão das pastas (o do MeetingRecorder)::

    ~/Videos/MeetingRecorder/NOME.mkv
    ~/Videos/MeetingRecorder/NOME.json            (Deepgram)
    ~/Videos/MeetingRecorder/frames/NOME/index.json
    ~/Videos/MeetingRecorder/frames/NOME/NNN_HH-MM-SS_{antes,depois}.webp

Cada evento tem um instante ``t`` (``before_t``, logo antes da mudança). A fala
é dividida por esses instantes: o trecho do evento k vai de ``t[k]`` até
``t[k+1]`` (o que se falou com aquela tela à vista); o que veio antes do
primeiro evento fica com ele. Na página, o painel mostra o trecho do evento
anterior e o do evento atual, e um clique numa frase leva ao evento dono dela.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import webbrowser
from bisect import bisect_right
from pathlib import Path

INDEX_NAME = "index.json"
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


def build_data(folder: Path, transcript: Path | None = None, video: Path | None = None) -> dict:
    folder = Path(folder)
    if not (folder / INDEX_NAME).is_file():
        raise FileNotFoundError(f"{folder / INDEX_NAME} não existe")
    evs = events(folder)
    tpath = transcript or find_sibling(folder, (".json",))
    response = json.loads(Path(tpath).read_text()) if tpath else None
    phr = phrases(response)
    assign(phr, [e["t"] for e in evs])
    vpath = video or find_sibling(folder, VIDEO_EXTS)
    duration = None
    if response:
        duration = (response.get("metadata") or {}).get("duration")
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
# CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="mr-view",
        description="Gera e abre o visualizador das imagens por evento com a transcrição.",
    )
    ap.add_argument("pasta", type=Path,
                    help="pasta das imagens (frames/NOME), com index.json; "
                         "ou o vídeo NOME.mkv (usa frames/NOME ao lado)")
    ap.add_argument("--transcricao", type=Path, help="JSON do Deepgram (padrão: NOME.json ao lado do vídeo)")
    ap.add_argument("--video", type=Path, help="vídeo da gravação (padrão: NOME.mkv ao lado)")
    ap.add_argument("--saida", type=Path, help=f"arquivo HTML (padrão: <pasta>/{OUT_NAME})")
    ap.add_argument("--nao-abrir", action="store_true", help="só gera o HTML, sem abrir o navegador")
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
    if not args.nao_abrir:
        webbrowser.open(out.resolve().as_uri())
    return 0


if __name__ == "__main__":
    sys.exit(main())
