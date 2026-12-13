"""Testes da transcrição (IND-1217/IND-1223), sem rede e sem chave real.

Um servidor HTTP local faz o papel do Deepgram; o vídeo é gerado pelo ffmpeg
(testsrc + seno). A resposta é sintética: as gravações reais são reuniões com
clientes e não entram no repositório.
"""

import io
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mr_postprocess import formats, transcribe

FAKE_KEY = "dg-fake-0123456789abcdef"

RESPONSE = {
    "metadata": {"request_id": "test", "duration": 5.0, "channels": 1},
    "results": {
        "channels": [{"alternatives": [{"transcript": "Olá. Tudo bem? Tudo. E você?", "words": [
            {"word": "olá", "start": 0.5, "end": 0.9, "speaker": 0, "punctuated_word": "Olá."},
        ]}]}],
        "utterances": [
            {"start": 0.559999, "end": 0.9, "speaker": 0, "transcript": "Olá."},
            {"start": 1.2, "end": 1.8, "speaker": 1, "transcript": "Tudo bem?"},
            {"start": 2.0, "end": 2.4, "speaker": 1, "transcript": "Tudo."},
            {"start": 3661.5, "end": 3662.0, "speaker": 0, "transcript": "E você?"},
        ],
    },
}

EXPECTED_SRT = (
    "1\n00:00:00,560 --> 00:00:00,900\nFalante 1: Olá.\n\n"
    "2\n00:00:01,200 --> 00:00:01,800\nFalante 2: Tudo bem?\n\n"
    "3\n00:00:02,000 --> 00:00:02,400\nFalante 2: Tudo.\n\n"
    "4\n01:01:01,500 --> 01:01:02,000\nFalante 1: E você?\n\n"
)
EXPECTED_TXT = (
    "[00:00:00] Falante 1: Olá.\n\n"
    "[00:00:01] Falante 2: Tudo bem? Tudo.\n\n"
    "[01:01:01] Falante 1: E você?\n"
)


# --------------------------------------------------------------------------- apoio

class FakeDeepgram:
    def __init__(self, statuses=(200,)):
        self.statuses = list(statuses)
        self.slow_seconds = 3.0
        self.requests = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                fake.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
                status = fake.statuses.pop(0) if fake.statuses else 200
                if status == "slow":  # responde depois do timeout do cliente
                    threading.Event().wait(fake.slow_seconds)  # time.sleep é anulado por no_sleep()
                    status = 200
                payload = (json.dumps(RESPONSE) if status == 200
                           else json.dumps({"err_msg": f"erro {status}"})).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/listen"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@contextmanager
def workspace(seconds=3, statuses=(200,), key_mode=0o600):
    tmp = Path(tempfile.mkdtemp(prefix="mr-transcribe-test-"))
    fake = FakeDeepgram(statuses)
    try:
        video = tmp / "Chrome_2026-12-13_10-00-00.mkv"
        subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=5:duration={seconds}",
             "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
             "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "libopus", "-shortest", str(video)],
            check=True)
        key = tmp / "deepgram.key"
        key.write_text(FAKE_KEY + "\n")
        os.chmod(key, key_mode)
        cfg = dict(transcribe.DEFAULTS, deepgram_key_file=str(key), deepgram_url=fake.url,
                   min_duration_seconds=1, notify=False, request_timeout_seconds=30)
        yield video, cfg, fake
    finally:
        fake.close()
        shutil.rmtree(tmp, ignore_errors=True)


@contextmanager
def captured_logs():
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    logger = transcribe.log
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield buf
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)


def no_sleep():
    transcribe.time.sleep = lambda s: None


# --------------------------------------------------------------------------- formatos

def test_srt_matches_reference_layout():
    assert formats.to_srt(RESPONSE) == EXPECTED_SRT


def test_txt_merges_consecutive_turns_of_the_same_speaker():
    assert formats.to_txt(RESPONSE) == EXPECTED_TXT


def test_empty_response_gives_empty_files():
    assert formats.to_srt({"results": {"utterances": []}}) == ""
    assert formats.to_txt({"results": {"utterances": []}}) == ""


# --------------------------------------------------------------------------- chave

def test_key_file_must_be_private():
    with workspace(key_mode=0o644) as (video, cfg, fake):
        try:
            transcribe.read_key(cfg["deepgram_key_file"])
        except transcribe.TranscribeError as exc:
            assert exc.code == transcribe.EXIT_NO_KEY
            assert "600" in str(exc)
            assert FAKE_KEY not in str(exc)
        else:
            raise AssertionError("aceitou chave com permissão 644")
        assert transcribe.main([str(video), "--key-file", cfg["deepgram_key_file"],
                                "--min-duration", "1", "--no-notify",
                                "--config", "/nonexistent.json"]) == transcribe.EXIT_NO_KEY
        assert fake.requests == []


def test_missing_key_skips_without_calling_deepgram():
    with workspace() as (video, cfg, fake):
        cfg["deepgram_key_file"] = str(video.parent / "nao-existe.key")
        try:
            transcribe.transcribe(video, cfg)
        except transcribe.TranscribeError as exc:
            assert exc.code == transcribe.EXIT_NO_KEY
        else:
            raise AssertionError("seguiu sem chave")
        assert fake.requests == []
        assert not video.with_suffix(".json").exists()


# --------------------------------------------------------------------------- fluxo

def test_transcribes_video_and_writes_json_txt_srt():
    with workspace() as (video, cfg, fake), captured_logs() as logs:
        assert transcribe.transcribe(video, cfg) == "done"

        assert len(fake.requests) == 1
        req = fake.requests[0]
        params = urllib.parse.parse_qs(urllib.parse.urlparse(req["path"]).query)
        assert params["model"] == ["nova-3"]
        assert params["language"] == ["pt-BR"]
        for flag in ("diarize", "utterances", "smart_format", "punctuate"):
            assert params[flag] == ["true"], flag
        assert req["headers"]["Authorization"] == f"Token {FAKE_KEY}"
        assert req["headers"]["Content-Type"] == "audio/ogg"
        assert req["body"][:4] == b"OggS", "não mandou o áudio extraído em Ogg/Opus"

        assert json.loads(video.with_suffix(".json").read_bytes()) == RESPONSE
        assert video.with_suffix(".txt").read_text() == EXPECTED_TXT
        assert video.with_suffix(".srt").read_text() == EXPECTED_SRT
        # contrato D3: a pasta da gravação (frames/NOME) recebe a transcrição
        d3 = video.parent / "frames" / video.stem / "transcript.json"
        assert json.loads(d3.read_bytes()) == RESPONSE
        assert FAKE_KEY not in logs.getvalue()
        leftovers = [p.name for p in video.parent.iterdir() if p.name.startswith(".")]
        assert leftovers == [], leftovers


def test_audio_sent_is_mono_opus():
    with workspace() as (video, cfg, fake):
        transcribe.transcribe(video, cfg)
        audio = video.parent / "sent.ogg"
        audio.write_bytes(fake.requests[0]["body"])
        info = json.loads(subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(audio)],
            check=True, capture_output=True, text=True).stdout)
        streams = info["streams"]
        assert [s["codec_type"] for s in streams] == ["audio"]
        assert streams[0]["codec_name"] == "opus"
        assert streams[0]["channels"] == 1


def test_does_not_reprocess_when_json_exists():
    with workspace() as (video, cfg, fake):
        video.with_suffix(".json").write_text("{}")
        assert transcribe.transcribe(video, cfg) == "skip:exists"
        assert fake.requests == []
        assert not video.with_suffix(".txt").exists()


def test_force_reprocesses():
    with workspace() as (video, cfg, fake):
        video.with_suffix(".json").write_text("{}")
        assert transcribe.transcribe(video, cfg, force=True) == "done"
        assert len(fake.requests) == 1


def test_skips_recordings_shorter_than_minimum():
    with workspace(seconds=2) as (video, cfg, fake):
        cfg["min_duration_seconds"] = 60
        assert transcribe.transcribe(video, cfg) == "skip:short"
        assert fake.requests == []
        assert not video.with_suffix(".json").exists()


def test_client_error_is_not_retried_and_writes_nothing():
    no_sleep()
    with workspace(statuses=(401,)) as (video, cfg, fake), captured_logs() as logs:
        try:
            transcribe.transcribe(video, cfg)
        except transcribe.TranscribeError as exc:
            assert exc.code == transcribe.EXIT_DEEPGRAM
            assert "401" in str(exc)
        else:
            raise AssertionError("401 não virou erro")
        assert len(fake.requests) == 1
        for ext in ("json", "txt", "srt"):
            assert not video.with_suffix(f".{ext}").exists(), ext
        assert not (video.parent / "frames").exists()
        assert FAKE_KEY not in logs.getvalue()


def test_server_error_is_retried():
    no_sleep()
    with workspace(statuses=(503, 200)) as (video, cfg, fake):
        assert transcribe.transcribe(video, cfg) == "done"
        assert len(fake.requests) == 2
        assert video.with_suffix(".json").exists()


def test_cli_uses_config_file_and_exits_zero():
    with workspace() as (video, cfg, fake):
        conf = video.parent / "config.json"
        conf.write_text(json.dumps({k: cfg[k] for k in (
            "deepgram_key_file", "deepgram_url", "min_duration_seconds", "notify")}))
        assert transcribe.main([str(video), "--config", str(conf)]) == 0
        assert video.with_suffix(".srt").read_text() == EXPECTED_SRT
        # segunda chamada (hook disparado de novo): não paga outra vez
        assert transcribe.main([str(video), "--config", str(conf)]) == 0
        assert len(fake.requests) == 1


def test_notify_sends_desktop_notification_and_never_raises():
    calls = []
    orig_run, orig_which = transcribe.subprocess.run, transcribe.shutil.which
    transcribe.shutil.which = lambda name: "/usr/bin/notify-send"
    transcribe.subprocess.run = lambda cmd, **kw: calls.append(cmd)
    try:
        transcribe.notify({"notify": True}, "Transcrição pronta", "x.txt")
        transcribe.notify({"notify": False}, "não deve sair")

        def boom(cmd, **kw):
            raise OSError("sem sessão gráfica")
        transcribe.subprocess.run = boom
        transcribe.notify({"notify": True}, "falha silenciosa")
    finally:
        transcribe.subprocess.run, transcribe.shutil.which = orig_run, orig_which
    assert calls == [["notify-send", "-a", "MeetingRecorder", "-u", "normal",
                      "Transcrição pronta", "x.txt"]]


def test_rate_limit_is_retried():
    no_sleep()
    with workspace(statuses=(429, 200)) as (video, cfg, fake):
        assert transcribe.transcribe(video, cfg) == "done"
        assert len(fake.requests) == 2


def test_timeout_is_retried_then_fails_without_output():
    no_sleep()
    with workspace(statuses=("slow", "slow", "slow")) as (video, cfg, fake):
        cfg.update(request_timeout_seconds=0.5, retries=2)
        started = time.monotonic()
        try:
            transcribe.transcribe(video, cfg)
        except transcribe.TranscribeError as exc:
            assert exc.code == transcribe.EXIT_DEEPGRAM
            assert "timed out" in str(exc).lower(), exc
        else:
            raise AssertionError("timeout não virou erro")
        assert time.monotonic() - started < 10, "não respeitou o timeout"
        assert len(fake.requests) == 3
        assert not video.with_suffix(".json").exists()


def test_frames_dir_option():
    with workspace() as (video, cfg, fake):
        other = video.parent / "outra"
        conf = video.parent / "config.json"
        conf.write_text(json.dumps({"deepgram_url": cfg["deepgram_url"]}))
        assert transcribe.main([str(video), "--config", str(conf), "--no-notify",
                                "--key-file", cfg["deepgram_key_file"], "--min-duration", "1",
                                "--frames-dir", str(other)]) == 0
        assert (other / video.stem / "transcript.json").exists()
        assert not (video.parent / "frames").exists()


def test_backfills_transcript_json_without_calling_deepgram():
    with workspace() as (video, cfg, fake):
        video.with_suffix(".json").write_text(json.dumps(RESPONSE))
        assert transcribe.transcribe(video, cfg) == "skip:exists"
        d3 = video.parent / "frames" / video.stem / "transcript.json"
        assert json.loads(d3.read_bytes()) == RESPONSE
        assert fake.requests == []


# --------------------------------------------------------------------------- chave

def test_key_from_environment_variable():
    with workspace() as (video, cfg, fake):
        cfg["deepgram_key_file"] = None
        env_key = "dg-env-fedcba9876543210"
        old = os.environ.get(transcribe.KEY_ENV)
        os.environ[transcribe.KEY_ENV] = env_key
        try:
            with captured_logs() as logs:
                assert transcribe.transcribe(video, cfg) == "done"
        finally:
            if old is None:
                os.environ.pop(transcribe.KEY_ENV, None)
            else:
                os.environ[transcribe.KEY_ENV] = old
        assert fake.requests[0]["headers"]["Authorization"] == f"Token {env_key}"
        assert env_key not in logs.getvalue()


def test_key_precedence_file_then_env_then_defaults():
    with workspace() as (video, cfg, fake):
        keyfile = cfg["deepgram_key_file"]
        env = {transcribe.KEY_ENV: "dg-env"}
        assert transcribe.resolve_key({"deepgram_key_file": keyfile}, env) == FAKE_KEY
        assert transcribe.resolve_key({"deepgram_key_file": None}, env) == "dg-env"

        default = video.parent / "padrao.key"
        default.write_text("dg-padrao\n")
        os.chmod(default, 0o600)
        orig = transcribe.DEFAULT_KEY_FILES
        transcribe.DEFAULT_KEY_FILES = (video.parent / "nao-existe.key", default)
        try:
            assert transcribe.resolve_key({"deepgram_key_file": None}, {}) == "dg-padrao"
            os.chmod(default, 0o640)
            try:
                transcribe.resolve_key({"deepgram_key_file": None}, {})
            except transcribe.TranscribeError as exc:
                assert exc.code == transcribe.EXIT_NO_KEY and "dg-padrao" not in str(exc)
            else:
                raise AssertionError("aceitou o arquivo padrão com permissão 640")
            default.unlink()
            try:
                transcribe.resolve_key({"deepgram_key_file": None}, {})
            except transcribe.TranscribeError as exc:
                assert exc.code == transcribe.EXIT_NO_KEY
                assert transcribe.KEY_ENV in str(exc)
            else:
                raise AssertionError("seguiu sem chave nenhuma")
        finally:
            transcribe.DEFAULT_KEY_FILES = orig
