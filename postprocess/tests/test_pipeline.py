"""Testes do mr-postprocess (IND-1250): ordem das etapas, códigos de saída e
uma execução de ponta a ponta pelo postprocess/bin, num vídeo sintético."""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from mr_postprocess import pipeline as P

HERE = Path(__file__).resolve().parent
BIN = HERE.parent / "bin" / "mr-postprocess"


def _video(tmp: Path, name="Chrome_2026-12-14_10-00-00.mkv") -> Path:
    v = tmp / name
    v.write_bytes(b"x")
    return v


class FakeRun:
    """Registra as etapas; ``codes`` dá o código por módulo; o extrator cria o index."""

    def __init__(self, codes=None, write_index=True):
        self.codes = codes or {}
        self.write_index = write_index
        self.calls = []

    def __call__(self, argv):
        mod = argv[2].rsplit(".", 1)[1]
        self.calls.append((mod, list(argv[3:])))
        if mod == "extract" and self.write_index:
            out = Path(argv[3]).parent / "frames" / Path(argv[3]).stem
            out.mkdir(parents=True, exist_ok=True)
            (out / "index.json").write_text("[]")
        return self.codes.get(mod, 0)


def test_runs_the_three_steps_in_order_with_the_same_frames_folder():
    with tempfile.TemporaryDirectory() as d:
        v = _video(Path(d))
        run = FakeRun()
        assert P.postprocess(v, run=run, log=lambda m: None) == 0
        frames = Path(d) / "frames"
        assert run.calls == [
            ("transcribe", ["--frames-dir", str(frames), str(v)]),
            ("extract", [str(v)]),
            ("view", ["--nao-abrir", str(frames / v.stem)]),
        ]


def test_steps_use_this_interpreter_and_package():
    with tempfile.TemporaryDirectory() as d:
        transcribe, extract, _ = P.steps(_video(Path(d)))
        assert transcribe[:3] == [sys.executable, "-m", "mr_postprocess.transcribe"]
        assert extract[:3] == [sys.executable, "-m", "mr_postprocess.extract"]


def test_a_failed_step_does_not_stop_the_others_and_the_first_failure_wins():
    with tempfile.TemporaryDirectory() as d:
        v = _video(Path(d))
        run = FakeRun(codes={"transcribe": 3, "view": 1})  # sem chave do Deepgram
        logs = []
        assert P.postprocess(v, run=run, log=logs.append) == 3
        assert [c[0] for c in run.calls] == ["transcribe", "extract", "view"]
        assert "mr-transcribe saiu com 3" in logs and "mr-view saiu com 1" in logs


def test_no_viewer_without_the_extraction_index():
    with tempfile.TemporaryDirectory() as d:
        v = _video(Path(d))
        run = FakeRun(codes={"extract": 2}, write_index=False)  # sem numpy
        assert P.postprocess(v, run=run, log=lambda m: None) == 2
        assert [c[0] for c in run.calls] == ["transcribe", "extract"]


def test_a_step_that_cannot_start_counts_as_127():
    assert P._run(["/nonexistent/mr-step"]) == 127


def test_usage_errors():
    assert P.main([]) == P.EXIT_USAGE
    assert P.main(["a.mkv", "b.mkv"]) == P.EXIT_USAGE
    assert P.main(["/nonexistent/x.mkv"]) == P.EXIT_USAGE
    assert P.main(["--help"]) == 0


def test_end_to_end_through_the_checkout_wrapper():
    """Vídeo sintético curto (uma troca de tela), sem chave do Deepgram.

    A transcrição é pulada (gravação curta) ou sai com 3 (sem chave), nunca
    envia nada; as imagens e o visualizador saem do mesmo comando.
    """
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("  (sem ffmpeg: pulado)")
        return
    if importlib.util.find_spec("numpy") is None:
        print("  (sem numpy: pulado)")
        return
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        v = tmp / "Chrome_2026-12-14_10-00-00.mkv"
        subprocess.run(
            ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=white:s=640x400:d=4:r=5",
             "-f", "lavfi", "-i", "color=c=0x202020:s=640x400:d=4:r=5",
             "-filter_complex", "[0][1]concat=n=2:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             str(v)], check=True)
        home = tmp / "home"
        home.mkdir()
        env = {k: val for k, val in os.environ.items() if k != "DEEPGRAM_API_KEY"}
        env.update(HOME=str(home), MR_PYTHON=sys.executable)
        p = subprocess.run([str(BIN), str(v)], env=env, capture_output=True, text=True, timeout=120)
        assert p.returncode in (0, 3), (p.returncode, p.stderr)
        frames = tmp / "frames" / v.stem
        assert json.loads((frames / "index.json").read_text()) is not None, p.stderr
        assert (frames / "visualizador.html").is_file(), p.stderr
        assert "mr-postprocess: fim" in p.stderr
        assert not v.with_suffix(".json").exists()  # nada foi ao Deepgram
