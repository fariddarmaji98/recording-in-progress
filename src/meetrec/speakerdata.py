"""Reading what the analysis wrote next to a recording (speakers.json, transcript_*.json) and the names you give.

Kept free of heavy imports (numpy, sherpa-onnx, faster-whisper) so the player opens fast.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# Auto speaker count: 0.3 split two real voices into six "speakers"; 0.5 and 0.6 agreed on two (docs/FINDINGS.md).
# Lives here (not in diarize.py) so the CLI and the player can use it without loading sherpa-onnx.
DEFAULT_THRESHOLD = 0.5


def track_offsets(folder: Path) -> dict[str, float]:
    """Seconds each track starts after the recording's t0 (meta.json)."""
    meta = Path(folder) / "meta.json"
    if not meta.exists():
        return {}
    tracks = json.loads(meta.read_text(encoding="utf-8")).get("tracks", {})
    return {name: float(t.get("offset_sec") or 0.0) for name, t in tracks.items()}


def load_speakers(folder: Path) -> dict | None:
    """speakers.json of a recording, or None when it is missing or broken."""
    f = Path(folder) / "speakers.json"
    try:
        doc = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc.get("segments"), list) else None


def display_name(doc: dict, speaker: str) -> str:
    """The name shown for a speaker id: the one you typed, else the id ("Me", "Remote 1" or a Meet name)."""
    return (doc.get("labels") or {}).get(speaker) or speaker


def set_label(folder: Path, speaker: str, name: str) -> None:
    """Remember a name for a speaker id ("Remote 1" -> "Budi") inside speakers.json. Empty name = back to the id.
    Only the label table changes; segments stay as the analysis wrote them."""
    f = Path(folder) / "speakers.json"
    doc = json.loads(f.read_text(encoding="utf-8"))
    labels = dict(doc.get("labels") or {})
    name = name.strip()[:60]
    if name and name != speaker:
        labels[speaker] = name
    else:
        labels.pop(speaker, None)
    if labels:
        doc["labels"] = labels
    else:
        doc.pop("labels", None)
    f.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


# --- transkrip: nama berkas dari model + mode -----------------------------------------------------------
LEGACY_TRANSCRIPT = "transcript.json"  # nama tunggal versi lama; tetap dibaca, tidak ditulis lagi
TRANSCRIPT_MODES = {True: "apa-adanya", False: "rapi"}  # centang "Apa adanya" di jendela Buat transkrip


def transcript_stem(model: str, verbatim: bool | None = None) -> str:
    """Nama berkas transkrip tanpa ekstensi: `transcript_<model>_<mode>`.

    `model` = id mesin ASR ("large-v3-turbo", "cahya/faster-whisper-medium-id", "lokal-small"); huruf
    dikecilkan dan apa pun selain a-z, 0-9, titik menjadi "-", jadi "_" hanya muncul sebagai pemisah.
    `verbatim` True = "apa-adanya", False = "rapi" (VAD aktif), None = mesin itu tidak punya setelan
    tersebut, jadi bagian mode tidak ditulis. Model kosong (server tidak menyebut modelnya) = "server".
    """
    slug = re.sub(r"[^a-z0-9.]+", "-", str(model or "").lower()).strip("-.")[:80] or "server"
    mode = TRANSCRIPT_MODES.get(verbatim) if isinstance(verbatim, bool) else None
    return f"transcript_{slug}" + (f"_{mode}" if mode else "")


def transcript_files(folder: Path) -> list[Path]:
    """Semua berkas transkrip (.json) di folder rekaman, yang paling baru ditulis lebih dulu.

    Tiap pasangan model + mode punya berkasnya sendiri, jadi satu rekaman bisa punya beberapa.
    `transcript.json` dari versi lama ikut dihitung. Waktu ubah sama persis: nama baru menang
    atas nama lama, lalu urut nama.
    """
    folder = Path(folder)
    found = []
    for f in [*folder.glob("transcript_*.json"), folder / LEGACY_TRANSCRIPT]:
        try:
            found.append((f.stat().st_mtime_ns, f.name != LEGACY_TRANSCRIPT, f.name, f))
        except OSError:
            continue
    return [f for *_, f in sorted(found, reverse=True)]


def _read_turns(f: Path) -> list[dict] | None:
    try:
        turns = json.loads(Path(f).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return turns if isinstance(turns, list) else None


def current_transcript(folder: Path) -> Path | None:
    """Berkas transkrip yang ditampilkan pemutar: yang terbaru dan bisa dibaca. None = belum ada."""
    return next((f for f in transcript_files(folder) if _read_turns(f) is not None), None)


def load_transcript(folder: Path) -> list[dict] | None:
    f = current_transcript(folder)
    return _read_turns(f) if f else None
