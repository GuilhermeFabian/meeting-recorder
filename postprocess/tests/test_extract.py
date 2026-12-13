"""Testes do extrator de imagens (IND-1218).

Sem gravações reais (são reuniões com clientes e não entram no repositório):
uma cena sintética feita com numpy vira um vídeo curto pelo ffmpeg. Ela tem
uma página com "texto", uma câmera com ruído, um hover seguido de um clique que
abre um diálogo, uma rolagem de 80 px (fora do alcance do protótipo), um
controle flutuante que aparece e some, e uma troca de página.

A paridade com o protótipo da IND-1215 é medida contra uma cópia literal do
``events.py`` dele (``prototype_events`` abaixo). A comparação com as duas
gravações de referência fica em ``tests/compare_reference.py``.
"""

import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from mr_postprocess import extract as X

VW, VH, VFPS, SECONDS = 960, 600, 2, 40
AW, AH = 480, 300  # análise: largura 480, altura proporcional

PANEL = (40, 80, 640, 560)  # x0, y0, x1, y1 no vídeo
CAMERA = (740, 360, 940, 560)
HOVER = (100, 120, 220, 160)
DIALOG = (300, 200, 620, 440)
CONTROL = (300, 520, 420, 560)
SCROLL_VIDEO_PX = 160  # = 80 px na análise

T_HOVER, T_DIALOG, T_CLOSE, T_SCROLL, T_CONTROL, T_CONTROL_OFF, T_PAGE = 9, 10, 14, 20, 25, 29, 34


# --------------------------------------------------------------------------
# Cena sintética


def text_page(rng, h, w, bg=240, ink=(30, 90)):
    img = np.full((h, w), bg, np.uint8)
    for y in range(10, h - 20, 22):
        x = 20
        while x < w - 80:
            wl = int(rng.integers(12, 70))
            img[y:y + 10, x:x + wl] = int(rng.integers(*ink))
            x += wl + int(rng.integers(8, 16))
    return img


def frame_at(sec, sub, rng, pages):
    page, dark = pages
    f = np.full((VH, VW), 20, np.uint8)
    f[0:60, :] = 50
    f[20:34, 40:300] = 160  # barra de título fixa
    x0, y0, x1, y1 = PANEL
    if sec >= T_PAGE:
        f[60:, :700] = dark[: VH - 60, :700]
    else:
        off = SCROLL_VIDEO_PX if sec >= T_SCROLL else 0
        f[y0:y1, x0:x1] = page[off:off + (y1 - y0), : x1 - x0]
        if T_HOVER <= sec < T_CLOSE:
            hx0, hy0, hx1, hy1 = HOVER
            f[hy0:hy1, hx0:hx1] = 180
        if T_DIALOG <= sec < T_CLOSE:
            dx0, dy0, dx1, dy1 = DIALOG
            f[dy0:dy1, dx0:dx1] = 255
            f[dy0:dy0 + 4, dx0:dx1] = 40
            f[dy0 + 20:dy1 - 20, dx0 + 20:dx1 - 20] = text_page(np.random.default_rng(7), dy1 - dy0 - 40, dx1 - dx0 - 40)
        if T_CONTROL <= sec < T_CONTROL_OFF:
            cx0, cy0, cx1, cy1 = CONTROL
            f[cy0:cy1, cx0:cx1] = 60
    # câmera: gradiente com ruído em todo quadro e uma "cabeça" que se mexe
    cx0, cy0, cx1, cy1 = CAMERA
    cam = np.linspace(80, 160, cx1 - cx0)[None, :].repeat(cy1 - cy0, 0)
    cam = cam + rng.integers(-12, 13, cam.shape)
    yy, xx = np.mgrid[0:cy1 - cy0, 0:cx1 - cx0]
    hx = 100 + 25 * np.sin(sec * 0.9 + sub)
    cam[(yy - 90) ** 2 + (xx - hx) ** 2 < 45 ** 2] = 30
    f[cy0:cy1, cx0:cx1] = np.clip(cam, 0, 255).astype(np.uint8)
    return f


_VIDEO = None


def synthetic_video() -> Path:
    global _VIDEO
    if _VIDEO is not None:
        return _VIDEO
    tmp = Path(tempfile.mkdtemp(prefix="mr-extract-test-"))
    video = tmp / "Chrome_2026-01-02_03-04-05.mkv"
    rng = np.random.default_rng(1)
    pages = (text_page(np.random.default_rng(2), 900, VW),
             text_page(np.random.default_rng(3), VH, VW, bg=35, ink=(150, 220)))
    enc = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "gray",
         "-s", f"{VW}x{VH}", "-r", str(VFPS), "-i", "-", "-c:v", "libx264", "-preset", "ultrafast",
         "-crf", "12", "-pix_fmt", "yuv420p", str(video)],
        stdin=subprocess.PIPE,
    )
    for sec in range(SECONDS):
        for sub in range(VFPS):
            enc.stdin.write(frame_at(sec, sub, rng, pages).tobytes())
    enc.stdin.close()
    assert enc.wait() == 0
    _VIDEO = video
    return video


_GRAY = None


def gray_frames():
    global _GRAY
    if _GRAY is None:
        _GRAY = np.stack(list(X.decode_gray(synthetic_video(), AW, AH)))
    return _GRAY


# --------------------------------------------------------------------------
# Cópia literal do events.py do protótipo (IND-1215), sobre um array em memória


def prototype_events(a):
    W, H, bs = 480, 300, 30
    n = len(a); gy, gx = H // bs, W // bs
    ai = a.astype(np.int16)
    d = np.abs(ai[1:] - ai[:-1]) > 25
    cb = d.reshape(n - 1, gy, bs, gx, bs).mean(axis=(2, 4))
    ch = cb > 0.04
    lo = (np.abs(ai[1:] - ai[:-1]) > 5).reshape(n - 1, gy, bs, gx, bs).mean(axis=(2, 4)) > 0.04
    k = 31; cs = np.cumsum(np.pad(lo.astype(np.float32), ((k // 2 + 1, k // 2), (0, 0), (0, 0))), axis=0)
    rate = (cs[k:] - cs[:-k]) / k
    dyn = rate >= 0.4
    dd = dyn.copy()
    dd[:, 1:, :] |= dyn[:, :-1, :]; dd[:, :-1, :] |= dyn[:, 1:, :]; dd[:, :, 1:] |= dyn[:, :, :-1]; dd[:, :, :-1] |= dyn[:, :, 1:]
    dyn = dd
    E = ch & ~dyn
    ec = E.sum(axis=(1, 2))
    act = ec >= 2
    spans = []; i = 0
    while i < len(act):
        if act[i]:
            j = i
            while j + 1 < len(act) and (act[j + 1] or (j + 3 < len(act) and act[j + 2]) or (j + 3 < len(act) and act[j + 3])):
                j += 1
            spans.append((i, j)); i = j + 1
        else:
            i += 1
    ev = []
    for s, e in spans:
        u = E[s:e + 1].any(axis=0)
        ys, xs = np.where(u)
        box = [int(xs.min() * bs), int(ys.min() * bs), int((xs.max() + 1) * bs), int((ys.max() + 1) * bs)]
        before = s; after = min(e + 2, n - 1)
        x0, y0, x1, y1 = box
        diffpix = (np.abs(ai[after, y0:y1, x0:x1] - ai[before, y0:y1, x0:x1]) > 25).mean()
        area = u.sum() / (gy * gx)
        typ = 'page' if area > 0.5 else 'local'
        pers = bool(diffpix > 0.01)
        scroll = 0
        if pers and (y1 - y0) >= 90:
            A = ai[before, y0:y1, x0:x1]; B = ai[after, y0:y1, x0:x1]
            base = np.abs(A - B).mean(); best = base; bs_ = 0
            for sh in range(-60, 61, 3):
                if sh == 0: continue
                if sh > 0: err = np.abs(A[sh:] - B[:-sh]).mean()
                else: err = np.abs(A[:sh] - B[-sh:]).mean()
                if err < best: best, bs_ = err, sh
            if bs_ != 0 and best < 0.5 * base: scroll = bs_
        ev.append(dict(start=s, end=e, dur=e - s + 1, before=before, after=after, box=box, area=round(float(area), 3),
                       type=typ, persistent=pers, scroll_px=scroll, changed_frac=round(float(diffpix), 3)))
    return ev


# --------------------------------------------------------------------------
# Unidades


def test_merge_spans_matches_prototype_loop():
    rng = np.random.default_rng(0)
    for _ in range(300):
        act = rng.random(int(rng.integers(1, 60))) < rng.random()
        spans = []; i = 0
        while i < len(act):
            if act[i]:
                j = i
                while j + 1 < len(act) and (act[j + 1] or (j + 3 < len(act) and act[j + 2]) or (j + 3 < len(act) and act[j + 3])):
                    j += 1
                spans.append((i, j)); i = j + 1
            else:
                i += 1
        assert X.merge_spans(act) == spans


def test_block_motion_finds_scroll_inside_static_screen():
    rng = np.random.default_rng(5)
    page = text_page(rng, 700, 300)
    for shift in (8, 52, 120):
        A = np.full((300, 480), 20, np.uint8); B = A.copy()
        A[30:270, 60:360] = page[0:240]
        B[30:270, 60:360] = page[shift:shift + 240]
        changed = np.zeros((10, 16), bool); changed[1:9, 2:12] = True
        s, votes, fit, checked = X.block_motion(A, B, changed, 30, 180)
        assert abs(s - shift) <= 1, (shift, s)
        assert votes >= 3 and fit >= 0.6 * checked, (shift, votes, fit, checked)


def test_block_motion_ignores_moving_straight_edge():
    # moldura de miniatura que muda de lugar: borda reta casa com qualquer deslocamento
    A = np.full((300, 480), 30, np.uint8); B = A.copy()
    A[60:63, 30:450] = 200; A[240:243, 30:450] = 200
    B[64:67, 30:450] = 200; B[244:247, 30:450] = 200
    changed = np.zeros((10, 16), bool); changed[2, 1:15] = True; changed[8, 1:15] = True
    s, votes, fit, checked = X.block_motion(A, B, changed, 30, 180)
    assert votes == 0 and fit == 0


def test_hms_rounds_to_nearest_second():
    assert X.hms(0) == "00-00-00"
    assert X.hms(59.5) == "00-01-00"
    assert X.hms(3661.4) == "01-01-01"


def test_parse_rect_rejects_bad_rectangles():
    assert X.parse_rect("1,2,30,40") == (1, 2, 30, 40)
    for bad in ("1,2,3", "10,0,5,5", "a,b,c,d"):
        try:
            X.parse_rect(bad)
        except Exception:
            continue
        raise AssertionError(bad)


# --------------------------------------------------------------------------
# Vídeo sintético


def _detect(p):
    a = gray_frames()
    return X.detect(iter(a), p, AH, AW, VW, VH)


def test_prototype_mode_is_identical_to_the_prototype():
    a = gray_frames()
    assert a.shape == (SECONDS, AH, AW)
    ref = prototype_events(a)
    got = _detect(X.Params.prototype()).events
    assert got == ref
    assert any(e["persistent"] for e in ref)


def _by_time(events, t, tol=1):
    return [e for e in events if e["start"] - tol <= t - 1 <= e["end"] + tol]


def test_improved_events_on_synthetic_video():
    res = _detect(X.Params())
    ev, sel = res.events, res.selected
    # câmera: nenhum evento dentro dela
    cx0, cy0, cx1, cy1 = (v // 2 for v in CAMERA)
    for e in ev:
        x0, y0, x1, y1 = e["box"]
        assert not (x0 >= cx0 - 30 and x1 <= cx1 + 30 and y0 >= cy0 - 30 and y1 <= cy1 + 30), e
    # (1) hover + clique: o hover vira preâmbulo, o clique tem o próprio "antes"
    hover = [e for e in ev if e.get("ui") == "preambulo"]
    assert [e["start"] for e in hover] == [T_HOVER - 1]
    click = [e for e in sel if e["start"] == T_DIALOG - 1]
    assert len(click) == 1 and click[0]["before"] == T_DIALOG - 1
    # (2) rolagem de 80 px (o protótipo só testava até 60)
    scroll = [e for e in sel if e["type"] == "scroll"]
    assert len(scroll) == 1 and abs(scroll[0]["scroll_px"] - SCROLL_VIDEO_PX // 2) <= 2, scroll
    assert scroll[0]["start"] == T_SCROLL - 1
    # (3) controle flutuante que aparece e some: os dois lados saem do index
    ctrl = [e for e in ev if e["start"] in (T_CONTROL - 1, T_CONTROL_OFF - 1)]
    assert len(ctrl) == 2 and all(e.get("ui") == "volta_ao_antes" for e in ctrl), ctrl
    # troca de página
    page = [e for e in sel if e["start"] == T_PAGE - 1]
    assert len(page) == 1 and page[0]["type"] == "page"
    assert [e["start"] for e in sel] == [T_DIALOG - 1, T_CLOSE - 1, T_SCROLL - 1, T_PAGE - 1]


def test_prototype_mode_misses_what_the_improvements_fix():
    ev = [e for e in _detect(X.Params.prototype()).events if e["persistent"]]
    joined = [e for e in ev if e["start"] == T_HOVER - 1]
    assert joined and joined[0]["end"] >= T_DIALOG - 1  # hover e clique num evento só
    scroll = [e for e in ev if e["start"] == T_SCROLL - 1]
    # 80 px passa do alcance de 60: o protótipo não acha a rolagem (no máximo um
    # deslocamento pequeno e errado, e o evento sai como troca de página)
    assert scroll and scroll[0]["type"] != "scroll" and abs(scroll[0]["scroll_px"]) < 20, scroll
    assert any(e["start"] == T_CONTROL - 1 for e in ev)  # controle flutuante vira imagem


def test_cli_writes_images_and_index():
    video = synthetic_video()
    out = Path(tempfile.mkdtemp(prefix="mr-extract-out-")) / "frames" / video.stem
    assert X.main([str(video), "-o", str(out), "-j", "2"]) == 0
    idx = json.loads((out / "index.json").read_text())
    assert len(idx) == 4
    for k, e in enumerate(idx):
        assert e["id"] == k
        for which, suf in (("before", "antes"), ("after", "depois")):
            name = e[which + "_img"]
            assert name == f"{k + 1:03d}_{X.hms(e[which + '_t'])}_{suf}.webp", name
            assert (out / name).read_bytes()[8:12] == b"WEBP"
        assert e["before_t"] <= e["after_t"]
        for key in ("start", "end", "dur", "before", "after", "box", "area", "type", "persistent",
                    "scroll_px", "changed_frac"):
            assert key in e
    webps = sorted(p.name for p in out.glob("*.webp"))
    assert len(webps) == 8
    allj = json.loads((out / "events_all.json").read_text())
    assert allj["video"] == video.name
    assert allj["size"] == {"analysis": [AW, AH], "video": [VW, VH]}
    assert len(allj["events"]) >= len(idx)
    # a passagem fina acha o instante logo antes do clique (o diálogo abre em 10 s)
    click = idx[0]
    assert T_DIALOG - 1.2 <= click["before_t"] < T_DIALOG, click["before_t"]


def test_cli_shares_the_folder_skips_when_done_and_force_redoes():
    video = synthetic_video()
    out = Path(tempfile.mkdtemp(prefix="mr-extract-out-"))
    # contrato D3: a transcrição pode chegar antes, na mesma pasta
    (out / "transcript.json").write_text("{}")
    (out / "099_00-00-00_antes.webp").write_bytes(b"sobra")  # de uma execução interrompida
    assert X.main([str(video), "-o", str(out)]) == 0
    assert (out / "transcript.json").read_text() == "{}"
    assert not (out / "099_00-00-00_antes.webp").exists()
    first = (out / "index.json").read_bytes()
    # já extraído: pula sem tocar em nada
    (out / "visualizador.html").write_text("<p>")
    assert X.main([str(video), "-o", str(out), "--sem-filtro-interface"]) == 0
    assert (out / "index.json").read_bytes() == first
    # --force refaz e mantém os arquivos das outras etapas
    assert X.main([str(video), "-o", str(out), "--force", "--sem-filtro-interface"]) == 0
    assert (out / "transcript.json").read_text() == "{}" and (out / "visualizador.html").exists()
    idx = json.loads((out / "index.json").read_text())
    assert any(e["start"] == T_CONTROL - 1 for e in idx)  # sem o filtro, o controle volta


def test_ignore_region_removes_events_there():
    p = X.Params(ignore=(PANEL,))
    sel = _detect(p).selected
    assert [e["start"] for e in sel] == [T_PAGE - 1]


def test_cli_missing_video_exits_2():
    assert X.main(["/nao/existe.mkv"]) == 2
