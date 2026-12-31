"""Uji terarah: lokasi penyimpanan dari Pengaturan (termasuk memindah rekaman lama) + nama berkas transkrip
dari model dan mode.

Jalankan dari akar repo (butuh venv proyek, tanpa mic, tanpa server transkrip, tanpa layar):

    .venv/bin/python scripts/uji_lokasi_transkrip.py

Yang dipakai sungguhan: kode `src/meetrec` di repo ini, jendela Qt (platform offscreen), ffmpeg bawaan
untuk mencampur wav, dan (macOS) disk kedua berupa disk image APFS kecil yang dipasang sementara di
folder uji untuk pemindahan lintas disk dan disk penuh. Yang ditiru: server transkrip (HTTP lokal di
port acak) dan perangkat rekam. Gagal dan mati paksa disuntikkan di tiap langkah pemindahan
(`relocate._step`); mati paksa dijalankan di proses anak yang keluar dengan `os._exit`.
Bagian D = temuan fase testing (31 Des 2026): tiap butirnya gagal di kode sebelum perbaikannya (dua proses
meetrec bersamaan, disk tujuan dicabut, setelan tidak bisa disimpan, folder lama tidak terbaca, Batal setelah
rename dimulai, isi folder berubah selagi ditanya, objek Qt yang dibuang pengumpul sampah di thread kerja).
Di layar sungguhan: `QT_QPA_PLATFORM=cocoa .venv/bin/python scripts/uji_lokasi_transkrip.py`.
Setelan aplikasi dialihkan ke satu berkas .ini di folder sementara: kelas QSettings diganti sebelum
kode meetrec dimuat, karena `QSettings("meetrec", "meetrec")` selalu memakai format asli OS dan
mengabaikan `setDefaultFormat`. Skrip berhenti sebelum menulis apa pun kalau pengalihan itu tidak
berlaku, dan di akhir membandingkan setelan meetrec yang asli (sebelum vs sesudah).
Keluar dengan kode 1 kalau ada butir yang gagal.
"""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TMP = Path(tempfile.mkdtemp(prefix="meetrec-uji-")).resolve()
sys.stdout.reconfigure(line_buffering=True)  # hasil tiap butir langsung tertulis, juga saat dialihkan ke berkas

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


def snapshot(root: Path) -> dict:
    """Seluruh isi `root`: jalur relatif -> isi berkas (folder: None). Termasuk yang tersembunyi."""
    root, out = Path(root), {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        for n in dirnames:
            out[os.path.relpath(os.path.join(dirpath, n), root) + "/"] = None
        for n in filenames:
            p = os.path.join(dirpath, n)
            out[os.path.relpath(p, root)] = Path(p).read_bytes()
    return out


def rec(root: Path, name: str, tag: str, mb: float = 0.0) -> Path:
    """Rekaman uji yang isinya khas (`tag`), supaya tertukar atau terpotong langsung ketahuan."""
    d = Path(root) / name
    (d / "sections").mkdir(parents=True)
    (d / "meta.json").write_text(json.dumps({"tag": tag, "duration_sec": 1, "tracks": {}}), encoding="utf-8")
    (d / "mic.wav").write_bytes(f"mic {tag} ".encode() * 3000)
    (d / "video.mp4").write_bytes(f"video {tag} ".encode() * 5000 + (os.urandom(int(mb * 1e6)) if mb else b""))
    (d / "sections" / "a.wav").write_bytes(f"potongan {tag}".encode())
    (d / "transcript_small_rapi.json").write_text(json.dumps([{"text": tag}]), encoding="utf-8")
    os.utime(d / "mic.wav", (1_700_000_000, 1_700_000_000))  # waktu ubah harus ikut pindah
    return d


NAMES = ("2026-06-01_09-00-00", "2026-06-02_09-00-00", "2026-06-03_09-00-00")
CLASH = NAMES[1]  # nama yang sudah ada di folder tujuan


def fixture(base: Path, new: Path | None = None, mb: float = 0.0):
    """Folder lama: 3 rekaman + folder yang sedang direkam + berkas lepas. Folder baru: rekaman bernama
    sama dengan yang kedua (isi lain) + satu rekaman lain. Mengembalikan keadaan sebelum dan yang
    diharapkan sesudah pemindahan."""
    old, new = base / "lama", new or base / "baru"
    for i, n in enumerate(NAMES):
        rec(old, n, f"lama-{i}", mb)
    (old / "sedang-direkam").mkdir()
    (old / "sedang-direkam" / "mic.wav").write_bytes(b"belum selesai")
    (old / "catatan.txt").write_text("bukan rekaman", encoding="utf-8")
    clash = rec(new, CLASH, "isi-tujuan")
    (clash / "hanya-di-tujuan.txt").write_text("akan diganti", encoding="utf-8")
    rec(new, "2026-05-05_09-00-00", "rekaman-lain-di-tujuan")
    b_old, b_new = snapshot(old), snapshot(new)
    moved = {k: v for k, v in b_old.items() if k.split("/")[0] in NAMES}
    a_old = {k: v for k, v in b_old.items() if k not in moved}
    a_new = {**{k: v for k, v in b_new.items() if k.split("/")[0] != CLASH}, **moved}
    return old, new, (b_old, b_new), (a_old, a_new)


def visible(snap: dict) -> dict:
    return {k: v for k, v in snap.items() if not k.startswith(".")}


KILL_DRIVER = """
import os, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from meetrec import relocate
old, new, journal, marker, mode, k = Path(sys.argv[2]), Path(sys.argv[3]), Path(sys.argv[4]), Path(sys.argv[5]), sys.argv[6], int(sys.argv[7])
relocate.JOURNAL = journal
n = 0
def step(label):
    global n
    n += 1
    if n == k:
        os._exit(9)   # mati paksa: tidak ada pembersihan yang sempat jalan
relocate._step = step
plan = relocate.plan_move(old, new)
if mode == "salin":
    for i in plan.items:
        i.copy = True
relocate.move(plan, on_committed=lambda: marker.write_text(str(new), encoding="utf-8"))
"""


# Proses lain yang sedang memindah: berhenti menunggu tepat setelah semua rename, sebelum setelan disimpan.
HOLD_DRIVER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from meetrec import relocate
old, new, journal, base = (Path(a) for a in sys.argv[2:6])
relocate.JOURNAL = journal
def step(label):
    if label == "setelan":
        (base / "ditahan").write_text("x")
        while not (base / "lanjut").exists():
            time.sleep(0.01)
relocate._step = step
plan = relocate.plan_move(old, new)
for i in plan.items:
    i.copy = True
relocate.move(plan, on_committed=lambda: (base / "setelan").write_text(str(new), encoding="utf-8"))
"""

# Aplikasi diminta keluar (app.quit, seperti SIGTERM) selagi jendela pemindahan terbuka. Proses sendiri:
# setelah app.quit tanpa app.exec, event loop berikutnya di proses itu langsung berhenti.
QUIT_DRIVER = """
import json, os, shutil, sys, time
sys.path.insert(0, sys.argv[1])
import uji_lokasi_transkrip as u
print("TMP", u.TMP, flush=True)
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication
app = QApplication(sys.argv)
from meetrec import paths, relocate, settings as sm
s = QSettings("meetrec", "meetrec")
assert str(u.TMP) in s.fileName()
relocate.JOURNAL = u.TMP / "jurnal.json"
old, new, (b_old, b_new), (a_old, a_new) = u.fixture(u.TMP / "q")
paths.store_root(s, old)
sm.ask_move = lambda parent, plan: True
real_plan = relocate.plan_move
def plan_copy(o, n):
    plan = real_plan(o, n)
    for i in plan.items:
        i.copy = True
    return plan
relocate.plan_move = plan_copy
relocate._step = lambda label: time.sleep(0.05) if label == "salin-berkas" else None
QTimer.singleShot(150, app.quit)
try:
    ok, msg = sm.change_root(None, s, new)
    out = {"ok": ok, "msg": msg}
except BaseException as e:
    out = {"exc": repr(e)}
out.update(utuh_lama=u.snapshot(old) == b_old and u.snapshot(new) == b_new and paths.recordings_root(s) == old,
           utuh_baru=u.snapshot(old) == a_old and u.snapshot(new) == a_new and paths.recordings_root(s) == new,
           journal=relocate.JOURNAL.exists())
print("HASIL", json.dumps(out), flush=True)
shutil.rmtree(u.TMP, ignore_errors=True)
os._exit(0)
"""

# Jendela Buat transkrip yang sudah ditutup, lalu pengumpul sampah Python jalan di thread kerja (seperti thread
# transkrip berikutnya). Proses sendiri: kalau salah, prosesnya mati dengan segfault.
GC_DRIVER = """
import gc, os, shutil, sys, threading, weakref
sys.path.insert(0, sys.argv[1])
import uji_lokasi_transkrip as u
print("TMP", u.TMP, flush=True)
from PySide6.QtCore import QEventLoop, QSettings, QTimer
from PySide6.QtWidgets import QApplication
app = QApplication(sys.argv)
from meetrec.transcriptwin import TranskripWindow
assert str(u.TMP) in QSettings("meetrec", "meetrec").fileName()
fake = u.FakeServer()
os.environ["MEETREC_TRANSKRIP_URL"] = fake.base
rec = u.make_recording(u.TMP / "r", "2026-04-04_10-00-00")
fake.title = rec.name
gc.disable()
def spin(ms):
    loop = QEventLoop(); QTimer.singleShot(ms, loop.quit); loop.exec()
def once(close_early):
    w = TranskripWindow(rec)
    loop = QEventLoop(); w.done.connect(lambda err: loop.quit()); QTimer.singleShot(30000, loop.quit)
    w.start()
    if close_early:      # ditutup selagi transkrip jalan; job-nya selesai sesudahnya
        w.close(); w.job._thread.join(30); spin(200)
    else:
        loop.exec(); w.job._thread.join(5); w.close()
    refs.append(weakref.ref(w))
refs = []
for early in (False, True, False):
    once(early)
spin(100)
print("HIDUP", sum(r() is not None for r in refs), flush=True)   # 0 = sudah dibebaskan di thread Qt, tanpa pengumpul sampah
n = []
t = threading.Thread(target=lambda: n.append(gc.collect())); t.start(); t.join()
spin(500)
print("SELAMAT", n[0], sorted(p.name for p in rec.glob("transcript*.md")), flush=True)
shutil.rmtree(u.TMP, ignore_errors=True)
os._exit(0)
"""


def run_driver(code: str, *args: str, timeout: int = 180) -> tuple[int, str]:
    """Jalankan driver di proses anak. (kode keluar, stdout). Folder sementara anak dibuang juga kalau ia mati."""
    run = subprocess.run([sys.executable, "-X", "faulthandler", "-c", code, str(REPO / "scripts"), *args],
                         capture_output=True, text=True, timeout=timeout)
    for line in run.stdout.splitlines():
        if line.startswith("TMP "):
            shutil.rmtree(line[4:], ignore_errors=True)
    return run.returncode, run.stdout + ("\n" + run.stderr.strip().splitlines()[0] if run.returncode and run.stderr.strip() else "")


@contextlib.contextmanager
def second_disk(mb: int):
    """Disk kedua sungguhan: disk image APFS kecil yang dipasang di folder sementara (macOS). None kalau tidak bisa."""
    base = TMP / f"disk-{mb}"
    mount = base / "mnt"
    mount.mkdir(parents=True)
    try:
        subprocess.run(["hdiutil", "create", "-quiet", "-size", f"{mb}m", "-fs", "APFS", "-volname", "meetrec-uji", str(base / "img.dmg")],
                       check=True, capture_output=True, timeout=120)
        subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(mount), str(base / "img.dmg")],
                       check=True, capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        yield None
        return
    try:
        yield mount
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(mount)], capture_output=True, timeout=120)


def uji_pindah(app, s, QDialog, QTimer) -> None:
    """C. Pemindahan rekaman: gagal, Batal, mati paksa, penggantian folder bernama sama, disk kedua."""
    from PySide6.QtWidgets import QMessageBox

    from meetrec import paths, relocate, settings as settings_mod, ui

    print("\n== C. Pemindahan rekaman saat folder diganti ==")
    no_step = relocate._step

    def plan_for(old: Path, new: Path, mode: str) -> "relocate.Plan":
        plan = relocate.plan_move(old, new)
        if mode == "salin":  # jalur beda disk dipaksa di disk yang sama; disk kedua sungguhan diuji di C8
            for i in plan.items:
                i.copy = True
        return plan

    # C1: pemindahan berhasil, dua jalur
    for mode in ("rename", "salin"):
        base = TMP / f"c1-{mode}"
        relocate.JOURNAL = base / "jurnal.json"
        old, new, _before, (a_old, a_new) = fixture(base)
        plan = plan_for(old, new, mode)
        expect(f"C1 [{mode}] rencana: 3 rekaman, 1 menggantikan nama yang sama", (len(plan.items), plan.replaced), (3, [CLASH]))
        mid: dict = {}
        res = relocate.move(plan, on_committed=lambda: mid.update(
            asli=all(i.src.exists() for i in plan.items if i.copy), sisih=plan.items[1].aside.exists()))
        expect(f"C1 [{mode}] folder baru: 3 rekaman lama + rekaman lain; isi bernama sama diganti rekaman lama", snapshot(new), a_new)
        expect(f"C1 [{mode}] folder lama: tinggal yang bukan rekaman (sedang direkam, berkas lepas)", snapshot(old), a_old)
        expect(f"C1 [{mode}] hasil", (res.moved, res.replaced, res.leftovers), (list(NAMES), [CLASH], []))
        check(f"C1 [{mode}] saat setelan disimpan: yang asli dan isi yang digantikan masih ada",
              mid == {"asli": True, "sisih": True}, str(mid))
        check(f"C1 [{mode}] jurnal dihapus", not relocate.JOURNAL.exists())
        expect(f"C1 [{mode}] waktu ubah berkas ikut pindah", int((new / NAMES[0] / "mic.wav").stat().st_mtime), 1_700_000_000)

    # C2: gagal disuntikkan di TIAP langkah
    for mode in ("rename", "salin"):
        k, intact, late, labels, bad = 0, 0, 0, [], []
        while True:
            k += 1
            base = TMP / f"c2-{mode}-{k}"
            relocate.JOURNAL = base / "jurnal.json"
            old, new, (b_old, b_new), (a_old, a_new) = fixture(base)
            hit: dict = {}

            def step(label, k=k, hit=hit):
                hit["n"] = hit.get("n", 0) + 1
                if hit["n"] == k:
                    hit["label"] = label
                    raise OSError(5, "galat suntikan")

            relocate._step = step
            saved: list = []
            try:
                res = relocate.move(plan_for(old, new, mode), on_committed=lambda: saved.append(1))
            except relocate.MoveError:
                relocate._step = no_step
                ok = snapshot(old) == b_old and snapshot(new) == b_new and not saved and not relocate.JOURNAL.exists()
                intact += ok
            else:
                relocate._step = no_step
                if "label" not in hit:  # k melewati langkah terakhir: jalan tanpa gangguan
                    break
                # gagal SETELAH pemindahan jadi (menghapus sisa): tidak ada yang hilang, sisanya dilaporkan
                left = {p.name for p in res.leftovers}
                extra = {k2.split("/")[0] for k2 in set(snapshot(old)) - set(a_old)} | {k2.split("/")[0] for k2 in set(snapshot(new)) - set(a_new)}
                quiet = str(hit["label"]).startswith("jurnal")  # gagal menulis jurnal "selesai": tidak ada akibatnya
                ok = bool(saved) and visible(snapshot(new)) == a_new and extra <= left and bool(left) != quiet \
                    and not relocate.JOURNAL.exists()
                late += ok
            labels.append(hit.get("label"))
            if not ok:
                bad.append(f"langkah {k} ({hit.get('label')})")
        check(f"C2 [{mode}] gagal di tiap langkah ({k - 1} titik): {intact} sebelum jadi = kedua folder persis seperti semula, "
              f"{late} setelah jadi = semua rekaman lengkap di folder baru + sisa dilaporkan", not bad and intact + late == k - 1,
              "titik: " + ", ".join(f"{labels.count(x)}x {x}" for x in dict.fromkeys(labels)) + (f"; GAGAL: {bad}" if bad else ""))

    # C3: Batal di tengah penyalinan
    base = TMP / "c3"
    relocate.JOURNAL = base / "jurnal.json"
    old, new, (b_old, b_new), _after = fixture(base)
    ticks: list = []
    try:
        relocate.move(plan_for(old, new, "salin"), on_progress=lambda d, t, n: ticks.append(n), cancelled=lambda: len(ticks) >= 4)
        got = "tidak berhenti"
    except relocate.Cancelled:
        got = "Cancelled"
    expect("C3 Batal di tengah menyalin (berkas ke-5)", got, "Cancelled")
    check("C3 setelah Batal: kedua folder persis seperti semula, tanpa salinan sementara, tanpa jurnal",
          snapshot(old) == b_old and snapshot(new) == b_new and not relocate.JOURNAL.exists())

    # C4: proses dimatikan paksa di TIAP langkah, lalu dipulihkan seperti saat aplikasi dibuka lagi
    for mode in ("rename", "salin"):
        k, back, forward, bad = 0, 0, 0, []
        while True:
            k += 1
            base = TMP / f"c4-{mode}-{k}"
            old, new, (b_old, b_new), (a_old, a_new) = fixture(base)
            journal, marker = base / "jurnal.json", base / "setelan-tersimpan"
            run = subprocess.run([sys.executable, "-c", KILL_DRIVER, str(REPO / "src"), str(old), str(new), str(journal), str(marker),
                                  mode, str(k)], capture_output=True, text=True, timeout=120)
            if run.returncode == 0:
                break
            if run.returncode != 9:
                bad.append(f"langkah {k}: keluar {run.returncode} {run.stderr[-200:]}")
                break
            # sebelum pemulihan: tidak ada yang hilang, dan tidak ada rekaman setengah jadi yang tampak sebagai rekaman
            now_old, now_new = snapshot(old), snapshot(new)
            def has(snap, top, want_top, want):  # subpohon `top` di snap sama persis dengan `want_top` di want
                a = {key[len(top):]: v for key, v in snap.items() if key.startswith(top + "/")}
                b = {key[len(want_top):]: v for key, v in want.items() if key.startswith(want_top + "/")}
                return bool(a) and a == b
            # isi tujuan yang digantikan wajib masih ada selama setelan belum tersimpan (pemindahan belum jadi)
            kept = all(has(now_old, n, n, b_old) or has(now_new, n, n, b_old) for n in NAMES) and \
                (marker.exists() or has(now_new, CLASH, CLASH, b_new) or has(now_new, relocate.ASIDE + CLASH, CLASH, b_new))
            whole = all(has(snap, d, d, b_old) or has(snap, d, d, b_new)
                        for root, snap in ((old, now_old), (new, now_new)) for d in (p.name for p in relocate.recordings_in(root)))
            relocate.JOURNAL = journal
            active = Path(marker.read_text(encoding="utf-8")) if marker.exists() else old
            note = relocate.recover(active)
            if marker.exists():
                ok = snapshot(old) == a_old and snapshot(new) == a_new
                forward += ok
            else:
                ok = snapshot(old) == b_old and snapshot(new) == b_new
                back += ok
            ok = ok and kept and whole and not journal.exists() and relocate.recover(active) == ""
            if not ok:
                bad.append(f"langkah {k}: kept={kept} whole={whole} marker={marker.exists()} note={note!r}")
        check(f"C4 [{mode}] mati paksa di tiap langkah ({k - 1} titik): tak ada rekaman hilang atau setengah jadi; setelah dibuka lagi "
              f"{back} kembali persis seperti semula (setelan belum tersimpan), {forward} selesai penuh (setelan sudah tersimpan)",
              not bad and back + forward == k - 1 and back > 0 and forward > 0, "; ".join(bad))

    # C5: yang ditolak sebelum mulai
    base = TMP / "c5"
    relocate.JOURNAL = base / "jurnal.json"
    old, new, (b_old, b_new), _after = fixture(base)
    plan = plan_for(old, new, "salin")
    plan.free_bytes = plan.copy_bytes  # tepat seukuran: kurang dari kebutuhan + cadangan
    check("C5 ruang kosong tidak cukup: ditolak dengan angkanya", "ruang kosong di disk tujuan tidak cukup" in relocate.precheck(plan), relocate.precheck(plan))
    with relocate.busy(old / NAMES[0], "transkrip"):
        reason = relocate.precheck(plan_for(old, new, "rename"))
    check("C5 transkrip masih jalan di rekaman yang akan dipindah: ditolak", "transkrip" in reason and NAMES[0] in reason, reason)
    with relocate.busy(new / CLASH, "membuat full.mp4"):
        reason = relocate.precheck(plan_for(old, new, "rename"))
    check("C5 pekerjaan masih jalan di folder yang akan diganti: ditolak", "full.mp4" in reason, reason)
    try:
        relocate.move(plan)
        got = "jalan"
    except relocate.MoveError as e:
        got = str(e)
    check("C5 move() menolak rencana itu dan tidak mengubah apa pun", "ruang kosong" in got and snapshot(old) == b_old and snapshot(new) == b_new, got)
    base = TMP / "c5b"
    old, new = base / "lama", base / "baru"
    rec(old, NAMES[0], "x")
    new.mkdir()
    (new / NAMES[0]).write_text("berkas, bukan folder", encoding="utf-8")
    check("C5 nama sama di tujuan ternyata berkas: ditolak", "bukan folder" in relocate.plan_move(old, new).blocked, relocate.plan_move(old, new).blocked)
    inner = old / NAMES[0] / "sub-baru"
    inner.mkdir()
    check("C5 folder baru di dalam sebuah rekaman: ditolak", "di dalam rekaman" in relocate.plan_move(old, inner).blocked, relocate.plan_move(old, inner).blocked)
    base = TMP / "c5c"
    old = base / "induk" / "meetrec"
    rec(old, "meetrec", "nama rekaman = nama folder lama")
    check("C5 rekaman bernama sama dengan folder lama, tujuan = induknya: ditolak (tidak menghapus folder lama)",
          "menghapus folder lama" in relocate.plan_move(old, base / "induk").blocked, relocate.plan_move(old, base / "induk").blocked)

    # C6: lewat jendela Pengaturan sungguhan (pertanyaan asli, jendela progres asli)
    def click(label: str, seen: dict):
        """Tekan tombol `label` di kotak pertanyaan yang sedang terbuka, dan catat isinya."""
        tries = [0]

        def go():
            box = app.activeModalWidget()
            if not isinstance(box, QMessageBox):
                tries[0] += 1
                return QTimer.singleShot(20, go) if tries[0] < 200 else None
            seen.update(text=box.text(), info=box.informativeText(), buttons=[b.text() for b in box.buttons()])
            next(b for b in box.buttons() if b.text() == label).click()
        QTimer.singleShot(20, go)

    base = TMP / "c6"
    relocate.JOURNAL = base / "jurnal.json"
    old, new, (b_old, b_new), (a_old, a_new) = fixture(base)
    paths.store_root(s, old)

    def simpan(folder: Path, label: str, uploads=None):
        seen: dict = {}
        dlg = ui.SettingsDialog(s, uploads=uploads)
        dlg.general.out_dir.setText(str(folder))
        click(label, seen)
        dlg.save.click()
        return dlg, seen

    dlg, seen = simpan(new, "Tidak")
    total = relocate.human(sum(len(v) for key, v in b_old.items() if v and key.split("/")[0] in NAMES))
    expect("C6 pertanyaan asli", seen.get("text"), f"Pindahkan 3 rekaman ({total}) ke folder baru?")
    expect("C6 hanya dua tombol", sorted(seen.get("buttons", [])), ["Tidak", "Ya, pindahkan"])
    check("C6 pertanyaan menyebut nama yang isinya akan diganti", CLASH in seen.get("info", "") and "DIGANTI" in seen.get("info", ""), seen.get("info", "").replace("\n", " | "))
    check("C6 Tidak: jendela tetap terbuka, setelan dan kedua folder tidak berubah", dlg.result() != int(QDialog.DialogCode.Accepted)
          and paths.recordings_root() == old and snapshot(old) == b_old and snapshot(new) == b_new, dlg.general.out_hint.text())

    class BusyUploads:
        def busy(self):
            return ["upload berjalan"]

    dlg, _ = simpan(new, "Ya, pindahkan", uploads=BusyUploads())
    check("C6 Ya saat ada upload/unduhan cloud berjalan: ditolak, tidak ada yang berubah", "upload atau unduhan cloud" in dlg.general.out_hint.text()
          and paths.recordings_root() == old and snapshot(old) == b_old and snapshot(new) == b_new, dlg.general.out_hint.text())

    def fail_at_rename(label):
        if label == "rename" and (new / NAMES[0]).exists():  # rekaman pertama sudah pindah, yang kedua (penggantian) gagal
            raise OSError(13, "Permission denied")

    relocate._step = fail_at_rename
    dlg, _ = simpan(new, "Ya, pindahkan")
    relocate._step = no_step
    check("C6 Ya, lalu gagal di tengah penggantian: jendela tetap terbuka dengan alasannya", dlg.result() != int(QDialog.DialogCode.Accepted)
          and "Permission denied" in dlg.general.out_hint.text() and "Tidak ada rekaman yang berpindah" in dlg.general.out_hint.text(), dlg.general.out_hint.text())
    check("C6 ...setelan tetap folder lama; kedua folder persis seperti semula (isi tujuan dikembalikan)",
          paths.recordings_root() == old and snapshot(old) == b_old and snapshot(new) == b_new)
    dlg, _ = simpan(new, "Ya, pindahkan")
    check("C6 Ya tanpa gangguan: Simpan diterima, setelan = folder baru", dlg.result() == int(QDialog.DialogCode.Accepted) and paths.recordings_root() == new,
          dlg.moved_message)
    check("C6 ...rekaman pindah, isi bernama sama diganti rekaman dari folder lama", snapshot(old) == a_old and snapshot(new) == a_new)
    check("C6 ...ringkasannya menyebut penggantian", "3 rekaman dipindah" in dlg.moved_message and "1 di antaranya menggantikan" in dlg.moved_message, dlg.moved_message)

    # C7: aplikasi mati di tengah pemindahan, lalu panel dibuka lagi
    base = TMP / "c7"
    old, new, (b_old, b_new), _after = fixture(base)
    journal = base / "jurnal.json"
    labels: list = []
    relocate._step = labels.append
    relocate.JOURNAL = TMP / "c7-hitung.json"
    probe_old, probe_new, _b, _a = fixture(TMP / "c7-hitung")
    relocate.move(plan_for(probe_old, probe_new, "rename"))
    relocate._step = no_step
    k = [i for i, x in enumerate(labels, start=1) if x == "rename"][1]  # tepat sebelum rename rekaman kedua: isi tujuan sudah disisihkan
    run = subprocess.run([sys.executable, "-c", KILL_DRIVER, str(REPO / "src"), str(old), str(new), str(journal), str(base / "m"), "rename", str(k)],
                         capture_output=True, text=True, timeout=120)
    check("C7 proses mati tepat di tengah penggantian (isi tujuan sudah disisihkan, rekaman lama belum masuk)",
          run.returncode == 9 and (new / (relocate.ASIDE + CLASH)).exists() and not (new / CLASH).exists() and (new / NAMES[0]).exists(), f"keluar={run.returncode}")
    expect("C7 daftar rekaman tidak menampilkan folder sisihan", [p.name for p, _ in paths.list_recordings(new)], ["2026-06-01_09-00-00", "2026-05-05_09-00-00"])
    relocate.JOURNAL = journal
    paths.store_root(s, old)
    panel = ui.Panel()
    check("C7 panel dibuka lagi: pemindahan terputus dibatalkan, kedua folder persis seperti semula", snapshot(old) == b_old and snapshot(new) == b_new
          and not journal.exists(), panel.status.text())
    check("C7 panel memberi tahu", "sudah dibatalkan" in panel.status.text(), panel.status.text())

    # C8: disk kedua sungguhan (disk image APFS dipasang sementara)
    with second_disk(96) as disk:
        if disk is None:
            print("LEWAT  C8 disk kedua sungguhan: hdiutil tidak tersedia di OS ini")
        else:
            base = TMP / "c8"
            relocate.JOURNAL = base / "jurnal.json"
            old, new, _before, (a_old, a_new) = fixture(base, new=disk / "rekaman")
            plan = relocate.plan_move(old, new)
            check("C8 folder baru di disk lain terdeteksi: semua rekaman lewat jalur salin", all(i.copy for i in plan.items),
                  f"st_dev lama={old.stat().st_dev} baru={new.stat().st_dev}")
            paths.store_root(s, old)
            dlg, seen = simpan(new, "Ya, pindahkan")
            check("C8 pertanyaan menyebut disk lain dan ruang kosongnya", "disk lain" in seen.get("info", ""), seen.get("info", "").replace("\n", " | "))
            check("C8 pindah ke disk lain lewat jendela Pengaturan: berhasil, setelan = folder baru",
                  dlg.result() == int(QDialog.DialogCode.Accepted) and paths.recordings_root() == new, dlg.moved_message or dlg.general.out_hint.text())
            check("C8 isi di disk lain sama persis; folder lama tinggal yang bukan rekaman; tanpa sisa tersembunyi",
                  snapshot(new) == a_new and snapshot(old) == a_old)
    with second_disk(24) as disk:
        if disk is not None:
            base = TMP / "c8-penuh"
            relocate.JOURNAL = base / "jurnal.json"
            old, new, (b_old, b_new), _after = fixture(base, new=disk / "rekaman", mb=12)  # 3 x 12 MB ke disk 24 MB
            plan = relocate.plan_move(old, new)
            check("C8 disk tujuan terlalu kecil: ditolak sebelum menyalin, dengan angkanya", "tidak cukup" in relocate.precheck(plan), relocate.precheck(plan))
            plan.free_bytes = 10 ** 12  # pengecekan ruang dilewati dengan sengaja: disk benar-benar penuh di tengah menyalin
            try:
                relocate.move(plan)
                got = "jalan"
            except relocate.MoveError as e:
                got = str(e)
            check("C8 disk penuh sungguhan di tengah menyalin: gagal dengan galat OS", "No space left" in got, got)
            check("C8 ...folder lama utuh; disk tujuan persis seperti semula (isi bernama sama tidak tersentuh, tanpa salinan sementara)",
                  snapshot(old) == b_old and snapshot(new) == b_new and not relocate.JOURNAL.exists())
    relocate.JOURNAL = TMP / "jurnal-utama.json"


def uji_temuan(app, s, QDialog, QTimer) -> None:
    """D. Temuan fase testing: tiap butir gagal di kode sebelum perbaikannya."""
    from PySide6.QtCore import QObject, QSettings

    from meetrec import paths, relocate, settings as settings_mod

    print("\n== D. Temuan fase testing ==")
    no_step, real_ask = relocate._step, settings_mod.ask_move

    def forced_copy(old: Path, new: Path) -> "relocate.Plan":
        plan = relocate.plan_move(old, new)
        for i in plan.items:
            i.copy = True
        return plan

    # D1: jendela Buat transkrip yang sudah ditutup tidak boleh mematikan aplikasi saat transkrip berikutnya jalan
    code, out = run_driver(GC_DRIVER)
    check("D1 jendela Buat transkrip ditutup lalu pengumpul sampah jalan di thread kerja: aplikasi tetap hidup",
          code == 0 and "SELAMAT" in out, f"keluar={code} {out.strip().splitlines()[-1] if out.strip() else ''}")
    check("D1 ...dan jendela yang sudah ditutup dibebaskan di thread Qt, tanpa menunggu pengumpul sampah",
          "HIDUP 0" in out, next((x for x in out.splitlines() if x.startswith("HIDUP")), "tidak ada baris HIDUP"))

    # D2: dua proses meetrec. Proses lain sedang memindah; proses ini dibuka (pemulihan) dan mencoba memindah.
    base = TMP / "d2"
    journal = base / "jurnal.json"
    old, new, (b_old, b_new), (a_old, a_new) = fixture(base)
    child = subprocess.Popen([sys.executable, "-c", HOLD_DRIVER, str(REPO / "src"), str(old), str(new), str(journal), str(base)])
    t0 = time.monotonic()
    while not (base / "ditahan").exists() and child.poll() is None and time.monotonic() - t0 < 60:
        time.sleep(0.01)
    relocate.JOURNAL = journal
    try:
        note = repr(relocate.recover(old))
    except Exception as e:  # noqa: BLE001
        note = f"galat: {e!r}"
    check("D2 proses lain sedang memindah: pemulihan di proses ini tidak menyentuh apa pun",
          note == "''" and journal.exists() and all((new / n / "meta.json").is_file() and (old / n / "meta.json").is_file() for n in NAMES), note)
    try:
        relocate.move(relocate.plan_move(old, new))
        got = "jalan"
    except Exception as e:  # noqa: BLE001
        got = str(e)
    check("D2 ...dan pemindahan kedua ditolak", "sedang berjalan" in got, got)
    (base / "lanjut").write_text("x")
    code = child.wait(60)
    check("D2 proses pertama selesai: semua rekaman lengkap di folder baru, tidak ada yang hilang",
          code == 0 and snapshot(new) == a_new and snapshot(old) == a_old and (base / "setelan").exists() and not journal.exists(),
          f"keluar={code}; di folder baru: {sorted(k for k in snapshot(new) if k.endswith('/') and '/' not in k[:-1])}")

    # D3: proses mati di tengah penggantian di disk lain, lalu disk itu dicabut sebelum aplikasi dibuka lagi
    with second_disk(160) as disk:  # ruang kosong harus di atas batas aman 64 MiB
        if disk is None:
            print("LEWAT  D3 disk tujuan dicabut: hdiutil tidak tersedia di OS ini")
        else:
            labels: list = []
            relocate._step, relocate.JOURNAL = labels.append, TMP / "d3-hitung.json"
            p_old, p_new, _b, _a = fixture(TMP / "d3-hitung")
            relocate.move(forced_copy(p_old, p_new))  # urutan langkah jalur salin = urutan di disk lain sungguhan
            relocate._step = no_step
            k = [i for i, x in enumerate(labels, start=1) if x == "rename"][1]
            base = TMP / "d3"
            journal = base / "jurnal.json"
            old, new, (b_old, b_new), _after = fixture(base, new=disk / "rekaman")
            run = subprocess.run([sys.executable, "-c", KILL_DRIVER, str(REPO / "src"), str(old), str(new), str(journal), str(base / "m"), "rename", str(k)],
                                 capture_output=True, text=True, timeout=120)
            check("D3 proses mati di tengah penggantian di disk lain (isi tujuan sudah disisihkan)",
                  run.returncode == 9 and (new / (relocate.ASIDE + CLASH)).exists() and not (new / CLASH).exists(),
                  f"keluar={run.returncode} {run.stderr.strip().splitlines()[-1] if run.stderr.strip() else ''}")
            subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(disk)], capture_output=True, timeout=120)
            relocate.JOURNAL = journal
            try:
                got = relocate.recover(old)
            except relocate.MoveError as e:
                got = f"MoveError: {e}"
            check("D3 disk tujuan dicabut lalu aplikasi dibuka: pemulihan ditunda, catatannya tetap ada, folder lama utuh",
                  got.startswith("MoveError") and "tidak terjangkau" in got and journal.exists() and snapshot(old) == b_old, got)
            try:
                relocate.move(relocate.plan_move(old, TMP / "d3-hitung" / "lama"))
                got = "jalan"
            except relocate.MoveError as e:
                got = str(e)
            check("D3 ...dan selama itu folder penyimpanan tidak bisa diganti (catatan lama tidak tertimpa)", "tidak terjangkau" in got and journal.exists(), got)
            subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(disk), str(disk.parent / "img.dmg")],
                           check=True, capture_output=True, timeout=120)
            try:
                note = relocate.recover(old)
            except relocate.MoveError as e:
                note = f"MoveError: {e}"
            check("D3 disk dipasang lagi: pemindahan dibatalkan, kedua folder persis seperti semula",
                  "sudah dibatalkan" in note and snapshot(old) == b_old and snapshot(new) == b_new and not journal.exists(), note)

            # disk tujuan hilang di tengah rename, di proses yang sama (kabel tercabut selagi jendela progres terbuka)
            seen: list = []

            def yank(label: str) -> None:
                seen.append(label)
                if seen.count("rename") == 2 and label == "rename":
                    subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(disk)], capture_output=True, timeout=120)

            relocate._step = yank
            try:
                relocate.move(relocate.plan_move(old, new))
                got = "jalan"
            except relocate.MoveError as e:
                got = f"MoveError(stuck={len(e.stuck)}): {e}"
            except Exception as e:  # noqa: BLE001
                got = repr(e)
            relocate._step = no_step
            check("D3 disk tujuan hilang di tengah rename: pemindahan gagal, catatannya dibiarkan, folder lama utuh",
                  got.startswith("MoveError(stuck=3)") and "tidak terjangkau" in got and journal.exists() and snapshot(old) == b_old, got)
            subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(disk), str(disk.parent / "img.dmg")],
                           check=True, capture_output=True, timeout=120)
            try:
                note = relocate.recover(old)
            except relocate.MoveError as e:
                note = f"MoveError: {e}"
            check("D3 ...disk dipasang lagi: dibatalkan, kedua folder persis seperti semula",
                  "sudah dibatalkan" in note and snapshot(old) == b_old and snapshot(new) == b_new and not journal.exists(), note)

    # D4: setelan folder baru tidak bisa disimpan -> pemindahan dikembalikan, bukan selesai dengan setelan lama
    base = TMP / "d4"
    relocate.JOURNAL = base / "jurnal.json"
    old, new, (b_old, b_new), _after = fixture(base)
    paths.store_root(s, old)
    settings_mod.ask_move = lambda parent, plan: True
    mode = TMP.stat().st_mode
    os.chmod(TMP, 0o555)  # berkas setelan uji ada langsung di TMP: tidak bisa ditulis ulang
    try:
        s2 = QSettings("meetrec", "meetrec")  # objek sendiri: status galat QSettings menempel per objek
        try:
            paths.commit_root(s2, new)
            got = "tersimpan"
        except Exception as e:  # noqa: BLE001
            got = f"{type(e).__name__}: {e}"
        check("D4 setelan tidak bisa ditulis: penyimpanan melempar, nilai yang berlaku tetap folder lama",
              got.startswith("OSError") and paths.recordings_root(s2) == old, got)
        try:
            ok, msg = settings_mod.change_root(None, QSettings("meetrec", "meetrec"), new)
        except Exception as e:  # noqa: BLE001
            ok, msg = None, repr(e)
        check("D4 pindah saat setelan tidak bisa disimpan: dibatalkan utuh, kedua folder persis seperti semula",
              ok is False and "setelan" in msg and snapshot(old) == b_old and snapshot(new) == b_new and not relocate.JOURNAL.exists(), msg)
    finally:
        os.chmod(TMP, mode)
    expect("D4 setelah itu setelan tetap folder lama", paths.recordings_root(), old)

    # D5: folder lama ada tetapi tidak bisa dibaca -> tidak boleh terbaca sebagai "kosong"
    base = TMP / "d5"
    old, new, (b_old, b_new), _after = fixture(base)
    paths.store_root(s, old)
    os.chmod(old, 0)
    try:
        try:
            ok, msg = settings_mod.change_root(None, s, new)
        except Exception as e:  # noqa: BLE001
            ok, msg = None, repr(e)
    finally:
        os.chmod(old, 0o755)
    check("D5 folder lama tidak bisa dibaca: folder tidak diganti (rekaman tidak ditinggal diam-diam)",
          ok is False and "tidak bisa dibaca" in msg and paths.recordings_root() == old and snapshot(new) == b_new, msg)

    # D6: Batal hanya berlaku sampai rename dimulai, dan jendelanya tidak mengaku membatalkan sesudah itu
    base = TMP / "d6"
    relocate.JOURNAL = base / "jurnal.json"
    old, new, (b_old, b_new), _after = fixture(base)
    calls: list = []
    try:
        relocate.move(relocate.plan_move(old, new), cancelled=lambda: bool(calls.append("selama")), last_chance=lambda: not calls.append("terakhir"))
        got = "jalan"
    except relocate.Cancelled:
        got = "Cancelled"
    except Exception as e:  # noqa: BLE001
        got = repr(e)
    check("D6 Batal di kesempatan terakhir (tepat sebelum rename): dibatalkan, tidak ada yang berubah",
          got == "Cancelled" and calls == ["terakhir"] and snapshot(old) == b_old and snapshot(new) == b_new, f"{got} {calls}")
    try:
        d = settings_mod.MoveDialog(None, relocate.plan_move(old, new), s)
        passed = d._last_chance()
        d.reject()
        got = (passed, d._stop, d.cancel_btn.isEnabled(), d.label.text())
        d2 = settings_mod.MoveDialog(None, relocate.plan_move(old, new), s)
        d2.reject()
        got2 = (d2._last_chance(), d2.label.text())
    except Exception as e:  # noqa: BLE001
        got, got2 = (repr(e),), (repr(e),)
    check("D6 jendela: Batal setelah rename dimulai tidak dicatat dan tidak mengaku membatalkan",
          got[:3] == (False, False, False) and "tidak bisa dibatalkan" in got[3] and "Membatalkan" not in got[3], str(got))
    check("D6 jendela: Batal sebelum itu = pemindahan dibatalkan", got2[0] is True and "Membatalkan" in got2[-1], str(got2))
    d = d2 = None

    # D11: jendela pemindahan yang sudah selesai tidak boleh menunggu pengumpul sampah (yang bisa jalan di thread kerja)
    import gc
    import weakref

    import shiboken6

    was = gc.isenabled()
    gc.disable()
    try:
        d = settings_mod.MoveDialog(None, relocate.plan_move(old, new), s)
        ran = d.run() or d.error
        owned = [type(o).__name__ for o in d.findChildren(QObject) if shiboken6.ownedByPython(o)]
        ref = weakref.ref(d)
        d = None
        got = (ran, owned, ref() is None)
    except Exception as e:  # noqa: BLE001
        got = (repr(e),)
    finally:
        gc.enable() if was else None
    check("D11 jendela pemindahan selesai: dibebaskan di thread Qt saat itu juga, tanpa anak milik Python",
          got == (True, [], True), f"(berhasil, anak milik Python, sudah bebas) = {got}")
    paths.store_root(s, old)

    # D7: isi folder lama berubah selagi pertanyaan terbuka -> rencana yang disetujui sudah tidak berlaku
    base = TMP / "d7"
    relocate.JOURNAL = base / "jurnal.json"
    old, new, (b_old, b_new), _after = fixture(base)
    paths.store_root(s, old)

    def ask_and_add(parent, plan):
        rec(old, "2026-06-09_09-00-00", "muncul-selagi-ditanya")  # mis. unduhan cloud selesai
        return True

    settings_mod.ask_move = ask_and_add
    ok, msg = settings_mod.change_root(None, s, new)
    check("D7 rekaman baru muncul selagi pertanyaan terbuka: tidak jadi pindah, diminta menekan Simpan lagi",
          ok is False and "berubah selagi pertanyaan" in msg and paths.recordings_root() == old and snapshot(new) == b_new
          and all((old / n).is_dir() for n in (*NAMES, "2026-06-09_09-00-00")), msg)
    settings_mod.ask_move = real_ask

    # D8: aplikasi diminta keluar selagi jendela pemindahan terbuka
    code, out = run_driver(QUIT_DRIVER)
    line = next((x[6:] for x in out.splitlines() if x.startswith("HASIL ")), "{}")
    res = json.loads(line)
    check("D8 aplikasi diminta keluar (app.quit) di tengah pemindahan: hasilnya utuh di satu sisi dan laporannya cocok",
          code == 0 and "exc" not in res and res.get("journal") is False
          and ((res.get("ok") is True and res.get("utuh_baru")) or (res.get("ok") is False and res.get("utuh_lama"))), f"keluar={code} {line[:160]}")

    # D9: catatan pemindahan tidak bisa dihapus -> pemulihan tetap selesai, dengan pesan biasa
    base = TMP / "d9"
    notes = base / "catatan"
    notes.mkdir(parents=True)
    relocate.JOURNAL = notes / "jurnal.json"
    old, new, (b_old, b_new), _after = fixture(base)
    relocate.recover(old)
    relocate._write_journal(relocate.plan_move(old, new), "salin")  # seolah proses mati saat menyalin
    os.chmod(notes, 0o555)
    try:
        try:
            got = relocate.recover(old)
        except Exception as e:  # noqa: BLE001
            got = repr(e)
    finally:
        os.chmod(notes, 0o755)
    check("D9 catatan pemindahan tidak bisa dihapus: pemulihan selesai dengan pesan biasa, kedua folder utuh",
          "sudah dibatalkan" in got and snapshot(old) == b_old and snapshot(new) == b_new, got)
    relocate.recover(old)
    check("D9 ...dan catatannya terhapus di pemulihan berikutnya", not relocate.JOURNAL.exists())

    # D10: folder baru = folder lama lewat jalur lain yang tidak terlihat `samefile` (folder jaringan terpasang dua kali)
    base = TMP / "d10"
    relocate.JOURNAL = base / "jurnal.json"
    old, alias = base / "lama", base / "jalur-kedua"
    for i, n in enumerate(NAMES):
        rec(old, n, f"lama-{i}")
    os.symlink(old, alias)
    before = snapshot(old)
    real_samefile = os.path.samefile
    os.path.samefile = lambda a, b: False
    try:
        try:
            relocate.move(forced_copy(old, alias))
            got = "jalan"
        except Exception as e:  # noqa: BLE001
            got = str(e)
        seen = getattr(relocate, "aliased", lambda a, b: None)(old, alias)
    finally:
        os.path.samefile = real_samefile
    check("D10 folder baru ternyata folder lama lewat jalur lain: ditolak, tidak ada rekaman yang hilang",
          seen is True and "folder yang sama" in got and snapshot(old) == before, f"{got} | rekaman tersisa: {[p.name for p in relocate.recordings_in(old)]}")
    relocate.JOURNAL = TMP / "jurnal-utama.json"


def main() -> int:
    from PySide6.QtCore import QEventLoop, QSettings, QTimer
    from PySide6.QtWidgets import QApplication, QDialog

    real_before = real_settings()
    app = QApplication.instance() or QApplication(sys.argv)

    import meetrec
    from meetrec import cli, paths, player, relocate, remoteasr, settings as settings_mod, speakerdata, transcript, ui

    relocate.JOURNAL = TMP / "jurnal-utama.json"  # catatan pemindahan asli (~/.meetrec) tidak disentuh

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
    answers: dict = {"ya": True, "plans": []}

    def fake_ask(parent, plan):  # pertanyaan "Pindahkan N rekaman?" dijawab uji, bukan orang
        answers["plans"].append(plan)
        return answers["ya"]

    real_ask, settings_mod.ask_move = settings_mod.ask_move, fake_ask
    real_list = player.RecordingsWindow
    player.RecordingsWindow = lambda root, **kw: real_list(root, cache_dir=TMP / "thumbs", **kw)  # cache gambar asli tidak disentuh

    expect("A1 setelan kosong -> folder bawaan", paths.recordings_root(), default)
    lama, baru, ketiga = TMP / "rekaman-lama", TMP / "disk lain" / "rekaman-baru", TMP / "rekaman-ketiga"
    s.setValue(paths.OUT_SETTING, str(lama))
    expect("A2 setelan terisi -> folder itu (QSettings baru, bukan cache)", paths.recordings_root(), lama)
    r1 = make_recording(lama, "2026-01-01_10-00-00", video=True)
    r1_before = snapshot(r1)

    # A3: jendela Pengaturan menampilkan folder aktif; Simpan dengan folder baru bertanya, Ya = rekaman ikut pindah
    dlg = ui.SettingsDialog(s)
    expect("A3 Pengaturan > General menampilkan folder aktif", dlg.general.out_dir.text(), str(lama))
    dlg.general.out_dir.setText(str(baru))
    dlg.save.click()
    expect("A3 Simpan bertanya tepat sekali, menyebut 1 rekaman", [len(p.items) for p in answers["plans"]], [1])
    expect("A3 dijawab Ya: Simpan diterima", dlg.result(), int(QDialog.DialogCode.Accepted))
    dlg.store(s)
    expect("A3 setelah Simpan, folder aktif = folder baru", paths.recordings_root(), baru)
    expect("A3 rekaman lama sekarang di folder baru, isinya sama persis", snapshot(baru / r1.name), r1_before)
    check("A3 rekaman itu tidak tertinggal di folder lama", not r1.exists(), str(r1))
    check("A3 ringkasan untuk panel", dlg.moved_message.startswith("1 rekaman dipindah ke"), dlg.moved_message)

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

    # A5: jawaban Tidak = folder tidak jadi diganti (hanya dua jawaban)
    answers.update(ya=False, plans=[])
    dlg = ui.SettingsDialog(s)
    dlg.general.out_dir.setText(str(ketiga))
    dlg.save.click()
    check("A5 dijawab Tidak: Simpan tidak diterima, jendela tetap terbuka", dlg.result() != int(QDialog.DialogCode.Accepted)
          and len(answers["plans"]) == 1, f"result={dlg.result()}")
    check("A5 alasannya tampil", "Folder tidak diganti" in dlg.general.out_hint.text(), dlg.general.out_hint.text())
    expect("A5 setelan tetap folder sebelumnya", paths.recordings_root(), baru)
    expect("A5 rekaman tidak berpindah", (snapshot(baru / r1.name), list(ketiga.glob("*"))), (r1_before, []))

    # A6: panel -> perekam, daftar rekaman, pemutar, unduhan cloud memakai folder yang sama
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
    panel = ui.Panel()
    expect("A6 panel dibuka: jalur di panel = setelan", Path(panel.path_lbl.path()), baru)
    r2 = make_recording(baru, "2026-02-02_10-00-00", video=True)

    def fake_exec(self):  # user mengganti folder di Pengaturan lalu menekan Simpan
        self.general.out_dir.setText(str(ketiga))
        self.save.click()
        return self.result()

    answers.update(ya=True, plans=[])
    real_exec, ui.SettingsDialog.exec = ui.SettingsDialog.exec, fake_exec
    panel.open_settings()
    ui.SettingsDialog.exec = real_exec
    expect("A6 Simpan di Pengaturan (Ya): jalur di panel = folder baru", Path(panel.path_lbl.path()), ketiga)
    check("A6 panel menyebut jumlah yang dipindah", "2 rekaman dipindah" in panel.status.text(), panel.status.text())
    panel.start()
    expect("A6 perekam menulis ke folder baru", seen.get("session"), ketiga)
    panel.state, panel.session = "idle", None
    panel.uploads.start_download = lambda name, root: seen.update(download=Path(root)) or ""
    panel.open_player()
    win = panel._player
    expect("A6 daftar rekaman membaca folder baru", win.root, ketiga)
    expect("A6 kartu Local = dua rekaman yang ikut pindah", sorted(p.name for p in win.cards), [r1.name, r2.name])
    win.download_recording("2026-03-03_10-00-00")
    expect("A6 unduhan cloud masuk ke folder baru", seen.get("download"), ketiga)
    opened: dict = {}

    class FakePlayerWindow:
        def __init__(self, root, folder=None):
            opened["root"], opened["folder"] = Path(root), folder
            self.closed = types.SimpleNamespace(connect=lambda f: None)

        show = raise_ = activateWindow = lambda self: None

    real_player = player.PlayerWindow
    player.PlayerWindow = FakePlayerWindow
    win.open_recording(ketiga / r2.name)
    expect("A6 pemutar dibuka dengan folder induk baru", opened.get("root"), ketiga)
    win._player = None
    win.close()

    # A7: ikon folder di panel utama = pertanyaan yang sama
    keempat = TMP / "rekaman-keempat"
    keempat.mkdir()
    real_dialog, ui.QFileDialog = ui.QFileDialog, types.SimpleNamespace(getExistingDirectory=lambda *a, **kw: str(keempat))
    answers.update(ya=False, plans=[])
    panel.choose_folder()
    check("A7 ikon folder panel bertanya juga (2 rekaman)", [len(p.items) for p in answers["plans"]] == [2], str(len(answers["plans"])))
    expect("A7 dijawab Tidak: panel dan setelan tetap folder sebelumnya", (Path(panel.path_lbl.path()), paths.recordings_root()), (ketiga, ketiga))
    check("A7 panel menyebut folder tidak diganti", "Folder tidak diganti" in panel.status.text(), panel.status.text())
    expect("A7 rekaman tidak berpindah", sorted(p.name for p in ketiga.iterdir()), [r1.name, r2.name])
    answers.update(ya=True, plans=[])
    panel.choose_folder()
    expect("A7 dijawab Ya: panel dan setelan = folder pilihan", (Path(panel.path_lbl.path()), paths.recordings_root()), (keempat, keempat))
    expect("A7 rekaman ikut pindah", (sorted(p.name for p in keempat.iterdir()), list(ketiga.iterdir())), ([r1.name, r2.name], []))
    ui.QFileDialog = real_dialog
    baru = keempat  # folder aktif untuk butir berikutnya

    # A8: `meetrec player` dan `meetrec record` tanpa -o
    class FakeList:
        def __init__(self, root, uploads=None):
            opened["cli_list"] = Path(root)

        def show(self):
            pass

    player.RecordingsWindow, app_exec = FakeList, QApplication.exec
    QApplication.exec = lambda *a: 0
    player.run(None)
    expect("A8 `meetrec player` (daftar) memakai folder Pengaturan", opened.get("cli_list"), baru)
    player.run(baru / r2.name)
    expect("A8 `meetrec player <folder>` memakai folder Pengaturan sebagai induk", opened.get("root"), baru)
    QApplication.exec, player.PlayerWindow, player.RecordingsWindow = app_exec, real_player, real_list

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
        expect(f"A8 `meetrec record` {label}", seen.get("cli_record"), want)

    # A9: tombol Bawaan
    dlg = settings_mod.SettingsDialog(s)
    dlg.general.out_dir.setText(str(default))
    dlg.save.click()
    dlg.store(s)
    check("A9 folder bawaan disimpan sebagai kunci kosong", not s.contains(paths.OUT_SETTING) and paths.recordings_root() == default,
          f"contains={s.contains(paths.OUT_SETTING)} root={paths.recordings_root()}")
    expect("A9 rekaman ikut pindah ke folder bawaan", sorted(p.name for p in default.iterdir()), [r1.name, r2.name])

    settings_mod.ask_move = real_ask  # bagian C memakai kotak pertanyaan yang asli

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

    uji_pindah(app, s, QDialog, QTimer)
    uji_temuan(app, s, QDialog, QTimer)

    real_after = real_settings()
    changed = sorted(k for k in set(real_before) | set(real_after) if real_before.get(k) != real_after.get(k))
    check("setelan meetrec asli tidak berubah", not changed, f"{len(real_after)} kunci; berubah: {changed or 'tidak ada'}")
    fake.httpd.shutdown()
    shutil.rmtree(TMP, ignore_errors=True)
    failed = [n for ok, n in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} lulus, {len(failed)} gagal" + ("" if not failed else ":\n  " + "\n  ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # tanpa pembongkaran Qt saat keluar: kode keluar hanya ditentukan hasil uji
