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
