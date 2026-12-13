"""Extrator de imagens por evento (IND-1218).

Determinístico (ffmpeg + numpy, sem modelo). Lê a gravação ``.mkv`` uma vez,
por streaming, a 1 fps em tons de cinza e baixa resolução; acha os momentos em
que a tela mudou de forma persistente; e, para cada um, salva a imagem de
antes e a de depois em resolução cheia, mais um ``index.json``::

    frames/<nome>/NNN_HH-MM-SS_antes.webp
    frames/<nome>/NNN_HH-MM-SS_depois.webp
    frames/<nome>/index.json

Etapas (as três primeiras vêm do protótipo da IND-1215):

1. **Passagem grossa** (1 fps, 480x300 por padrão): diferença por blocos de
   30x30 entre quadros seguidos. Um bloco "mudou" quando mais de 4% dos pixels
   variam mais de 25 níveis.
2. **Máscara dinâmica**: blocos com ruído de baixa amplitude em 40% ou mais dos
   segundos de uma janela de 31 s (vídeo de câmera, relógio) não contam.
3. **Eventos**: segundos com 2+ blocos mudados, unidos quando a pausa é de até
   2 s. Persistente quando a região mudou mais de 1% entre antes e depois.
4. **Melhorias** (ligadas por padrão; ``--prototipo`` desliga todas e reproduz o
   protótipo):

   * ``divide``: um evento longo é dividido quando o tipo de movimento muda
     (rolagem -> clique), quando a mudança escala (hover -> clique) ou quando a
     região salta para outro lugar depois de uma pausa; o "antes" de cada parte
     é o quadro logo antes dela;
   * ``rolagem``: deslocamento vertical por segundo, por votação dos blocos que
     mudaram (até 60% da altura), somado ao longo do evento;
   * ``interface``: descarta mudanças de interface conhecidas (destaque de
     miniatura colado a uma região de vídeo, controles flutuantes que somem
     sozinhos em poucos segundos).

5. **Passagem fina** (10 fps, 4 s em volta de cada evento) para achar o quadro
   logo antes da mudança, e extração das imagens em resolução cheia (WebP).

Os quadros da passagem grossa ficam na memória comprimidos (zlib), em vez do
arquivo ``raw`` de centenas de MB do protótipo.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import subprocess
import sys
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterable, Iterator

try:
    import numpy as np
except ImportError:  # o mr-transcribe só usa a biblioteca padrão; o extrator precisa do numpy
    np = None  # main() avisa

INDEX_NAME = "index.json"
ALL_EVENTS_NAME = "events_all.json"  # nome que o mr-view (IND-1219) lê
IMG_SUFFIX = {"before": "antes", "after": "depois"}


# --------------------------------------------------------------------------
# Parâmetros


@dataclasses.dataclass
class Params:
    width: int = 480  # largura da análise; a altura sai do vídeo (múltiplo de block)
    height: int = 0  # 0 = proporcional ao vídeo
    block: int = 30
    pix_thr: int = 25  # variação de pixel que conta como mudança
    noise_thr: int = 5  # variação que conta como ruído (vídeo de câmera)
    block_frac: float = 0.04  # fração de pixels para o bloco contar
    dyn_window: int = 31  # janela (s, ímpar) da máscara dinâmica
    dyn_rate: float = 0.4  # fração de segundos com ruído para virar dinâmico
    min_blocks: int = 2  # blocos mudados para o segundo contar
    max_gap: int = 2  # pausa (s) que ainda une dois trechos
    persist_frac: float = 0.01  # fração da região mudada entre antes e depois
    page_area: float = 0.5  # área (fração) acima da qual o evento é "page"
    settle: int = 2  # segundos depois do fim para o quadro "depois"
    # região de interesse e áreas ignoradas, em pixels do vídeo original
    roi: tuple[int, int, int, int] | None = None
    ignore: tuple[tuple[int, int, int, int], ...] = ()
    # melhorias (desligadas em --prototipo)
    split: bool = True
    scroll: bool = True
    ui_filter: bool = True
    scroll_max_frac: float = 0.6  # deslocamento máximo testado (fração da altura da análise)
    scroll_min_rows: int = 60  # altura mínima da região para testar rolagem
    scroll_min_blocks: int = 3  # blocos mínimos que votam no mesmo deslocamento
    scroll_fit: float = 0.6  # fração dos blocos que mudaram que precisa bater no deslocamento
    scroll_min_px: int = 2  # deslocamento mínimo (px da análise); 1 px vem de layout que muda
    split_major_blocks: int = 10  # blocos de um segundo que contam como mudança grande
    split_ratio: float = 3.0  # escalada: >= ratio x o máximo do subevento atual
    ui_revert_s: int = 4  # controle flutuante: volta ao "antes" em até N s
    ui_revert_max_area: float = 0.15
    ui_halo: int = 2  # blocos em volta da região de câmera (destaque de miniatura)
    ui_tile_window: int = 181  # câmera = ruído de longo prazo (janela em s, ímpar)...
    ui_tile_rate: float = 0.5  # ...em pelo menos metade dos segundos
    ui_halo_max_area: float = 0.08
    # passagem fina e imagens
    fine: bool = True
    fine_fps: int = 10
    webp_quality: int = 80
    jobs: int = 4

    @classmethod
    def prototype(cls, **kw) -> "Params":
        """Os limites e o comportamento exatos do protótipo da IND-1215."""
        base = dict(split=False, scroll=False, ui_filter=False)
        base.update(kw)
        return cls(**base)


# --------------------------------------------------------------------------
# Leitura do vídeo


def probe_size(video: Path) -> tuple[int, int, float]:
    """(largura, altura, duração em s) do primeiro fluxo de vídeo."""
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration",
            "-of", "json", str(video),
        ],
        capture_output=True, text=True, check=True,
    ).stdout
    d = json.loads(out)
    st = d["streams"][0]
    return int(st["width"]), int(st["height"]), float(d.get("format", {}).get("duration") or 0)


def analysis_size(src_w: int, src_h: int, p: Params) -> tuple[int, int]:
    w = p.width - p.width % p.block
    if p.height:
        return w, p.height - p.height % p.block
    h = round(w * src_h / src_w / p.block) * p.block
    return w, max(p.block, h)


def decode_gray(video: Path, w: int, h: int) -> Iterator[np.ndarray]:
    """Quadros a 1 fps, cinza, w x h, lidos do ffmpeg por pipe (sem arquivo raw)."""
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-an",
        "-vf", f"fps=1,scale={w}:{h}:flags=area,format=gray",
        "-f", "rawvideo", "-",
    ]
    fs = w * h
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        assert proc.stdout is not None
        while True:
            buf = proc.stdout.read(fs)
            if len(buf) < fs:
                break
            yield np.frombuffer(buf, dtype=np.uint8).reshape(h, w)
    finally:
        if proc.stdout:
            proc.stdout.close()
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        rc = proc.wait()
        if rc not in (0, None) and rc != -13:  # -13: SIGPIPE quando paramos antes
            raise RuntimeError(f"ffmpeg falhou ({rc}): {err.strip()[-500:]}")


class FrameStore:
    """Quadros da passagem grossa comprimidos com zlib (texto de tela comprime ~10x)."""

    def __init__(self, h: int, w: int):
        self.h, self.w = h, w
        self._blobs: list[bytes] = []
        self._cache: dict[int, np.ndarray] = {}

    def append(self, frame: np.ndarray) -> None:
        self._blobs.append(zlib.compress(np.ascontiguousarray(frame).tobytes(), 1))

    def __len__(self) -> int:
        return len(self._blobs)

    def __getitem__(self, i: int) -> np.ndarray:
        f = self._cache.get(i)
        if f is None:
            f = np.frombuffer(zlib.decompress(self._blobs[i]), dtype=np.uint8).reshape(self.h, self.w)
            if len(self._cache) > 64:
                self._cache.clear()
            self._cache[i] = f
        return f

    def nbytes(self) -> int:
        return sum(len(b) for b in self._blobs)


# --------------------------------------------------------------------------
# Passagem grossa


@dataclasses.dataclass
class Coarse:
    store: FrameStore
    ch: np.ndarray  # (n-1, gy, gx) bool: bloco mudou entre i e i+1
    lo: np.ndarray  # (n-1, gy, gx) bool: ruído de baixa amplitude

    @property
    def n(self) -> int:
        return len(self.store)


def block_counts(mask: np.ndarray, bs: int) -> np.ndarray:
    h, w = mask.shape
    return mask.reshape(h // bs, bs, w // bs, bs).sum(axis=(1, 3), dtype=np.int32)


def coarse_pass(frames: Iterable[np.ndarray], p: Params, h: int, w: int) -> Coarse:
    store = FrameStore(h, w)
    gy, gx = h // p.block, w // p.block
    ch: list[np.ndarray] = []
    lo: list[np.ndarray] = []
    prev = None
    for f in frames:
        store.append(f)
        cur = f.astype(np.int16)
        if prev is not None:
            ad = np.abs(cur - prev)
            ch.append(block_counts(ad > p.pix_thr, p.block) / (p.block * p.block) > p.block_frac)
            lo.append(block_counts(ad > p.noise_thr, p.block) / (p.block * p.block) > p.block_frac)
        prev = cur
    empty = np.zeros((0, gy, gx), dtype=bool)
    return Coarse(store, np.array(ch) if ch else empty, np.array(lo) if lo else empty)


def dynamic_mask(lo: np.ndarray, p: Params, window: int | None = None, rate_min: float | None = None) -> np.ndarray:
    """Blocos com ruído em >= dyn_rate dos segundos de uma janela centrada, dilatados 1 bloco."""
    k = window or p.dyn_window
    lof = lo.astype(np.float32)
    cs = np.cumsum(np.pad(lof, ((k // 2 + 1, k // 2), (0, 0), (0, 0))), axis=0)
    rate = (cs[k:] - cs[:-k]) / k
    dyn = rate >= (p.dyn_rate if rate_min is None else rate_min)
    dd = dyn.copy()
    dd[:, 1:, :] |= dyn[:, :-1, :]
    dd[:, :-1, :] |= dyn[:, 1:, :]
    dd[:, :, 1:] |= dyn[:, :, :-1]
    dd[:, :, :-1] |= dyn[:, :, 1:]
    return dd


def region_mask(gy: int, gx: int, sx: float, sy: float, p: Params) -> np.ndarray:
    """Blocos válidos pela região de interesse e pelas áreas ignoradas (pixels do original)."""
    bs = p.block
    m = np.ones((gy, gx), dtype=bool)

    def blocks(r: tuple[int, int, int, int]) -> tuple[slice, slice]:
        x0, y0, x1, y1 = r
        bx0 = int(np.floor(x0 * sx / bs))
        by0 = int(np.floor(y0 * sy / bs))
        bx1 = int(np.ceil(x1 * sx / bs))
        by1 = int(np.ceil(y1 * sy / bs))
        return slice(max(0, by0), min(gy, by1)), slice(max(0, bx0), min(gx, bx1))

    if p.roi:
        m[:] = False
        m[blocks(p.roi)] = True
    for r in p.ignore:
        m[blocks(r)] = False
    return m


def merge_spans(act: np.ndarray) -> list[tuple[int, int]]:
    """Trechos ativos unidos por pausas de até 2 s (laço idêntico ao do protótipo)."""
    spans = []
    i = 0
    n = len(act)
    while i < n:
        if act[i]:
            j = i
            while j + 1 < n and (act[j + 1] or (j + 3 < n and act[j + 2]) or (j + 3 < n and act[j + 3])):
                j += 1
            spans.append((i, j))
            i = j + 1
        else:
            i += 1
    return spans


def merge_spans_gap(act: np.ndarray, gap: int) -> list[tuple[int, int]]:
    if gap == 2:
        return merge_spans(act)
    spans = []
    idx = np.flatnonzero(act)
    if not len(idx):
        return spans
    s = e = int(idx[0])
    for t in idx[1:]:
        t = int(t)
        if t - e - 1 <= gap:
            e = t
        else:
            spans.append((s, e))
            s = e = t
    spans.append((s, e))
    return spans


# --------------------------------------------------------------------------
# Rolagem


def block_motion(A: np.ndarray, B: np.ndarray, changed: np.ndarray, bs: int, max_shift: int,
                 match_max: float = 0.25, gain: float = 0.5, pix_thr: int = 25,
                 min_change: float = 0.15, min_texture: float = 3.0) -> tuple[int, int, int]:
    """Deslocamento vertical por votação dos blocos que mudaram.

    Para cada bloco de B que mudou de fato (``min_change`` dos pixels) e tem textura
    nas duas direções (texto, imagem; não uma borda reta), procura em A, na mesma coluna, o
    deslocamento ``s`` em que o bloco bate (fração de pixels diferentes <= ``match_max``
    e menor que ``gain`` x a do bloco sem deslocar). Os votos se somam por
    deslocamento (com vizinhos de 1 px). Partes paradas da tela (barras do Meet,
    cromo do navegador) não votam, então um painel que rola dentro de uma tela
    maior é detectado mesmo com deslocamento grande.

    Depois confere o vencedor em todos os blocos que mudaram (com ou sem
    textura) e cuja origem cabe na região que mudou: quantos batem com A
    deslocado. Numa rolagem quase todos batem; numa troca de layout ou num
    diálogo que abre, poucos.

    Retorna (deslocamento, votos do vencedor, blocos que batem no deslocamento,
    blocos conferidos). Positivo: o conteúdo subiu (rolou para baixo), ou seja,
    B[y] ~ A[y + s].
    """
    from numpy.lib.stride_tricks import sliding_window_view

    h, w = A.shape
    A = A.astype(np.int16)
    B = B.astype(np.int16)
    votes: dict[int, int] = {}
    rows = np.flatnonzero(changed.any(axis=1))
    top, bottom = (int(rows[0]) * bs, int(rows[-1] + 1) * bs) if len(rows) else (0, h)
    for by, bx in zip(*np.nonzero(changed)):
        y0, x0 = int(by) * bs, int(bx) * bs
        blk = B[y0:y0 + bs, x0:x0 + bs]
        if blk.shape != (bs, bs) or blk.std() < 8:
            continue
        # textura nos dois sentidos: borda reta (moldura de miniatura) casa com qualquer deslocamento
        if min(blk.std(axis=0).mean(), blk.std(axis=1).mean()) < min_texture:
            continue
        m0 = float((np.abs(A[y0:y0 + bs, x0:x0 + bs] - blk) > pix_thr).mean())
        if m0 < min_change:
            continue
        lo = max(0, y0 - max_shift)
        hi = min(h - bs, y0 + max_shift)
        strip = A[lo:hi + bs, x0:x0 + bs]
        win = sliding_window_view(strip, (bs, bs))[:, 0]  # (posições, bs, bs)
        mis = (np.abs(win - blk[None]) > pix_thr).mean(axis=(1, 2))
        k0 = y0 - lo
        mis[k0] = 2.0  # deslocamento zero não vale
        k = int(np.argmin(mis))
        if mis[k] <= match_max and mis[k] < gain * m0:
            sh = lo + k - y0
            votes[sh] = votes.get(sh, 0) + 1
    if not votes:
        return 0, 0, 0, 0
    best_sh, best_v = 0, 0
    for sh in sorted(votes):
        v = votes[sh] + votes.get(sh - 1, 0) + votes.get(sh + 1, 0)
        if v > best_v:
            best_sh, best_v = sh, v
    # conferência: só os blocos cuja origem cabe na região que mudou (a faixa que
    # entrou pela borda é conteúdo novo e não tem com o que casar)
    fit = checked = 0
    for by, bx in zip(*np.nonzero(changed)):
        y0, x0 = int(by) * bs, int(bx) * bs
        ys = y0 + best_sh
        blk = B[y0:y0 + bs, x0:x0 + bs]
        if blk.shape != (bs, bs) or not (max(top, 0) <= ys <= min(bottom, h) - bs):
            continue
        m0 = float((np.abs(A[y0:y0 + bs, x0:x0 + bs] - blk) > pix_thr).mean())
        if m0 < min_change:
            continue
        checked += 1
        m = float((np.abs(A[ys:ys + bs, x0:x0 + bs] - blk) > pix_thr).mean())
        if m <= match_max and m < gain * m0:
            fit += 1
    return best_sh, best_v, fit, checked


def prototype_scroll(A: np.ndarray, B: np.ndarray) -> int:
    """Teste de rolagem do protótipo: deslocamentos de -60 a 60 px, passo 3."""
    A = A.astype(np.int16)
    B = B.astype(np.int16)
    base = np.abs(A - B).mean()
    best = base
    bs_ = 0
    for sh in range(-60, 61, 3):
        if sh == 0:
            continue
        if sh > 0:
            err = np.abs(A[sh:] - B[:-sh]).mean()
        else:
            err = np.abs(A[:sh] - B[-sh:]).mean()
        if err < best:
            best, bs_ = err, sh
    if bs_ != 0 and best < 0.5 * base:
        return bs_
    return 0


# --------------------------------------------------------------------------
# Eventos


def bbox(u: np.ndarray, bs: int) -> list[int]:
    ys, xs = np.where(u)
    return [int(xs.min() * bs), int(ys.min() * bs), int((xs.max() + 1) * bs), int((ys.max() + 1) * bs)]


def boxes_overlap(a: list[int], b: list[int], margin: int = 0) -> bool:
    return not (a[2] + margin <= b[0] or b[2] + margin <= a[0] or a[3] + margin <= b[1] or b[3] + margin <= a[1])


class Analyzer:
    def __init__(self, coarse: Coarse, p: Params, valid: np.ndarray | None = None):
        self.c = coarse
        self.p = p
        self.n = coarse.n
        npair = max(0, self.n - 1)
        gy, gx = coarse.ch.shape[1:] if coarse.ch.ndim == 3 and len(coarse.ch) else (
            coarse.store.h // p.block, coarse.store.w // p.block)
        self.gy, self.gx = gy, gx
        if npair:
            self.dyn = dynamic_mask(coarse.lo, p)
            E = coarse.ch & ~self.dyn
            if valid is not None:
                E &= valid[None]
        else:
            self.dyn = np.zeros((0, gy, gx), dtype=bool)
            E = self.dyn.copy()
        self.E = E
        self.ec = E.sum(axis=(1, 2))
        self.act = self.ec >= p.min_blocks
        self._pair_shift: dict[int, int] = {}
        self._long_dyn: np.ndarray | None = None
        self._reverts: list[tuple[dict, int]] = []  # controles flutuantes descartados e quando voltaram

    # ---- rolagem por segundo
    def pair_shift(self, t: int) -> int:
        """Deslocamento vertical entre os quadros t e t+1 (0 = não é rolagem)."""
        if t in self._pair_shift:
            return self._pair_shift[t]
        p = self.p
        sh = 0
        u = self.E[t]
        if p.ui_filter:  # câmera e destaque de miniatura não votam
            u = u & ~self.tile_halo(t, t, 1)
        if u.sum() >= p.scroll_min_blocks:
            ys = np.flatnonzero(u.any(axis=1))
            if (ys[-1] - ys[0] + 1) * p.block >= p.scroll_min_rows:
                s, v, fit, n = block_motion(self.c.store[t], self.c.store[t + 1], u, p.block,
                                            int(self.c.store.h * p.scroll_max_frac), pix_thr=p.pix_thr)
                if (abs(s) >= p.scroll_min_px and v >= p.scroll_min_blocks
                        and fit >= max(p.scroll_min_blocks, p.scroll_fit * n)):
                    sh = s
        self._pair_shift[t] = sh
        return sh

    # ---- divisão de eventos longos
    def split_span(self, s: int, e: int) -> list[tuple[int, int, str]]:
        """Divide um trecho em subeventos. Rótulos: "rolagem", "mudanca" ou "preambulo".

        Corta quando (a) o movimento passa de rolagem para mudança ou o contrário,
        (b) a mudança escala (um segundo com muitos blocos depois de mudanças
        pequenas, como o hover antes de um clique), ou (c) depois de uma pausa, a
        mudança aparece numa região que não encosta na anterior. Um subevento pequeno
        logo antes de outro maior é "preambulo": o "antes" do maior já mostra o
        resultado dele.
        """
        p = self.p
        if not p.split:
            return [(s, e, "mudanca")]
        segs: list[dict] = []
        cur: dict | None = None
        last = None
        for t in range(s, e + 1):
            if not self.act[t]:
                continue
            lab = "rolagem" if (p.scroll and self.pair_shift(t) != 0) else "mudanca"
            ec = int(self.ec[t])
            box = bbox(self.E[t], p.block)
            if cur is not None:
                gap = t - last - 1
                cut = lab != cur["lab"]
                cut |= gap > 0 and not boxes_overlap(cur["box"], box)
                cut |= (lab == "mudanca" and ec >= p.split_major_blocks
                        and ec >= p.split_ratio * cur["max"])
                if cut:
                    segs.append(cur)
                    cur = None
            if cur is None:
                cur = dict(s=t, e=t, lab=lab, box=box, max=ec)
            else:
                cur["e"] = t
                cur["max"] = max(cur["max"], ec)
                b0 = cur["box"]
                cur["box"] = [min(b0[0], box[0]), min(b0[1], box[1]), max(b0[2], box[2]), max(b0[3], box[3])]
            last = t
        if cur is not None:
            segs.append(cur)
        out = []
        for i, sg in enumerate(segs):
            lab = sg["lab"]
            if (lab == "mudanca" and i + 1 < len(segs) and sg["max"] < p.split_major_blocks
                    and (segs[i + 1]["lab"] == "rolagem" or segs[i + 1]["max"] >= p.split_major_blocks)):
                lab = "preambulo"
            out.append((sg["s"], sg["e"], lab))
        return out

    def events(self) -> list[dict]:
        p = self.p
        bs = p.block
        n = self.n
        gy, gx = self.gy, self.gx
        ev = []
        spans = merge_spans_gap(self.act, p.max_gap)
        for s0, e0 in spans:
            parts = self.split_span(s0, e0)
            for k, (s, e, lab) in enumerate(parts):
                u = self.E[s:e + 1].any(axis=0)
                if not u.any():
                    continue
                box = bbox(u, bs)
                before = s
                after = min(e + p.settle, n - 1)
                if k + 1 < len(parts):
                    after = min(after, parts[k + 1][0])
                x0, y0, x1, y1 = box
                fb = self.c.store[before].astype(np.int16)
                fa = self.c.store[after].astype(np.int16)
                diffpix = float((np.abs(fa[y0:y1, x0:x1] - fb[y0:y1, x0:x1]) > p.pix_thr).mean())
                area = float(u.sum() / (gy * gx))
                typ = "page" if area > p.page_area else "local"
                pers = bool(diffpix > p.persist_frac)
                scroll = 0
                if p.scroll:
                    shifts = [self.pair_shift(t) for t in range(s, e + 1) if self.act[t]]
                    if shifts and all(x != 0 for x in shifts):
                        scroll = int(sum(shifts))
                elif pers and (y1 - y0) >= 90:
                    scroll = prototype_scroll(fb[y0:y1, x0:x1], fa[y0:y1, x0:x1])
                d = dict(start=s, end=e, dur=e - s + 1, before=before, after=after, box=box,
                         area=round(area, 3), type=typ, persistent=pers, scroll_px=scroll,
                         changed_frac=round(diffpix, 3))
                if len(parts) > 1:
                    d["span"] = [s0, e0]
                    d["fine_from"] = parts[k - 1][1] + 1 if k else None
                if lab == "preambulo":
                    d["ui"] = "preambulo"
                if p.scroll and scroll:
                    d["type"] = "scroll"
                ev.append(d)
        if p.ui_filter:
            self._reverts = []
            for d in ev:
                if d.get("ui"):
                    continue
                why = self.ui_reason(d)
                if why:
                    d["ui"] = why
        return ev

    # ---- regiões de câmera
    def tile_halo(self, s: int, e: int, grow: int) -> np.ndarray:
        """Blocos de vídeo (ruído de longo prazo) entre s-2 e e+2, ampliados em ``grow`` blocos (-1: só o interior)."""
        p = self.p
        if self._long_dyn is None:
            self._long_dyn = dynamic_mask(self.c.lo, p, p.ui_tile_window, p.ui_tile_rate)
        halo = self._long_dyn[max(0, s - 2):e + 3].any(axis=0)
        if grow < 0:  # interior: blocos cujos 4 vizinhos também são vídeo (compartilhamento de tela, jogo)
            core = halo.copy()
            core[0, :] = core[-1, :] = False
            core[:, 0] = core[:, -1] = False
            core[1:-1, 1:-1] &= halo[:-2, 1:-1] & halo[2:, 1:-1] & halo[1:-1, :-2] & halo[1:-1, 2:]
            return core
        for _ in range(grow):
            h2 = halo.copy()
            h2[1:, :] |= halo[:-1, :]
            h2[:-1, :] |= halo[1:, :]
            h2[:, 1:] |= halo[:, :-1]
            h2[:, :-1] |= halo[:, 1:]
            halo = h2
        return halo

    # ---- filtro de interface
    def ui_reason(self, d: dict) -> str | None:
        p = self.p
        if not d["persistent"] or d.get("type") == "scroll":
            return None
        s, e = d["start"], d["end"]
        u = self.E[s:e + 1].any(axis=0)
        area = d["area"]
        # destaque de miniatura / borda de vídeo: todos os blocos colados a uma região de câmera
        # (ruído de longo prazo; conteúdo em uso, como um formulário, fica dinâmico só por pouco tempo)
        if area <= p.ui_halo_max_area:
            halo = self.tile_halo(s, e, p.ui_halo)
            core = self.tile_halo(s, e, -1)  # interior da região de vídeo
            if halo.any() and not (u & ~halo).any() and not (u & core).any():
                return "borda_de_video"
        if area > p.ui_revert_max_area:
            return None
        # o evento que fecha um controle flutuante já descartado (a região volta ao "antes" dele)
        for c, t_rev in self._reverts:
            if (c["end"] < s < t_rev and boxes_overlap(c["box"], d["box"])
                    and self._same(c["box"], c["before"], d["after"])
                    and self._same(d["box"], c["before"], d["after"], skip=self.tile_halo(s, e, 0))):
                return "volta_ao_antes"
        # controle flutuante: a região volta ao estado de antes em poucos segundos
        for t in range(d["after"] + 1, min(self.n, d["after"] + 1 + p.ui_revert_s)):
            if self._same(d["box"], d["before"], t):
                self._reverts.append((d, t))
                return "volta_ao_antes"
        return None

    def _same(self, box: list[int], t0: int, t1: int, skip: np.ndarray | None = None) -> bool:
        """A região ``box`` é igual nos quadros t0 e t1 (ignorando os blocos ``skip``, como câmeras)."""
        x0, y0, x1, y1 = box
        diff = np.abs(self.c.store[t0].astype(np.int16) - self.c.store[t1].astype(np.int16)) > self.p.pix_thr
        keep = np.ones(diff.shape, dtype=bool)
        if skip is not None:
            bs = self.p.block
            keep[: skip.shape[0] * bs, : skip.shape[1] * bs] = ~np.repeat(np.repeat(skip, bs, 0), bs, 1)
        k = keep[y0:y1, x0:x1]
        if not k.any():
            return True
        return float(diff[y0:y1, x0:x1][k].mean()) <= self.p.persist_frac


# --------------------------------------------------------------------------
# Passagem fina e imagens


def fine_before(video: Path, ev: dict, w: int, h: int, fps: int, pix_thr: int, frac: float) -> float:
    """Instante logo antes da mudança, a 10 fps numa janela de 4 s (igual ao protótipo)."""
    ss = max(0, ev["start"] - 2)
    if ev.get("fine_from") is not None:  # subevento: não olhar o trecho anterior
        ss = max(ss, ev["fine_from"])
    dur = 4
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", str(ss), "-i", str(video), "-t", str(dur), "-an",
         "-vf", f"fps={fps},scale={w}:{h}:flags=area,format=gray", "-f", "rawvideo", "-"],
        capture_output=True,
    )
    fs = w * h
    a = np.frombuffer(r.stdout, dtype=np.uint8)
    k = len(a) // fs
    if k < 5:
        return float(ev["before"])
    a = a[: k * fs].reshape(k, h, w).astype(np.int16)
    x0, y0, x1, y1 = ev["box"]
    reg = a[:, y0:y1, x0:x1]
    base = reg[0]
    for i in range(1, k):
        if (np.abs(reg[i] - base) > pix_thr).mean() > frac:
            return round(ss + max(i - 1, 0) / fps - 1 / fps, 2) if ss + i / fps > 1 / fps else float(ss)
    return float(ev["before"])


def hms(t: float) -> str:
    s = int(np.floor(t + 0.5))
    return f"{s // 3600:02d}-{s % 3600 // 60:02d}-{s % 60:02d}"


def save_frame(video: Path, t: float, path: Path, quality: int) -> None:
    tmp = path.with_suffix(".tmp.webp")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-ss", str(t), "-i", str(video), "-frames:v", "1",
         "-c:v", "libwebp", "-quality", str(quality), "-y", str(tmp)],
        check=True,
    )
    os.replace(tmp, path)


def clean_output(out: Path) -> None:
    """Apaga só o que o extrator gera (imagens NNN_*.webp e os dois JSON)."""
    mine = {INDEX_NAME, ALL_EVENTS_NAME} | {Path(n).with_suffix(".tmp").name for n in (INDEX_NAME, ALL_EVENTS_NAME)}
    for f in out.iterdir():
        if f.is_file() and ((f.suffix == ".webp" and f.name[:3].isdigit()) or f.name in mine):
            f.unlink()


# --------------------------------------------------------------------------
# Orquestração


@dataclasses.dataclass
class Result:
    events: list[dict]  # todos os eventos detectados
    selected: list[dict]  # os que viram imagem (index.json)
    n_frames: int
    store_bytes: int


def detect(frames: Iterable[np.ndarray], p: Params, h: int, w: int,
           src_w: int | None = None, src_h: int | None = None) -> Result:
    coarse = coarse_pass(frames, p, h, w)
    valid = None
    if p.roi or p.ignore:
        sw, sh_ = src_w or w, src_h or h
        valid = region_mask(h // p.block, w // p.block, w / sw, h / sh_, p)
    an = Analyzer(coarse, p, valid)
    ev = an.events()
    sel = [e for e in ev if e["persistent"] and not e.get("ui")]
    return Result(ev, sel, coarse.n, coarse.store.nbytes())


def run(video: Path, out: Path, p: Params, force: bool = False, log=print) -> Result:
    video = Path(video)
    out = Path(out)
    src_w, src_h, _dur = probe_size(video)
    w, h = analysis_size(src_w, src_h, p)
    # A pasta é a da gravação (contrato D3): transcript.json e visualizador.html
    # podem chegar antes. O index.json, gravado por último, marca a extração feita.
    if (out / INDEX_NAME).exists() and not force:
        raise FileExistsError(f"já extraído, pulando: {out / INDEX_NAME} (use --force para refazer)")
    if out.exists():
        clean_output(out)  # só os arquivos do extrator (sobras de uma execução interrompida)
    out.mkdir(parents=True, exist_ok=True)
    log(f"analisando {video.name} a 1 fps em {w}x{h}")
    res = detect(decode_gray(video, w, h), p, h, w, src_w, src_h)
    sel = res.selected
    log(f"{res.n_frames} s, {len(res.events)} eventos, {len(sel)} com imagem "
        f"(quadros em memória: {res.store_bytes / 1e6:.0f} MB)")
    if p.fine and sel:
        with ThreadPoolExecutor(p.jobs) as ex:
            bt = list(ex.map(lambda e: fine_before(video, e, w, h, p.fine_fps, p.pix_thr, p.persist_frac), sel))
    else:
        bt = [float(e["before"]) for e in sel]
    jobs = []
    for k, (e, t) in enumerate(zip(sel, bt)):
        e["before_t"] = max(0.0, float(t))
        e["after_t"] = float(e["after"])
        e["id"] = k
        num = f"{k + 1:03d}"
        for which in ("before", "after"):
            name = f"{num}_{hms(e[which + '_t'])}_{IMG_SUFFIX[which]}.webp"
            e[which + "_img"] = name
            jobs.append((e[which + "_t"], out / name))
    with ThreadPoolExecutor(p.jobs) as ex:
        list(ex.map(lambda j: save_frame(video, j[0], j[1], p.webp_quality), jobs))
    meta_size = {"analysis": [w, h], "video": [src_w, src_h]}
    write_json(out / ALL_EVENTS_NAME, {"video": video.name, "size": meta_size,
                                       "params": params_dict(p), "events": res.events})
    write_json(out / INDEX_NAME, sel)  # por último: marca de concluído
    log(f"{len(jobs)} imagens em {out}")
    return res


def params_dict(p: Params) -> dict:
    d = dataclasses.asdict(p)
    d["ignore"] = [list(r) for r in p.ignore]
    d["roi"] = list(p.roi) if p.roi else None
    return d


def write_json(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# CLI


def parse_rect(s: str) -> tuple[int, int, int, int]:
    try:
        v = tuple(int(x) for x in s.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"retângulo inválido: {s!r} (use x0,y0,x1,y1)")
    if len(v) != 4 or v[0] >= v[2] or v[1] >= v[3]:
        raise argparse.ArgumentTypeError(f"retângulo inválido: {s!r} (use x0,y0,x1,y1, com x0<x1 e y0<y1)")
    return v  # type: ignore[return-value]


def default_out(video: Path) -> Path:
    return video.parent / "frames" / video.stem


def build_parser() -> argparse.ArgumentParser:
    d = Params()
    ap = argparse.ArgumentParser(
        prog="mr-extract",
        description="Imagens de antes e depois de cada mudança da tela numa gravação (determinístico).",
    )
    ap.add_argument("video", type=Path, help="gravação .mkv")
    ap.add_argument("-o", "--out", type=Path, help="pasta de saída (padrão: <pasta do vídeo>/frames/<nome>)")
    ap.add_argument("--force", action="store_true", help="refaz uma gravação já extraída (pasta com index.json)")
    ap.add_argument("--prototipo", action="store_true",
                    help="comportamento exato do protótipo da IND-1215 (sem as melhorias)")
    ap.add_argument("--sem-divisao", dest="split", action="store_false", default=None,
                    help="não divide eventos longos")
    ap.add_argument("--sem-rolagem", dest="scroll", action="store_false", default=None,
                    help="teste de rolagem do protótipo (até 60 px)")
    ap.add_argument("--sem-filtro-interface", dest="ui_filter", action="store_false", default=None,
                    help="mantém mudanças de interface (destaque de miniatura, controles flutuantes)")
    ap.add_argument("--roi", type=parse_rect, help="só analisa este retângulo, em pixels do vídeo: x0,y0,x1,y1")
    ap.add_argument("--ignorar", dest="ignore", type=parse_rect, action="append", default=[],
                    help="ignora este retângulo (pode repetir): x0,y0,x1,y1")
    g = ap.add_argument_group("limites")
    g.add_argument("--largura", dest="width", type=int, default=d.width, help="largura da análise (px)")
    g.add_argument("--bloco", dest="block", type=int, default=d.block, help="lado do bloco (px da análise)")
    g.add_argument("--limite-pixel", dest="pix_thr", type=int, default=d.pix_thr)
    g.add_argument("--limite-ruido", dest="noise_thr", type=int, default=d.noise_thr)
    g.add_argument("--fracao-bloco", dest="block_frac", type=float, default=d.block_frac)
    g.add_argument("--min-blocos", dest="min_blocks", type=int, default=d.min_blocks)
    g.add_argument("--pausa", dest="max_gap", type=int, default=d.max_gap, help="pausa (s) que une dois trechos")
    g.add_argument("--janela-video", dest="dyn_window", type=int, default=d.dyn_window)
    g.add_argument("--taxa-video", dest="dyn_rate", type=float, default=d.dyn_rate)
    g.add_argument("--fracao-persistente", dest="persist_frac", type=float, default=d.persist_frac)
    g.add_argument("--rolagem-min-px", dest="scroll_min_px", type=int, default=d.scroll_min_px,
                   help="deslocamento mínimo de uma rolagem (px da análise)")
    g.add_argument("--rolagem-max", dest="scroll_max_frac", type=float, default=d.scroll_max_frac,
                   help="deslocamento máximo testado (fração da altura)")
    g.add_argument("--rolagem-encaixe", dest="scroll_fit", type=float, default=d.scroll_fit,
                   help="fração dos blocos mudados que precisa bater no deslocamento")
    g.add_argument("--qualidade", dest="webp_quality", type=int, default=d.webp_quality, help="qualidade WebP")
    g.add_argument("-j", "--jobs", type=int, default=d.jobs, help="ffmpeg em paralelo")
    return ap


def params_from_args(a: argparse.Namespace) -> Params:
    kw = dict(width=a.width, block=a.block, pix_thr=a.pix_thr, noise_thr=a.noise_thr,
              block_frac=a.block_frac, min_blocks=a.min_blocks, max_gap=a.max_gap,
              dyn_window=a.dyn_window, dyn_rate=a.dyn_rate, persist_frac=a.persist_frac,
              scroll_min_px=a.scroll_min_px, scroll_max_frac=a.scroll_max_frac, scroll_fit=a.scroll_fit,
              webp_quality=a.webp_quality, jobs=max(1, a.jobs),
              roi=a.roi, ignore=tuple(a.ignore))
    p = Params.prototype(**kw) if a.prototipo else Params(**kw)
    for f in ("split", "scroll", "ui_filter"):
        v = getattr(a, f)
        if v is not None:
            setattr(p, f, v)
    if p.dyn_window % 2 == 0:
        p.dyn_window += 1
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    if np is None:
        print("mr-extract: precisa do numpy (sudo apt install python3-numpy, ou pip install numpy)",
              file=sys.stderr)
        return 2
    if not a.video.is_file():
        print(f"mr-extract: vídeo não encontrado: {a.video}", file=sys.stderr)
        return 2
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("mr-extract: ffmpeg/ffprobe não encontrados no PATH", file=sys.stderr)
        return 2
    p = params_from_args(a)
    out = a.out or default_out(a.video)
    try:
        run(a.video, out, p, force=a.force, log=lambda m: print(f"mr-extract: {m}", file=sys.stderr))
    except FileExistsError as e:
        print(f"mr-extract: {e}", file=sys.stderr)
        return 0
    except (RuntimeError, subprocess.CalledProcessError) as e:
        print(f"mr-extract: falhou: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
