"""Gera o .txt e o .srt a partir da resposta do Deepgram (pré-gravado).

Mesmo formato dos arquivos ``Chrome_2026-12-08_11-02-36.{txt,srt}`` em
``~/Videos/MeetingRecorder``:

* ``.srt``: um bloco por *utterance*, ``Falante N: <texto>``, com N = speaker + 1.
* ``.txt``: falas seguidas do mesmo falante viram um parágrafo,
  ``[HH:MM:SS] Falante N: <texto>``, separados por linha em branco.
"""

from __future__ import annotations


def _utterances(response: dict) -> list[dict]:
    results = response.get("results") or {}
    utts = results.get("utterances")
    if utts is not None:
        return [u for u in utts if (u.get("transcript") or "").strip()]
    # Sem utterances (parâmetro desligado): cai para uma fala única por canal.
    out = []
    for ch in results.get("channels") or []:
        alt = (ch.get("alternatives") or [{}])[0]
        words = alt.get("words") or []
        text = (alt.get("transcript") or "").strip()
        if text and words:
            out.append({"start": words[0]["start"], "end": words[-1]["end"],
                        "speaker": words[0].get("speaker", 0), "transcript": text})
    return out


def speaker_label(utt: dict) -> str:
    return f"Falante {int(utt.get('speaker') or 0) + 1}"


def srt_time(seconds: float) -> str:
    ms = int(round(max(seconds, 0.0) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def txt_time(seconds: float) -> str:
    total = int(max(seconds, 0.0))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def to_srt(response: dict) -> str:
    blocks = []
    for i, u in enumerate(_utterances(response), 1):
        blocks.append(f"{i}\n{srt_time(u['start'])} --> {srt_time(u['end'])}\n"
                      f"{speaker_label(u)}: {u['transcript'].strip()}\n\n")
    return "".join(blocks)


def to_txt(response: dict) -> str:
    paragraphs: list[tuple[float, str, list[str]]] = []
    for u in _utterances(response):
        label = speaker_label(u)
        if paragraphs and paragraphs[-1][1] == label:
            paragraphs[-1][2].append(u["transcript"].strip())
        else:
            paragraphs.append((u["start"], label, [u["transcript"].strip()]))
    if not paragraphs:
        return ""
    return "\n\n".join(f"[{txt_time(t)}] {label}: {' '.join(parts)}"
                       for t, label, parts in paragraphs) + "\n"
