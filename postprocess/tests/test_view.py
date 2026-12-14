"""Testes do visualizador (IND-1219), com dados sintéticos.

As gravações reais são reuniões com clientes e não entram no repositório; a
validação nas duas gravações de referência está no PR.
"""

import json
import re
import tempfile
from pathlib import Path

from mr_postprocess import view

RESPONSE = {
    "metadata": {"duration": 60.0},
    "results": {
        "channels": [{"alternatives": [{
            "transcript": "x",
            "words": [
                {"word": "olá", "start": 1.0, "end": 1.4, "speaker": 0, "punctuated_word": "Olá."},
                {"word": "oi", "start": 12.0, "end": 12.3, "speaker": 1, "punctuated_word": "Oi,"},
                {"word": "tudo", "start": 12.4, "end": 12.8, "speaker": 1, "punctuated_word": "tudo?"},
                {"word": "veja", "start": 31.0, "end": 31.5, "speaker": 0, "punctuated_word": "Veja</script>"},
            ],
            "paragraphs": {"paragraphs": [
                {"speaker": 0, "sentences": [{"text": "Olá.", "start": 1.0, "end": 1.4}]},
                {"speaker": 1, "sentences": [{"text": "Oi, tudo?", "start": 12.0, "end": 12.8}]},
                {"speaker": 0, "sentences": [{"text": "Veja</script> isto.", "start": 31.0, "end": 31.5}]},
            ]},
        }]}],
        "utterances": [
            {"start": 1.0, "end": 1.4, "speaker": 0, "transcript": "Olá."},
            {"start": 12.0, "end": 12.8, "speaker": 1, "transcript": "Oi, tudo?"},
            {"start": 31.0, "end": 31.5, "speaker": 0, "transcript": "Veja</script> isto."},
        ],
    },
}

# Formato do protótipo: nomes de imagem antigos no index.json, arquivos renomeados.
INDEX = [
    {"id": 0, "before_t": 5.0, "after_t": 7.0, "box": [0, 30, 480, 300], "type": "page",
     "scroll_px": 0, "before_img": "frames/e000_before.webp", "after_img": "frames/e000_after.webp"},
    {"id": 1, "before_t": 20.0, "after_t": 22.0, "box": [240, 150, 480, 300], "type": "local",
     "scroll_px": 12, "before_img": "frames/e001_before.webp", "after_img": "frames/e001_after.webp"},
    {"id": 2, "before_t": 40.0, "after_t": 41.0, "box": [0, 0, 960, 600], "type": "local",
     "scroll_px": 0, "before_img": "003_00-00-40_antes.webp", "after_img": "003_00-00-41_depois.webp"},
]


def make_recording(tmp: Path, transcript=True, video=True, index=INDEX) -> Path:
    """<tmp>/NOME.mkv, <tmp>/NOME.json, <tmp>/frames/NOME/{index.json, imagens}."""
    name = "Chrome_2026-01-01_10-00-00"
    folder = tmp / "frames" / name
    folder.mkdir(parents=True)
    (folder / "index.json").write_text(json.dumps(index))
    for f in ("001_00-00-05_antes.webp", "001_00-00-07_depois.webp", "002_00-00-20_antes.webp",
              "002_00-00-22_depois.webp", "003_00-00-40_antes.webp", "003_00-00-41_depois.webp"):
        (folder / f).write_bytes(b"RIFF")
    if transcript:
        (tmp / f"{name}.json").write_text(json.dumps(RESPONSE))
    if video:
        (tmp / f"{name}.mkv").write_bytes(b"")
    return folder


def test_phrases_from_paragraphs_with_speaker():
    p = view.phrases(RESPONSE)
    assert [x["text"] for x in p] == ["Olá.", "Oi, tudo?", "Veja</script> isto."]
    assert [x["spk"] for x in p] == [0, 1, 0]
    assert p[1]["s"] == 12.0 and p[1]["e"] == 12.8


def test_phrases_fallbacks():
    no_para = json.loads(json.dumps(RESPONSE))
    del no_para["results"]["channels"][0]["alternatives"][0]["paragraphs"]
    assert [x["text"] for x in view.phrases(no_para)] == ["Olá.", "Oi, tudo?", "Veja</script> isto."]
    del no_para["results"]["utterances"]
    words = view.phrases(no_para)
    # palavras agrupadas por falante e pausa
    assert [(x["spk"], x["text"]) for x in words] == [(0, "Olá."), (1, "Oi, tudo?"), (0, "Veja</script>")]
    assert view.phrases(None) == [] and view.phrases({}) == []


def test_assign_by_event_interval():
    p = [{"s": s} for s in (1.0, 5.0, 12.0, 20.0, 39.9, 55.0)]
    view.assign(p, [5.0, 20.0, 40.0])
    # antes do 1º evento -> evento 0; [t_k, t_k+1) -> k; depois do último -> último
    assert [x["ev"] for x in p] == [0, 0, 0, 1, 1, 2]
    q = [{"s": 3.0}]
    view.assign(q, [])
    assert q[0]["ev"] == -1


def test_build_data_resolves_images_box_and_files():
    with tempfile.TemporaryDirectory() as d:
        folder = make_recording(Path(d))
        data = view.build_data(folder)
        ev = data["events"]
        assert [e["before"] for e in ev] == ["001_00-00-05_antes.webp", "002_00-00-20_antes.webp",
                                            "003_00-00-40_antes.webp"]
        assert ev[1]["after"] == "002_00-00-22_depois.webp"
        # caixa em fração da análise 480x300 (padrão do protótipo), limitada a [0, 1]
        assert ev[0]["box"] == [0.0, 0.1, 1.0, 1.0]
        assert ev[1]["box"] == [0.5, 0.5, 1.0, 1.0]
        assert ev[2]["box"] == [0.0, 0.0, 1.0, 1.0]
        assert ev[1]["scroll"] == 12 and ev[1]["type"] == "local"
        assert data["video"] == "../../Chrome_2026-01-01_10-00-00.mkv"
        assert data["transcript"] == "Chrome_2026-01-01_10-00-00.json"
        assert data["duration"] == 60.0
        assert [p["ev"] for p in data["phrases"]] == [0, 0, 1]


def test_analysis_size_from_events_all():
    with tempfile.TemporaryDirectory() as d:
        folder = make_recording(Path(d))
        (folder / "events_all.json").write_text(json.dumps({"size": {"analysis": [960, 600]}}))
        ev = view.build_data(folder)["events"]
        assert ev[1]["box"] == [0.25, 0.25, 0.5, 0.5]
        assert ev[2]["box"] == [0.0, 0.0, 1.0, 1.0]


def test_without_transcript_or_video():
    with tempfile.TemporaryDirectory() as d:
        folder = make_recording(Path(d), transcript=False, video=False)
        data = view.build_data(folder)
        assert data["phrases"] == [] and data["transcript"] is None and data["video"] is None
        assert len(data["events"]) == 3


def test_missing_image_is_none():
    with tempfile.TemporaryDirectory() as d:
        idx = INDEX + [{"id": 3, "before_t": 50.0, "after_t": 51.0, "box": None}]
        folder = make_recording(Path(d), index=idx)
        ev = view.build_data(folder)["events"]
        assert ev[3]["before"] is None and ev[3]["after"] is None and ev[3]["box"] is None


def test_render_embeds_data_safely():
    with tempfile.TemporaryDirectory() as d:
        folder = make_recording(Path(d))
        out = view.write(folder, view.build_data(folder))
        assert out == folder / "visualizador.html"
        html = out.read_text()
        assert view.DATA_MARK not in html and "__MR_TITLE__" not in html
        assert "<title>Chrome_2026-01-01_10-00-00 · visualizador</title>" in html
        # "</script>" da fala não fecha o <script> da página
        assert html.count("</script>") == 1
        m = re.search(r"const DATA = (\{.*?\});\n", html)
        data = json.loads(m.group(1))
        assert data["phrases"][2]["text"] == "Veja</script> isto."
        # sem recurso externo: a página abre do disco, sem rede
        assert not re.search(r"""(src|href)=["']https?:""", html)


def test_cli_accepts_video_path_and_reports_missing_index():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        folder = make_recording(tmp)
        assert view.main([str(tmp / "Chrome_2026-01-01_10-00-00.mkv"), "--nao-abrir"]) == 0
        assert (folder / "visualizador.html").is_file()
        assert view.main([str(tmp / "nada"), "--nao-abrir"]) == 2


def test_transcript_json_in_folder_wins():
    with tempfile.TemporaryDirectory() as d:
        folder = make_recording(Path(d))
        resp = json.loads(json.dumps(RESPONSE))
        resp["results"]["channels"][0]["alternatives"][0]["paragraphs"]["paragraphs"][0]["sentences"][0]["text"] = "D3."
        (folder / "transcript.json").write_text(json.dumps(resp))
        data = view.build_data(folder)
        assert data["transcript"] == "transcript.json"
        assert data["phrases"][0]["text"] == "D3."


def test_duration_from_video_without_transcript():
    import shutil
    import subprocess
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        print("  (sem ffmpeg: pulado)")
        return
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        folder = make_recording(tmp, transcript=False, video=False)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x40:d=3",
                        str(tmp / "Chrome_2026-01-01_10-00-00.mkv")], check=True)
        data = view.build_data(folder)
        assert data["phrases"] == [] and 2.5 < data["duration"] < 3.5


def test_page_has_ux_texts_and_accessibility_hooks():
    html = view.TEMPLATE.read_text()
    # textos da seção 10 do documento ux da IND-1224
    for txt in ("Buscar na transcrição  /", "Nada encontrado", "Busca indisponível sem transcrição",
                "Clique ou Z para ampliar", "Tamanho real · Esc volta", "Sem eventos", "Atalhos de teclado",
                "Fechar (Esc)", "▶ Vídeo", "Região", "tela inteira", "sem falas", "com esta tela",
                "Sem transcrição para esta gravação.", "A transcrição não tem falas.",
                "Nenhuma mudança de tela detectada.", "Nenhuma imagem nesta gravação",
                "Imagem não encontrada", "Não consegui abrir o vídeo aqui.", "Para abrir num player:"):
        assert txt in html, txt
    assert 'role="slider"' in html and 'aria-live="polite"' in html
    # a lista rola sozinha (scrollTop), nunca a página
    assert "scrollIntoView" not in html


def _get(url, headers=None):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), b""


def test_server_serves_only_the_recording_with_ranges():
    import threading
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        folder = make_recording(tmp)
        (tmp / "Chrome_2026-01-01_10-00-00.mkv").write_bytes(bytes(range(256)) * 4)
        other = tmp / "frames" / "Outra"
        other.mkdir()
        (other / "001_00-00-01_antes.webp").write_bytes(b"RIFF")
        (tmp / "Outra.mkv").write_bytes(b"x")
        data = view.build_data(folder)
        page = view.write(folder, data)
        srv = view.make_server(folder, page, Path(data["video_abs"]))
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            assert srv.server_address[0] == "127.0.0.1"
            url = srv.page_url
            assert url.endswith("/frames/Chrome_2026-01-01_10-00-00/visualizador.html")
            st, hd, body = _get(url)
            assert st == 200 and b"const DATA = {" in body
            base = url.rsplit("/", 1)[0]
            assert _get(base + "/001_00-00-05_antes.webp")[0] == 200
            # o vídeo pelo mesmo caminho relativo da página, com Range
            vurl = base + "/" + data["video"]
            st, hd, body = _get(vurl, {"Range": "bytes=10-19"})
            assert st == 206 and body == bytes(range(10, 20))
            assert hd["Content-Range"] == "bytes 10-19/1024" and hd["Content-Type"] == "video/x-matroska"
            st, hd, body = _get(vurl, {"Range": "bytes=-4"})
            assert st == 206 and body == bytes(range(252, 256))
            assert _get(vurl, {"Range": "bytes=5000-"})[0] == 416
            assert len(_get(vurl)[2]) == 1024
            # nada além da gravação: outra gravação, o vídeo dela, listagem, ../
            root = url.split("/frames/")[0]
            for path in ("/frames/Outra/001_00-00-01_antes.webp", "/Outra.mkv", "/frames/", "/",
                         "/frames/Chrome_2026-01-01_10-00-00/", "/frames/Chrome_2026-01-01_10-00-00/../../Outra.mkv",
                         "/frames/Chrome_2026-01-01_10-00-00/%2e%2e/%2e%2e/Outra.mkv"):
                assert _get(root + path)[0] == 404, path
        finally:
            srv.shutdown()
            srv.server_close()
