"""Memindahkan rekaman dari folder induk lama ke yang baru (Pengaturan > Lokasi penyimpanan).

Janji modul ini: pemindahan yang gagal atau dibatalkan tidak mengubah apa pun, dan proses yang mati di
tengah jalan dipulihkan saat aplikasi dibuka lagi (`recover`). Tiap rekaman selalu utuh di satu tempat;
tidak pernah setengah di folder lama, setengah di folder baru.

Rekaman yang namanya sudah ada di folder baru MENGGANTI isi folder itu (rekaman dari folder lama yang
dipakai). Isi yang digantikan baru dibuang setelah seluruh pemindahan jadi; gagal, Batal, atau mati
sebelum itu mengembalikannya.

Urutan (`move`), dengan jurnal di `JOURNAL` yang mencatat sampai mana:
1. "salin"  - rekaman yang tujuannya di disk lain DISALIN ke nama sementara tersembunyi di folder baru
              (`.pindah-<nama>.part`), tiap berkas di-fsync dan ukurannya dicocokkan. Yang asli dan isi
              folder baru belum disentuh. Gagal atau Batal: salinan sementara dibuang.
2. "rename" - per rekaman: folder bernama sama di tujuan disisihkan (`.diganti-<nama>`), lalu salinan
              sementara (atau, bila sedisk, folder aslinya) di-rename ke nama akhir. Rename satu folder itu
              atomik. Gagal di tengah: semua rename dibalik, yang disisihkan dikembalikan.
3. `on_committed()` - pemanggil menyimpan setelan folder baru. Dari sini pemindahan dianggap jadi.
4. "selesai" - yang disisihkan dan yang asli (dari langkah 1) dihapus. Gagal menghapus tidak membatalkan
              apa pun: rekamannya sudah lengkap di folder baru, sisanya dilaporkan.

Hanya satu proses meetrec yang memindah atau memulihkan pada satu waktu (`_exclusive`).

Bebas Qt, supaya bisa diuji tanpa jendela.
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

PART = ".pindah-"       # + <nama> + ".part": salinan yang belum dipakai, di folder BARU
ASIDE = ".diganti-"     # + <nama>: isi folder baru yang digantikan, disisihkan sampai pemindahan jadi
GONE = ".terpindah-"    # + <nama>: yang asli, sudah tersalin lengkap, sedang dihapus, di folder LAMA
JOURNAL = Path.home() / ".meetrec" / "pindah-jurnal.json"
CHUNK = 4 * 1024 * 1024
SPACE_MARGIN = 64 * 1024 * 1024  # sisa minimum di disk tujuan setelah menyalin


class MoveError(Exception):
    """Pemindahan tidak jalan atau gagal; pesannya untuk manusia. Tidak ada rekaman yang berpindah,
    kecuali yang disebut di `stuck` (rename balik gagal: jurnal dibiarkan, `recover` mencoba lagi)."""

    def __init__(self, message: str, stuck: list[str] | None = None):
        super().__init__(message)
        self.stuck = stuck or []


class Cancelled(Exception):
    """User menekan Batal: tidak ada rekaman yang berpindah."""


# --- satu pemindahan pada satu waktu, juga antarproses ------------------------------------------------------
class _InProgress(Exception):
    """Proses meetrec lain sedang memindah atau memulihkan."""


@contextmanager
def _exclusive():
    """Kunci antarproses di sebelah jurnal. Tanpa ini, meetrec kedua (jendela `meetrec player`, panel kedua)
    yang dibuka saat pemindahan berjalan membaca jurnalnya sebagai pemindahan yang terputus, mengembalikan
    rekaman yang baru saja di-rename, lalu proses pertama menghapus yang asli: rekaman hilang dari dua folder.

    Kunci dilepas saat berkasnya ditutup, jadi proses yang mati tidak meninggalkan kunci. Melempar
    `_InProgress` kalau proses lain memegangnya. Kalau berkas kunci tidak bisa dibuat (folder jurnal tidak
    bisa ditulisi), jalan tanpa kunci: jurnalnya pun tidak akan bisa ditulis, jadi pemindahan berhenti di situ.
    """
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        f = open(JOURNAL.with_name(JOURNAL.name + ".kunci"), "a+b")
    except OSError:
        yield
        return
    try:
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            raise _InProgress() from e
        yield
    finally:
        f.close()


# --- rekaman yang sedang dipakai pekerjaan latar -----------------------------------------------------------
_BUSY: dict[int, tuple[Path, str]] = {}
_BUSY_LOCK = threading.Lock()


@contextmanager
def busy(folder: Path, what: str):
    """Tandai folder rekaman sedang ditulisi pekerjaan latar (transkrip, analisis, full.mp4).

    Pekerjaan itu jalan di thread yang tetap hidup setelah jendelanya ditutup; memindah atau mengganti
    foldernya di tengah jalan membuat hasilnya jatuh ke jalur yang sudah tidak ada.
    """
    key = object()
    with _BUSY_LOCK:
        _BUSY[id(key)] = (Path(folder), what)
    try:
        yield
    finally:
        with _BUSY_LOCK:
            _BUSY.pop(id(key), None)


def busy_in(root: Path) -> list[tuple[str, str]]:
    """(nama rekaman, pekerjaan) yang sedang jalan di rekaman langsung di bawah `root`."""
    with _BUSY_LOCK:
        entries = list(_BUSY.values())
    return [(f.name, what) for f, what in entries if same_folder(f.parent, root)]


# --- rencana ------------------------------------------------------------------------------------------
@dataclass
class Item:
    name: str
    src: Path
    dst: Path
    size: int       # byte
    copy: bool      # True = tujuan di disk lain: disalin lalu yang asli dihapus; False = rename
    replace: bool   # True = nama ini sudah ada di folder baru: isinya diganti rekaman ini

    @property
    def tmp(self) -> Path:
        return self.dst.parent / f"{PART}{self.name}.part"

    @property
    def aside(self) -> Path:
        return self.dst.parent / f"{ASIDE}{self.name}"

    @property
    def gone(self) -> Path:
        return self.src.parent / f"{GONE}{self.name}"

    @property
    def staged(self) -> Path:
        """Yang di-rename ke nama akhir: salinan sementara, atau (sedisk) folder aslinya."""
        return self.tmp if self.copy else self.src


@dataclass
class Plan:
    old: Path
    new: Path
    items: list[Item] = field(default_factory=list)
    free_bytes: int = 0
    blocked: str = ""  # alasan rencana ini tidak boleh dijalankan sama sekali (susunan folder yang berbahaya)

    @property
    def total_bytes(self) -> int:
        return sum(i.size for i in self.items)

    @property
    def copy_bytes(self) -> int:
        return sum(i.size for i in self.items if i.copy)

    @property
    def replaced(self) -> list[str]:
        """Nama rekaman yang sudah ada di folder baru dan isinya akan diganti."""
        return [i.name for i in self.items if i.replace]


@dataclass
class Result:
    moved: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)    # dari `moved`: yang menggantikan isi folder bernama sama
    leftovers: list[Path] = field(default_factory=list)  # sisa yang tidak bisa dihapus (rekamannya sudah lengkap di folder baru)


def same_folder(a: Path, b: Path) -> bool:
    a, b = Path(a).expanduser(), Path(b).expanduser()
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def aliased(old: Path, new: Path) -> bool:
    """True kalau `old` dan `new` ternyata folder yang SAMA walau jalur dan nomor disknya berbeda (satu folder
    jaringan yang terpasang dua kali): `samefile` tidak melihatnya, dan memindah "ke" sana menghapus rekamannya.
    Dibuktikan dengan berkas penanda: ditulis di `old`, dicari di `new`."""
    name = f".meetrec-sama-{os.getpid()}-{time.time_ns()}"
    marker = Path(old) / name
    try:
        marker.write_bytes(b"")
    except OSError:
        return False  # folder lama tidak ada atau tidak bisa ditulisi: tidak ada yang bisa dipindah dari sana
    try:
        return os.path.lexists(Path(new) / name)
    finally:
        try:
            marker.unlink()
        except OSError:
            pass


def _inside(path: Path, parent: Path) -> bool:
    """`path` sama dengan `parent` atau ada di dalamnya (jalur nyata, simlink diikuti)."""
    p, q = os.path.realpath(path), os.path.realpath(parent)
    return p == q or p.startswith(q.rstrip(os.sep) + os.sep)


def recordings_in(root: Path, strict: bool = False) -> list[Path]:
    """Rekaman selesai langsung di bawah `root`: subfolder yang punya meta.json (ditulis saat Stop).

    Folder tanpa meta.json (sedang direkam, sisa crash, atau bukan rekaman) dan folder tersembunyi
    (nama sementara modul ini) tidak dihitung, jadi tidak pernah ikut dipindah.
    `strict`: folder yang ada tetapi tidak bisa dibaca melempar `OSError`, bukan terbaca sebagai kosong.
    """
    root = Path(root)
    try:
        dirs = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith("."))
    except (FileNotFoundError, NotADirectoryError):
        return []  # folder itu tidak ada: tidak ada rekaman di sana
    except OSError:
        if strict:
            raise
        return []
    return [d for d in dirs if (d / "meta.json").is_file()]


def _size(folder: Path) -> int:
    return sum(os.lstat(os.path.join(d, n)).st_size for d, _dirs, names in os.walk(folder) for n in names)


def plan_move(old: Path, new: Path) -> Plan:
    """Apa yang akan terjadi kalau rekaman di `old` dipindah ke `new` (yang sudah ada). Tidak mengubah apa pun.
    Folder lama yang ada tetapi tidak bisa dibaca melempar `OSError`: kalau terbaca sebagai kosong, folder
    penyimpanan akan berganti diam-diam dan rekamannya tertinggal tanpa ditanya."""
    old, new = Path(old).expanduser(), Path(new).expanduser()
    plan = Plan(old, new)
    if same_folder(old, new):
        return plan
    new_dev = new.stat().st_dev
    for d in recordings_in(old, strict=True):
        dst = new / d.name
        exists = os.path.lexists(dst)
        if exists and (dst.is_symlink() or not dst.is_dir()):
            plan.blocked = f"'{d.name}' di folder baru bukan folder, jadi isinya tidak bisa diganti. Pindahkan atau ganti namanya dulu."
        elif _inside(new, d):
            plan.blocked = f"folder baru ada di dalam rekaman '{d.name}'. Pilih folder di luar rekaman."
        elif exists and _inside(old, dst):
            plan.blocked = (f"rekaman '{d.name}' bernama sama dengan folder yang memuat folder lama; "
                            "menggantinya akan menghapus folder lama. Ganti nama rekaman itu dulu.")
        plan.items.append(Item(d.name, d, dst, _size(d), copy=d.stat().st_dev != new_dev, replace=exists))
    plan.free_bytes = shutil.disk_usage(new).free
    return plan


def human(n: int) -> str:
    for unit, div in (("GB", 1e9), ("MB", 1e6)):
        if n >= div:
            return f"{n / div:.1f} {unit}"
    return f"{n / 1e3:.0f} kB"


def precheck(plan: Plan) -> str:
    """"" kalau pemindahan boleh dimulai, selain itu alasannya (susunan folder, pekerjaan latar, ruang disk)."""
    if plan.blocked:
        return plan.blocked
    stale = [str(i.aside) for i in plan.items if os.path.lexists(i.aside)]
    if stale:
        return f"ada sisa pemindahan lama di folder baru ({', '.join(stale)}). Periksa isinya, pindahkan atau hapus, lalu coba lagi."
    names, replaced = {i.name for i in plan.items}, set(plan.replaced)
    running = [(n, what) for n, what in busy_in(plan.old) if n in names] + \
              [(n, what) for n, what in busy_in(plan.new) if n in replaced]
    if running:
        return ("masih ada pekerjaan yang menulis ke rekaman: " + ", ".join(f"{n} ({what})" for n, what in running)
                + ". Tunggu sampai selesai, lalu coba lagi.")
    need = plan.copy_bytes
    if need and need + SPACE_MARGIN > plan.free_bytes:
        return (f"ruang kosong di disk tujuan tidak cukup: perlu {human(need)} untuk menyalin, "
                f"tersedia {human(plan.free_bytes)}.")
    return ""


# --- jurnal -------------------------------------------------------------------------------------------
def _step(label: str) -> None:
    """Dipanggil tepat sebelum tiap perubahan di disk. Kosong; uji menggantinya untuk menyuntikkan
    gagal atau mematikan proses di langkah tertentu."""


def _write_journal(plan: Plan, phase: str) -> None:
    doc = {"old": str(plan.old), "new": str(plan.new), "phase": phase,
           "items": [{"name": i.name, "copy": i.copy, "replace": i.replace} for i in plan.items]}
    _step(f"jurnal-{phase}")
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    part = JOURNAL.with_name(JOURNAL.name + ".part")
    with open(part, "w", encoding="utf-8") as f:
        json.dump(doc, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, JOURNAL)  # atomik: jurnal selalu versi lama yang utuh atau versi baru yang utuh


def _read_journal() -> tuple[Plan, str] | None:
    try:
        doc = json.loads(JOURNAL.read_text(encoding="utf-8"))
        old, new = Path(doc["old"]), Path(doc["new"])
        items = [Item(str(i["name"]), old / str(i["name"]), new / str(i["name"]), 0, bool(i["copy"]), bool(i["replace"]))
                 for i in doc["items"]]
        return Plan(old, new, items), str(doc["phase"])
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise MoveError(f"catatan pemindahan {JOURNAL} tidak terbaca ({e}); periksa kedua folder, lalu hapus berkas itu") from e


def _drop_journal() -> None:
    try:
        JOURNAL.unlink()
    except OSError:
        pass  # tidak bisa dihapus sekarang: `recover` berikutnya mengulang langkahnya (aman diulang) lalu menghapusnya


def _undo(plan: Plan, renaming: bool) -> list[str]:
    """Kembalikan keadaan sebelum pemindahan, dari apa yang ADA di disk (boleh dipanggil berulang).

    `renaming` False = pemindahan berhenti saat masih menyalin: belum ada rename, cukup buang salinan.
    Urutan maju per rekaman: [folder baru -> `.diganti-`] lalu [salinan/asli -> folder baru]. Jadi:
    `.diganti-` ada = nama akhir (kalau ada) berisi rekaman yang dipindah, bukan isi semula; dan untuk
    rekaman tanpa penggantian, nama akhir ada + salinan/asli tidak ada = rename-nya sudah terjadi.
    Mengembalikan nama rekaman yang tidak bisa dikembalikan.
    """
    stuck = []
    for it in reversed(plan.items):
        try:
            if not renaming:
                pass
            elif it.replace:
                if os.path.lexists(it.aside):
                    if os.path.lexists(it.dst):
                        os.rename(it.dst, it.staged)
                    os.rename(it.aside, it.dst)
            elif os.path.lexists(it.dst) and not os.path.lexists(it.staged):
                os.rename(it.dst, it.staged)
        except OSError:
            stuck.append(it.name)
            continue
        if it.copy:
            shutil.rmtree(it.tmp, ignore_errors=True)  # hanya salinan; yang asli masih di folder lama
    return stuck


def _finish(plan: Plan) -> list[Path]:
    """Pemindahan sudah jadi: buang yang disisihkan dan yang asli. Mengembalikan sisa yang tidak bisa dihapus."""
    left = []
    for it in plan.items:
        doomed = [it.aside] if it.replace else []
        if it.copy:
            try:
                if os.path.lexists(it.src):
                    _step("hapus-asal")
                    os.rename(it.src, it.gone)  # langsung tidak lagi tampak sebagai rekaman
            except OSError:
                left.append(it.src)
            doomed.append(it.gone)
        for p in doomed:
            try:
                if os.path.lexists(p):
                    _step("buang")
                    shutil.rmtree(p)
            except OSError:
                left.append(p)
    return left


def _away(plan: Plan) -> str:
    """"" kalau kedua folder terjangkau; selain itu pesan penundaan. Rename sudah dimulai + folder tidak
    terjangkau = keadaannya tidak bisa diperiksa, jadi tidak boleh dianggap beres."""
    away = [str(p) for p in (plan.old, plan.new) if not p.is_dir()]
    if not away:
        return ""
    return (f"pemindahan rekaman dari {plan.old} ke {plan.new} terputus, dan {' dan '.join(away)} sekarang tidak terjangkau. "
            "Sambungkan lagi disknya lalu buka meetrec: pemindahan itu dibereskan saat itu, dan sampai saat itu folder "
            f"penyimpanan tidak bisa diganti. Kalau folder itu tidak akan kembali, hapus {JOURNAL}.")


def recover(active_root: Path | None = None) -> str:
    """Bereskan pemindahan yang terputus (proses mati di tengah jalan). "" = tidak ada yang perlu dibereskan.

    Pemindahan dianggap JADI kalau jurnal sudah "selesai" atau setelan folder (`active_root`) sudah menunjuk
    folder baru: sisanya dibuang. Selain itu pemindahan DIBATALKAN: semua kembali seperti sebelum dimulai.
    Dipanggil saat aplikasi dibuka dan sebelum pemindahan berikutnya.

    Tidak menyentuh apa pun kalau proses meetrec lain sedang memindah (jurnalnya milik pemindahan yang
    masih hidup). Kalau salah satu folder di jurnal tidak terjangkau (disk dicabut), pemulihan DITUNDA dengan
    `MoveError` dan jurnal dibiarkan: tanpa itu "tidak ada di disk" terbaca sebagai "tidak ada yang perlu
    dikembalikan", jurnal dihapus, dan isi yang sudah disisihkan di disk itu tidak pernah dikembalikan.
    """
    try:
        with _exclusive():
            return _recover(active_root)
    except _InProgress:
        return ""


def _recover(active_root: Path | None) -> str:
    got = _read_journal()
    if got is None:
        return ""
    plan, phase = got
    if phase != "salin":  # saat masih menyalin hanya ada salinan sementara: tidak ada isi yang perlu dikembalikan
        away = _away(plan)
        if away:
            raise MoveError(away)
    if phase == "selesai" or (phase == "rename" and active_root is not None and same_folder(active_root, plan.new)):
        left = _finish(plan)
        _drop_journal()
        tail = f" Sisa yang tidak bisa dihapus: {', '.join(str(p) for p in left)}." if left else ""
        return f"Pemindahan rekaman ke {plan.new} yang terputus sudah diselesaikan.{tail}"
    stuck = _undo(plan, renaming=phase == "rename")
    if stuck:
        raise MoveError(f"pemindahan rekaman ke {plan.new} terputus dan belum bisa dikembalikan untuk: {', '.join(stuck)}. "
                        f"Tidak ada isi yang dihapus: yang tertahan ada di {plan.new} (rekamannya, atau isi semula folder bernama "
                        f"sama di '{ASIDE}<nama>'). Dicoba lagi saat meetrec dibuka, setelah {plan.old} dan {plan.new} bisa ditulisi.",
                        stuck)
    _drop_journal()
    return f"Pemindahan rekaman ke {plan.new} yang terputus sudah dibatalkan: semua rekaman kembali di {plan.old}."


# --- pemindahan ---------------------------------------------------------------------------------------
def _copy_file(src: str, dst: str, tick: Callable[[int], None], cancelled: Callable[[], bool]) -> None:
    with open(src, "rb") as fin, open(dst, "xb") as fout:
        while True:
            if cancelled():
                raise Cancelled()
            buf = fin.read(CHUNK)
            if not buf:
                break
            fout.write(buf)
            tick(len(buf))
        fout.flush()
        os.fsync(fout.fileno())  # isinya harus sudah di disk sebelum yang asli boleh dihapus
    shutil.copystat(src, dst)    # waktu ubah dipakai: transkrip terbaru, full.mp4 masih berlaku, cache gambar


def _copy_tree(src: Path, dst: Path, tick: Callable[[int], None], cancelled: Callable[[], bool]) -> None:
    os.mkdir(dst)
    for dirpath, dirnames, filenames in os.walk(src):
        target = dst / os.path.relpath(dirpath, src)
        for name in dirnames:
            s = os.path.join(dirpath, name)
            if os.path.islink(s):
                os.symlink(os.readlink(s), target / name)
            else:
                os.mkdir(target / name)
        for name in filenames:
            s, d = os.path.join(dirpath, name), str(target / name)
            _step("salin-berkas")
            if os.path.islink(s):
                os.symlink(os.readlink(s), d)
            elif os.path.isfile(s):
                _copy_file(s, d, tick, cancelled)
            else:
                raise MoveError(f"{s} bukan berkas biasa, tidak bisa disalin")
    for dirpath, _dirs, _files in os.walk(src, topdown=False):
        shutil.copystat(dirpath, dst / os.path.relpath(dirpath, src))


def _verify(src: Path, dst: Path) -> None:
    """Salinan harus punya berkas yang sama dengan ukuran yang sama, tidak kurang dan tidak lebih."""
    def listing(root: Path) -> dict[str, int]:
        out = {}
        for dirpath, _dirs, names in os.walk(root):
            for n in names:
                p = os.path.join(dirpath, n)
                out[os.path.relpath(p, root)] = os.lstat(p).st_size
        return out

    a, b = listing(src), listing(dst)
    if a != b:
        diff = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        raise MoveError(f"salinan {src.name} tidak sama dengan aslinya ({len(diff)} berkas berbeda, mis. {diff[0]})")


def move(plan: Plan, on_progress: Callable[[int, int, str], None] | None = None,
         cancelled: Callable[[], bool] | None = None, on_committed: Callable[[], None] | None = None,
         last_chance: Callable[[], bool] | None = None) -> Result:
    """Pindahkan `plan.items`. Berhasil semua, atau `MoveError` / `Cancelled` tanpa ada yang berubah.

    `on_progress(byte selesai, byte total, nama)` selama menyalin. `cancelled()` True = berhenti; ditanya
    selama menyalin. `last_chance()` (bawaan: `cancelled`) ditanya SEKALI tepat sebelum rename pertama: True =
    batal; setelah itu pemindahan tidak bisa dibatalkan lagi, dan pemanggil tahu persis kapan itu terjadi.
    `on_committed()` dipanggil saat semua rekaman sudah di folder baru dan sebelum apa pun dihapus; pemanggil
    menyimpan setelan di situ, dan kalau ia melempar, pemindahan dikembalikan seperti semula.
    """
    try:
        with _exclusive():
            return _move(plan, on_progress, cancelled, on_committed, last_chance)
    except _InProgress:
        raise MoveError("pemindahan rekaman lain sedang berjalan di jendela meetrec lain. Tunggu sampai selesai, lalu coba lagi.") from None


def _move(plan: Plan, on_progress, cancelled, on_committed, last_chance) -> Result:
    _recover(plan.old)  # sisa pemindahan lama yang terputus dibereskan dulu (setelan masih folder lama)
    if aliased(plan.old, plan.new):
        raise MoveError("folder baru ternyata folder yang sama dengan folder lama (terpasang di dua jalur); tidak ada yang perlu dipindah.")
    reason = precheck(plan)
    if reason:
        raise MoveError(reason)
    cancelled = cancelled or (lambda: False)
    total, done, current = plan.copy_bytes, 0, ""

    def tick(n: int) -> None:
        nonlocal done
        done += n
        if on_progress:
            on_progress(done, total, current)

    renaming = False
    try:
        _write_journal(plan, "salin")
        for it in plan.items:               # 1. salin yang beda disk; yang asli dan isi folder baru tidak disentuh
            if not it.copy:
                continue
            current = it.name
            if os.path.lexists(it.tmp):
                shutil.rmtree(it.tmp)
            _copy_tree(it.src, it.tmp, tick, cancelled)
            _step("cocokkan")
            _verify(it.src, it.tmp)
        if (last_chance or cancelled)():
            raise Cancelled()
        _write_journal(plan, "rename")
        renaming = True
        for it in plan.items:               # 2. sisihkan yang digantikan, lalu rename ke nama akhir
            if os.path.lexists(it.dst) != it.replace:
                raise MoveError(f"isi folder tujuan berubah selagi memindah ({it.name})")
            if it.replace:
                _step("sisihkan")
                os.rename(it.dst, it.aside)
            _step("rename")
            os.rename(it.staged, it.dst)
        _step("setelan")
        if on_committed:
            on_committed()                  # 3. setelan folder baru disimpan: pemindahan jadi
    except BaseException as e:
        away = _away(plan) if renaming else ""
        if away:  # disk hilang di tengah rename: jurnal dibiarkan, `recover` membereskannya saat disk kembali
            raise MoveError(away, [it.name for it in plan.items]) from e
        stuck = _undo(plan, renaming)
        if not stuck:
            _drop_journal()  # kalau ada yang tertahan, jurnal dibiarkan: `recover` mencoba lagi nanti
        if isinstance(e, OSError) or stuck:
            what = "dibatalkan" if isinstance(e, Cancelled) else f"gagal: {getattr(e, 'strerror', None) or e}"
            tail = (" Belum bisa dikembalikan ke folder lama (tidak ada isi yang dihapus; dicoba lagi saat aplikasi dibuka): "
                    + ", ".join(stuck) + ".") if stuck else ""
            raise MoveError(f"pemindahan {what}.{tail}", stuck) from e
        raise

    try:
        _write_journal(plan, "selesai")
    except OSError:
        pass                                # jurnal "rename" + setelan folder baru = sama artinya bagi `recover`
    left = _finish(plan)                    # 4. buang yang digantikan dan yang asli
    try:
        _drop_journal()
    except OSError:
        pass                                # `recover` berikutnya mengulang langkah 4 (aman diulang) lalu menghapusnya
    return Result(moved=[it.name for it in plan.items], replaced=plan.replaced, leftovers=left)
