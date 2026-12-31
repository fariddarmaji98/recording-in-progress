"""Uji terarah: lokasi penyimpanan dari Pengaturan + nama berkas transkrip dari model dan mode.

Jalankan dari akar repo (butuh venv proyek, tanpa mic, tanpa server transkrip, tanpa layar):

    .venv/bin/python scripts/uji_lokasi_transkrip.py

Yang dipakai sungguhan: kode `src/meetrec` di repo ini, jendela Qt (platform offscreen), ffmpeg bawaan
untuk mencampur wav. Yang ditiru: server transkrip (HTTP lokal di port acak) dan perangkat rekam.
Setelan aplikasi dialihkan ke satu berkas .ini di folder sementara: kelas QSettings diganti sebelum
kode meetrec dimuat, karena `QSettings("meetrec", "meetrec")` selalu memakai format asli OS dan
mengabaikan `setDefaultFormat`. Skrip berhenti sebelum menulis apa pun kalau pengalihan itu tidak
berlaku, dan di akhir membandingkan setelan meetrec yang asli (sebelum vs sesudah).
Keluar dengan kode 1 kalau ada butir yang gagal.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import types
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TMP = Path(tempfile.mkdtemp(prefix="meetrec-uji-")).resolve()

from PySide6 import QtCore  # noqa: E402

RealQSettings = QtCore.QSettings


class TempSettings(RealQSettings):
    """Setiap QSettings yang dibuka kode meetrec jatuh ke satu berkas .ini di folder sementara."""

    def __init__(self, *args, **kw):
        super().__init__(str(TMP / "setelan.ini"), RealQSettings.Format.IniFormat)


QtCore.QSettings = TempSettings  # harus sebelum `import meetrec.*` (mereka `from PySide6.QtCore import QSettings`)


def real_settings() -> dict:
    """Isi setelan meetrec yang asli (hanya dibaca), untuk dibandingkan sebelum vs sesudah."""
    real = RealQSettings("meetrec", "meetrec")
    return {k: real.value(k) for k in real.allKeys()}

RESULTS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name))
    print(f"{'LULUS' if ok else 'GAGAL'}  {name}" + (f"\n       {detail}" if detail else ""))


def expect(name: str, got, want) -> None:
    check(name, got == want, f"dapat: {got!r}" + ("" if got == want else f"\n       harap: {want!r}"))


# --- server transkrip tiruan ---------------------------------------------------------------------------
class FakeServer:
    """Meniru REST ultraman-transkrip yang dipakai meetrec: /health, /config (GET+PATCH), /recordings."""

    MODELS = [{"id": "small", "label": "Small", "size": "~480 MB"},
              {"id": "large-v3-turbo", "label": "Large v3 Turbo", "size": "~1,6 GB"},
              {"id": "cahya/faster-whisper-medium-id", "label": "Medium-ID", "size": "~1,5 GB"}]

    def __init__(self):
        self.state = {"asr_provider": "local", "model": "large-v3-turbo", "verbatim": False}
        self.title = ""
        self.uploads = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # diam
                pass

            def _send(self, doc: dict, code: int = 200) -> None:
                body = json.dumps(doc).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _body(self) -> bytes:
                return self.rfile.read(int(self.headers.get("Content-Length") or 0))

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/api/health":
                    return self._send({"status": "ok"})
                if path == "/api/config":
                    return self._send(outer.payload())
                if path == "/api/recordings/1/progress":
                    return self._send({"events": [], "status": "done"})
                if path == "/api/recordings/1":
                    s = outer.state
                    text = f"halo dari {s['model']} verbatim={s['verbatim']}"
                    return self._send({"title": outer.title, "segments": [
                        {"text": text, "start_ms": 1000, "end_ms": 2500},
                        {"text": "baris kedua", "start_ms": 61000, "end_ms": 63000}]})
                self._send({"detail": "tidak ada"}, 404)

            def do_POST(self):
                self._body()
                if self.path == "/api/recordings":
                    outer.uploads += 1
                    return self._send({"recording": {"id": 1}})
                self._send({})

            def do_PATCH(self):
                body = json.loads(self._body() or b"{}")
                for k in ("model", "verbatim"):
                    if body.get(k) is not None:
                        outer.state[k] = body[k]
                self._send(outer.payload())

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}/api"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def payload(self) -> dict:
        groq = self.state["asr_provider"] == "groq"
        return {**self.state, "models": [] if groq else self.MODELS,
                "languages": [{"id": "id", "label": "Indonesia"}]}


def make_recording(root: Path, name: str, video: bool = False) -> Path:
    """Folder rekaman kecil: mic.wav 1 detik hening + meta.json (+ video.mp4 kosong supaya masuk daftar)."""
    d = root / name
    d.mkdir(parents=True)
    with wave.open(str(d / "mic.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * 16000)
    (d / "meta.json").write_text(json.dumps({"duration_sec": 1, "tracks": {"mic": {"offset_sec": 0.0}}}), encoding="utf-8")
    if video:
        (d / "video.mp4").write_bytes(b"")
    return d


def names(folder: Path, pattern: str = "transcript*") -> list[str]:
    return sorted(p.name for p in Path(folder).glob(pattern))


def main() -> int:
    from PySide6.QtCore import QEventLoop, QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QDialog

    real_before = real_settings()
    app = QApplication.instance() or QApplication(sys.argv)

    import meetrec
    from meetrec import cli, paths, player, remoteasr, settings as settings_mod, speakerdata, transcript, ui

    check("kode yang diuji = src/ repo ini", Path(meetrec.__file__).resolve().is_relative_to(REPO), meetrec.__file__)
    # Pengaman: tidak ada satu pun tulisan sebelum terbukti semua QSettings jatuh ke folder sementara.
    leaks = [name for name, mod in sys.modules.items() if name.startswith("meetrec")
             and getattr(mod, "QSettings", TempSettings) is not TempSettings]
    probe = Path(QSettings("meetrec", "meetrec").fileName()).resolve()
    if leaks or not probe.is_relative_to(TMP):
        sys.exit(f"BERHENTI sebelum menulis: setelan tidak teralihkan (berkas {probe}, modul {leaks})")

    # bawaan dialihkan ke folder sementara: uji ini tidak membuat apa pun di ~/Recordings
    default = TMP / "bawaan"
    paths.DEFAULT_OUT = settings_mod.DEFAULT_OUT = default
    s = QSettings("meetrec", "meetrec")
    check("setelan uji ada di folder sementara", Path(s.fileName()).resolve().is_relative_to(TMP), s.fileName())
    s.setValue("bridge_enabled", False)  # panel uji tidak membuka port ekstensi

    print("\n== A. Lokasi penyimpanan ==")
    expect("A1 setelan kosong -> folder bawaan", paths.recordings_root(), default)
    lama, baru = TMP / "rekaman-lama", TMP / "disk lain" / "rekaman-baru"
    s.setValue(paths.OUT_SETTING, str(lama))
    expect("A2 setelan terisi -> folder itu (QSettings baru, bukan cache)", paths.recordings_root(), lama)
    make_recording(lama, "2026-01-01_10-00-00", video=True)

    # A3: jendela Pengaturan menampilkan folder aktif, Simpan menulis folder baru
    dlg = ui.SettingsDialog(s)
    expect("A3 Pengaturan > General menampilkan folder aktif", dlg.general.out_dir.text(), str(lama))
    dlg.general.out_dir.setText(str(baru))
    dlg.save.click()
    expect("A3 Simpan diterima", dlg.result(), int(QDialog.DialogCode.Accepted))
    dlg.store(s)
    expect("A3 setelah Simpan, folder aktif = folder baru", paths.recordings_root(), baru)
    check("A3 folder baru dibuat saat Simpan", baru.is_dir(), str(baru))

    # A4: folder yang tidak bisa dibuat ditolak, setelan lama tetap
    blok = TMP / "ini-berkas"
    blok.write_text("x", encoding="utf-8")
    dlg = ui.SettingsDialog(s, tab=1)
    dlg.general.out_dir.setText(str(blok / "sub"))
    dlg.save.click()
    check("A4 folder tak bisa dibuat: Simpan ditolak (jendela tidak tertutup sebagai tersimpan)",
          dlg.result() != int(QDialog.DialogCode.Accepted), f"result={dlg.result()}")
    check("A4 alasan tampil di halaman General", "ditolak" in dlg.general.out_hint.text() and dlg.tabs.pages.currentIndex() == 0,
          dlg.general.out_hint.text())
    expect("A4 setelan lama tetap", paths.recordings_root(), baru)
    dlg = ui.SettingsDialog(s)
    dlg.general.out_dir.setText("rekaman")
    dlg.save.click()
    check("A4 jalur tidak lengkap ditolak", dlg.result() != int(QDialog.DialogCode.Accepted), dlg.general.out_hint.text())

    # A5: panel -> perekam, daftar rekaman, pemutar, unduhan cloud memakai folder yang sama
    seen: dict = {}

    class FakeSession:
        def __init__(self, out_root, **kw):
            seen["session"] = Path(out_root)
            self.dir = Path(out_root) / "x"

    class FakeStarter:
        def __init__(self, *a, **kw):
            self.done = types.SimpleNamespace(connect=lambda f: None)

        def start(self):
            pass

        def wait(self, ms=0):
            return True

    import meetrec.record as record_mod
    record_mod.Session, ui._Starter = FakeSession, FakeStarter
    s.setValue(paths.OUT_SETTING, str(lama))
    panel = ui.Panel()
    expect("A5 panel dibuka: jalur di panel = setelan", Path(panel.path_lbl.path()), lama)

    def fake_exec(self):  # user mengganti folder di Pengaturan lalu menekan Simpan
        self.general.out_dir.setText(str(baru))
        self.save.click()
        return self.result()

    ui.SettingsDialog.exec = fake_exec
    panel.open_settings()
    expect("A5 setelah Simpan di Pengaturan: jalur di panel = folder baru", Path(panel.path_lbl.path()), baru)
    panel.start()
    expect("A5 perekam menulis ke folder baru", seen.get("session"), baru)
    panel.state, panel.session = "idle", None

    make_recording(baru, "2026-02-02_10-00-00", video=True)
    panel.uploads.start_download = lambda name, root: seen.update(download=Path(root)) or ""
    panel.open_player()
    win = panel._player
    expect("A5 daftar rekaman membaca folder baru", win.root, baru)
    expect("A5 kartu Local = rekaman di folder baru saja", [p.name for p in win.cards], ["2026-02-02_10-00-00"])
    win.download_recording("2026-03-03_10-00-00")
    expect("A5 unduhan cloud masuk ke folder baru", seen.get("download"), baru)
    opened: dict = {}

    class FakePlayerWindow:
        def __init__(self, root, folder=None):
            opened["root"], opened["folder"] = Path(root), folder
            self.closed = types.SimpleNamespace(connect=lambda f: None)

        show = raise_ = activateWindow = lambda self: None

    real_player = player.PlayerWindow
    player.PlayerWindow = FakePlayerWindow
    win.open_recording(baru / "2026-02-02_10-00-00")
    expect("A5 pemutar dibuka dengan folder induk baru", opened.get("root"), baru)
    win._player = None
    win.close()
    check("A5 rekaman lama tidak dipindah (tetap di folder lama)", (lama / "2026-01-01_10-00-00" / "mic.wav").exists()
          and not (baru / "2026-01-01_10-00-00").exists(), str(lama / "2026-01-01_10-00-00"))
    expect("A5 folder lama dipilih lagi -> rekaman lama terdaftar lagi",
           [p.name for p, _ in paths.list_recordings(lama)], ["2026-01-01_10-00-00"])

    # A6: `meetrec player` dan `meetrec record` tanpa -o
    class FakeList:
        def __init__(self, root, uploads=None):
            opened["cli_list"] = Path(root)

        def show(self):
            pass

    player.RecordingsWindow, app_exec = FakeList, QApplication.exec
    QApplication.exec = lambda *a: 0
    player.run(None)
    expect("A6 `meetrec player` (daftar) memakai folder Pengaturan", opened.get("cli_list"), baru)
    player.run(baru / "2026-02-02_10-00-00")
    expect("A6 `meetrec player <folder>` memakai folder Pengaturan sebagai induk", opened.get("root"), baru)
    QApplication.exec, player.PlayerWindow = app_exec, real_player

    class Stop(Exception):
        pass

    def fake_cli_session(out_root, **kw):
        seen["cli_record"] = Path(out_root)
        raise Stop

    record_mod.Session = fake_cli_session
    ns = dict(rate=16000, no_mic=False, no_system=False, mic=None, speaker=None)
    for label, out, want in (("tanpa -o: folder Pengaturan", None, baru), ("dengan -o: folder itu", TMP / "manual", TMP / "manual")):
        try:
            cli.cmd_record(types.SimpleNamespace(out=out, **ns))
        except Stop:
            pass
        expect(f"A6 `meetrec record` {label}", seen.get("cli_record"), want)

    # A7: tombol Bawaan
    dlg = settings_mod.SettingsDialog(s)
    dlg.general.out_dir.setText(str(default))
    dlg.save.click()
    dlg.store(s)
    check("A7 folder bawaan disimpan sebagai kunci kosong", not s.contains(paths.OUT_SETTING) and paths.recordings_root() == default,
          f"contains={s.contains(paths.OUT_SETTING)} root={paths.recordings_root()}")

    print("\n== B. Nama berkas transkrip ==")
    stem = speakerdata.transcript_stem
    for model, verbatim, want in (
            ("large-v3-turbo", True, "transcript_large-v3-turbo_apa-adanya"),
            ("large-v3-turbo", False, "transcript_large-v3-turbo_rapi"),
            ("cahya/faster-whisper-medium-id", False, "transcript_cahya-faster-whisper-medium-id_rapi"),
            ("lokal-small", False, "transcript_lokal-small_rapi"),
            ("whisper-large-v3-turbo", None, "transcript_whisper-large-v3-turbo"),
            ("Model_Baru v2", True, "transcript_model-baru-v2_apa-adanya"),
            ("", None, "transcript_server")):
        expect(f"B1 nama untuk model={model!r} verbatim={verbatim}", stem(model, verbatim), want)

    fake = FakeServer()
    os.environ["MEETREC_TRANSKRIP_URL"] = fake.base
    rec = make_recording(TMP / "rekaman-transkrip", "2026-04-04_10-00-00")
    fake.title = rec.name

    # B2: jendela Buat transkrip - pilihan mesin + centang menentukan nama berkas
    from meetrec.transcriptwin import TranskripWindow

    def run_window(model: str, verbatim: bool) -> str:
        w = TranskripWindow(rec)
        idx = next(i for i in range(w.engine.count()) if (w.engine.itemData(i) or {}).get("model") == model
                   and (w.engine.itemData(i) or {}).get("kind") == "server")
        w.engine.setCurrentIndex(idx)
        w.verbatim.setChecked(verbatim)
        loop, out = QEventLoop(), {"err": "tidak selesai dalam 60 detik"}
        w.done.connect(lambda err: (out.update(err=err), loop.quit()))
        QTimer.singleShot(60000, loop.quit)
        w.start()
        loop.exec()
        w.job._thread.join(5)
        last = w.log.toPlainText().strip().splitlines()[-1]
        w.close()
        return out["err"] or last

    line = run_window("small", True)
    check("B2 mesin Small + centang Apa adanya: selesai", "transcript_small_apa-adanya.md" in line, line)
    expect("B2 berkas di folder rekaman", names(rec), ["transcript_small_apa-adanya.json", "transcript_small_apa-adanya.md"])
    expect("B2 server menerima model + cara yang dipilih", (fake.state["model"], fake.state["verbatim"]), ("small", True))
    line = run_window("large-v3-turbo", False)
    check("B2 mesin Large v3 Turbo tanpa centang: selesai", "transcript_large-v3-turbo_rapi.md" in line, line)
    expect("B2 hasil model/mode lain = berkas baru, yang lama tetap", names(rec),
           ["transcript_large-v3-turbo_rapi.json", "transcript_large-v3-turbo_rapi.md",
            "transcript_small_apa-adanya.json", "transcript_small_apa-adanya.md"])
    expect("B2 isi .md", (rec / "transcript_large-v3-turbo_rapi.md").read_text(encoding="utf-8"),
           "00.01: halo dari large-v3-turbo verbatim=False\n01.01: baris kedua\n")

    # B3: pemutar membaca yang terakhir dibuat; ekspor menawarkan nama itu
    cur = speakerdata.current_transcript(rec)
    expect("B3 pemutar membaca transkrip terbaru", cur.name, "transcript_large-v3-turbo_rapi.json")
    expect("B3 baris yang dibaca pemutar", [t["text"] for t in speakerdata.load_transcript(rec)],
           ["halo dari large-v3-turbo verbatim=False", "baris kedua"])
    expect("B3 nama yang ditawarkan Ekspor", transcript.export_name(rec), "transcript_large-v3-turbo_rapi.md")
    line = run_window("small", True)
    expect("B3 pasangan sama dijalankan lagi: berkasnya ditimpa, tidak bertambah", len(names(rec)), 4)
    expect("B3 ...dan menjadi yang dibaca pemutar", speakerdata.current_transcript(rec).name, "transcript_small_apa-adanya.json")
    expect("B3 satu kartu arsip di server (unggah sekali, bukan tiga)", fake.uploads, 1)
    srt = transcript.export_transcript(rec, TMP / "keluar.srt").read_text(encoding="utf-8")
    check("B3 ekspor .srt dari transkrip yang sedang tampil", "halo dari small verbatim=True" in srt and "00:00:01,000 --> 00:00:02,500" in srt, srt.splitlines()[1])

    # B4: `meetrec transcribe` (CLI) dan provider tanpa setelan mode
    fake.state.update(model="cahya/faster-whisper-medium-id", verbatim=False)
    rec2 = make_recording(TMP / "rekaman-transkrip", "2026-05-05_10-00-00")
    fake.title = rec2.name
    out = transcript.build_transcript(rec2, "id")
    expect("B4 jalur CLI: nama dari model + mode yang dilaporkan server", out.name, "transcript_cahya-faster-whisper-medium-id_rapi.md")
    fake.state.update(asr_provider="groq", model="whisper-large-v3-turbo", verbatim=True)
    expect("B4 Groq (tidak membaca setelan apa adanya): tanpa bagian mode", remoteasr.server_engine(), ("whisper-large-v3-turbo", None))
    expect("B4 ...nama berkasnya", transcript.build_transcript(rec2, "id").name, "transcript_whisper-large-v3-turbo.md")

    def local_engine(path, language="id", model="small", on_event=None):
        from meetrec.asr import Word
        return [Word("halo", 0.2, 0.6), Word("lokal", 0.7, 1.0)]

    local_engine.segment_level = False
    expect("B4 mesin lokal faster-whisper: lokal-<model>, selalu rapi",
           transcript.build_transcript(rec2, "id", "small", transcribe=local_engine).name, "transcript_lokal-small_rapi.md")

    # B5: rekaman lama yang hanya punya transcript.json
    old = make_recording(TMP / "rekaman-transkrip", "2025-12-12_10-00-00")
    legacy = [{"speaker": "Mix", "start": 3.0, "end": 4.0, "text": "transkrip lama", "overlap": False}]
    (old / "transcript.json").write_text(json.dumps(legacy), encoding="utf-8")
    (old / "transcript.md").write_text("00.03: transkrip lama\n", encoding="utf-8")
    expect("B5 rekaman lama (hanya transcript.json) tetap terbaca", speakerdata.load_transcript(old), legacy)
    expect("B5 ekspor rekaman lama menawarkan transcript.md", transcript.export_name(old), "transcript.md")
    expect("B5 ekspor rekaman lama berisi barisnya", transcript.export_transcript(old, TMP / "lama.txt").read_text(encoding="utf-8"), "transkrip lama\n")
    fake.state.update(asr_provider="local", model="small", verbatim=False)
    fake.title = old.name
    transcript.build_transcript(old, "id")
    expect("B5 transkrip baru di rekaman lama: berkas lama tidak dihapus dan tidak ditimpa", names(old),
           ["transcript.json", "transcript.md", "transcript_small_rapi.json", "transcript_small_rapi.md"])
    expect("B5 isi transcript.json lama utuh", json.loads((old / "transcript.json").read_text(encoding="utf-8")), legacy)
    expect("B5 pemutar pindah ke transkrip yang baru dibuat", speakerdata.current_transcript(old).name, "transcript_small_rapi.json")
    (old / "transcript_small_rapi.json").write_text("{rusak", encoding="utf-8")
    expect("B5 berkas terbaru rusak -> pemutar jatuh ke berkas yang masih bisa dibaca", speakerdata.current_transcript(old).name, "transcript.json")
    expect("B5 folder tanpa transkrip -> None", speakerdata.load_transcript(make_recording(TMP / "rekaman-transkrip", "kosong")), None)

    # B6: rekaman lama sungguhan di komputer ini (hanya dibaca)
    found = [d for d in sorted((Path.home() / "Recordings" / "meetrec").glob("*"))
             if (d / "transcript.json").exists() and not list(d.glob("transcript_*.json"))]
    if found:
        want = json.loads((found[0] / "transcript.json").read_text(encoding="utf-8"))
        got = speakerdata.load_transcript(found[0])
        check(f"B6 rekaman lama asli terbaca: {found[0].name}", got == want and len(got) > 0, f"{len(got or [])} baris")
    else:
        print("LEWAT  B6 tidak ada rekaman lama asli (hanya transcript.json) di ~/Recordings/meetrec")

    # B7: pemutar sungguhan memuat transkrip terbaru
    pw = player.PlayerWindow(rec.parent, rec)
    expect("B7 PlayerWindow.turns = transkrip terbaru", [t["text"] for t in pw.turns], ["halo dari small verbatim=True", "baris kedua"])
    pw.close()

    real_after = real_settings()
    changed = sorted(k for k in set(real_before) | set(real_after) if real_before.get(k) != real_after.get(k))
    check("setelan meetrec asli tidak berubah", not changed, f"{len(real_after)} kunci; berubah: {changed or 'tidak ada'}")
    fake.httpd.shutdown()
    failed = [n for ok, n in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} lulus, {len(failed)} gagal" + ("" if not failed else ":\n  " + "\n  ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # tanpa pembongkaran Qt saat keluar: kode keluar hanya ditentukan hasil uji
