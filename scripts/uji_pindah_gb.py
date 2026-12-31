"""Uji pemindahan rekaman berukuran GB, memakai SALINAN rekaman sungguhan (macOS).

    .venv/bin/python scripts/uji_pindah_gb.py [folder-rekaman]     (bawaan ~/Recordings/meetrec)

Folder rekaman asli hanya DIBACA: isinya diklon (`cp -c`, klon APFS, tanpa memakai ruang) ke folder
sementara, dan sidik (ukuran + waktu ubah + SHA-256 tiap berkas) dibandingkan sebelum vs sesudah uji.
Disk kedua = disk image APFS sparse yang dipasang sementara. Semua salinan dan disk image dihapus di akhir.
Setelan aplikasi dan `~/.meetrec` tidak dipakai: jurnal pemindahan dialihkan ke folder sementara.

Yang diuji: pindah lintas disk (isi cocok per SHA-256), Batal di tengah menyalin, proses dimatikan dengan
SIGKILL di tengah menyalin dan di tengah menghapus yang asli, pindah sedisk (rename).
"""
from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.stdout.reconfigure(line_buffering=True)

from meetrec import relocate  # noqa: E402

RESULTS: list[tuple[bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append((bool(ok), name))
    print(f"{'LULUS' if ok else 'GAGAL'}  {name}" + (f"\n       {detail}" if detail else ""))


def sidik(root: Path, names: list[str] | None = None, hashed: bool = True) -> dict:
    """jalur relatif -> (ukuran, waktu ubah, sha256). `names` = hanya subfolder itu."""
    out = {}
    for top in (names if names is not None else sorted(p.name for p in root.iterdir())):
        base = root / top
        files = [base] if base.is_file() else [Path(d) / n for d, _dirs, ns in os.walk(base) for n in ns]
        for f in files:
            st = f.lstat()
            digest = ""
            if hashed and f.is_file() and not f.is_symlink():
                h = hashlib.sha256()
                with open(f, "rb") as fh:
                    for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
                        h.update(chunk)
                digest = h.hexdigest()
            out[str(f.relative_to(root))] = (st.st_size, int(st.st_mtime), digest)
    return out


def hidden(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name.startswith((relocate.PART, relocate.ASIDE, relocate.GONE)))


CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from meetrec import relocate
old, new, journal, marker = (Path(a) for a in sys.argv[2:6])
relocate.JOURNAL = journal
relocate.move(relocate.plan_move(old, new), on_committed=lambda: marker.write_text(str(new), encoding="utf-8"))
"""


def main() -> int:
    source = Path(sys.argv[1] if len(sys.argv) > 1 else Path.home() / "Recordings" / "meetrec").expanduser()
    if not source.is_dir():
        print(f"tidak ada folder rekaman di {source}")
        return 2
    work = Path(tempfile.mkdtemp(prefix="meetrec-uji-gb-")).resolve()
    mount = work / "disk"
    try:
        t = time.monotonic()
        asli_before = sidik(source)
        size = sum(v[0] for v in asli_before.values())
        free = shutil.disk_usage(work).free
        print(f"sumber {source}: {len(asli_before)} berkas, {size / 1e9:.2f} GB (sidik SHA-256 {time.monotonic() - t:.0f} dtk); "
              f"ruang kosong {free / 1e9:.1f} GB")
        if free < 3 * size + 2e9:
            print(f"BERHENTI: uji ini butuh sampai {(3 * size + 2e9) / 1e9:.1f} GB kosong")
            return 2

        lama = work / "lama"
        subprocess.run(["cp", "-Rpc", str(source), str(lama)], check=True)  # klon APFS: tidak menyalin isi
        names = [p.name for p in relocate.recordings_in(lama)]
        want = sidik(lama, names)
        rest = sorted(p.name for p in lama.iterdir() if p.name not in names)
        print(f"klon di {lama}: {len(names)} rekaman selesai (punya meta.json), {sum(v[0] for v in want.values()) / 1e9:.2f} GB; "
              f"bukan rekaman: {rest}")
        check("G0 klon sama persis dengan sumber (SHA-256)", sidik(lama) == asli_before)

        mount.mkdir()
        gb = int(size / 1e9) + 3
        subprocess.run(["hdiutil", "create", "-quiet", "-size", f"{gb}g", "-type", "SPARSE", "-fs", "APFS", "-volname", "meetrec-uji-gb",
                        str(work / "img")], check=True, capture_output=True)
        subprocess.run(["hdiutil", "attach", "-quiet", "-nobrowse", "-mountpoint", str(mount), str(work / "img.sparseimage")],
                       check=True, capture_output=True)
        disk = mount / "rekaman"
        disk.mkdir()
        relocate.JOURNAL = work / "jurnal.json"

        # G1: pindah lintas disk
        plan = relocate.plan_move(lama, disk)
        check("G1 disk lain terdeteksi: semua rekaman lewat jalur salin", plan.items and all(i.copy for i in plan.items),
              f"{len(plan.items)} rekaman, {relocate.human(plan.copy_bytes)}, ruang kosong tujuan {relocate.human(plan.free_bytes)}")
        seen = {"n": 0}
        t = time.monotonic()
        res = relocate.move(plan, on_progress=lambda d, tot, n: seen.update(n=seen["n"] + 1, last=(d, tot)))
        dt = time.monotonic() - t
        check("G1 pindah ke disk lain selesai", res.moved == names and not res.leftovers,
              f"{dt:.1f} dtk, {plan.copy_bytes / 1e6 / max(dt, 0.001):.0f} MB/dtk, {seen['n']} laporan progres, terakhir {seen.get('last')}")
        check("G1 isi di disk lain sama persis dengan aslinya (ukuran, waktu ubah, SHA-256 tiap berkas)", sidik(disk, names) == want)
        check("G1 folder lama: tidak ada rekaman tersisa, yang bukan rekaman tetap, tanpa sisa tersembunyi",
              sorted(p.name for p in lama.iterdir()) == rest and not hidden(disk) and not relocate.JOURNAL.exists(),
              str(sorted(p.name for p in lama.iterdir())))

        # G2: Batal di tengah menyalin (arah balik: disk image -> disk utama)
        balik = work / "balik"
        balik.mkdir()
        plan = relocate.plan_move(disk, balik)
        stop_at, state = plan.copy_bytes // 3, {"done": 0}
        t = time.monotonic()
        try:
            relocate.move(plan, on_progress=lambda d, tot, n: state.update(done=d), cancelled=lambda: state["done"] >= stop_at)
            got = "tidak berhenti"
        except relocate.Cancelled:
            got = "Cancelled"
        check("G2 Batal setelah sepertiga tersalin", got == "Cancelled", f"berhenti di {relocate.human(state['done'])} dari {relocate.human(plan.copy_bytes)}, "
              f"{time.monotonic() - t:.1f} dtk")
        check("G2 sumber utuh (SHA-256), tujuan kosong, tanpa jurnal", sidik(disk, names) == want and list(balik.iterdir()) == []
              and not relocate.JOURNAL.exists(), str(list(balik.iterdir())))

        # G3: SIGKILL di tengah menyalin (bukan di batas langkah: di tengah berkas)
        journal, marker = work / "jurnal-anak.json", work / "setelan"
        child = subprocess.Popen([sys.executable, "-c", CHILD, str(REPO / "src"), str(disk), str(balik), str(journal), str(marker)])
        copied = 0
        while child.poll() is None and copied < stop_at:
            copied = sum(f.stat().st_size for p in balik.glob(relocate.PART + "*") for f in p.rglob("*") if f.is_file())
            time.sleep(0.02)
        if child.poll() is None:
            child.send_signal(signal.SIGKILL)
        code = child.wait()
        check("G3 proses dimatikan SIGKILL di tengah menyalin", code == -signal.SIGKILL and not marker.exists(),
              f"kode {code}; tersalin {relocate.human(copied)}; sisa di tujuan: {hidden(balik)}; jurnal ada: {journal.exists()}")
        check("G3 sebelum pemulihan: sumber utuh (SHA-256), tidak ada rekaman setengah jadi yang tampak di tujuan",
              sidik(disk, names) == want and relocate.recordings_in(balik) == [])
        relocate.JOURNAL = journal
        note = relocate.recover(disk)
        check("G3 setelah pemulihan: salinan sementara dibuang, tujuan kosong, sumber utuh, jurnal dihapus",
              list(balik.iterdir()) == [] and sidik(disk, names, hashed=False) == {k: (v[0], v[1], "") for k, v in want.items()}
              and not journal.exists(), note)

        # G4: SIGKILL setelah setelan tersimpan, saat yang asli sedang dihapus
        child = subprocess.Popen([sys.executable, "-c", CHILD, str(REPO / "src"), str(disk), str(balik), str(journal), str(marker)])
        while child.poll() is None and not marker.exists():
            time.sleep(0.001)
        if child.poll() is None:
            child.send_signal(signal.SIGKILL)
        code = child.wait()
        left_before = sorted(p.name for p in disk.iterdir())
        if code == -signal.SIGKILL:
            check("G4 proses dimatikan SIGKILL setelah setelan tersimpan (yang asli belum habis dihapus)", marker.exists(),
                  f"sisa di sumber saat mati: {len(left_before)} entri {left_before[:4]}; jurnal ada: {journal.exists()}")
            check("G4 sebelum pemulihan: semua rekaman sudah lengkap di tujuan (SHA-256)", sidik(balik, names) == want)
            note = relocate.recover(balik)  # setelan sudah menunjuk folder baru
            check("G4 setelah pemulihan: sisa di sumber dibuang, tujuan lengkap, jurnal dihapus",
                  list(disk.iterdir()) == [] and not hidden(balik) and not journal.exists()
                  and sidik(balik, names, hashed=False) == {k: (v[0], v[1], "") for k, v in want.items()}, note)
        else:
            print(f"LEWAT  G4 proses selesai sendiri sebelum sempat dimatikan (kode {code}); penghapusan yang asli terlalu cepat")
            check("G4 pindah balik selesai utuh (SHA-256)", code == 0 and sidik(balik, names) == want and list(disk.iterdir()) == [])

        # G5: pindah sedisk (rename)
        ketiga = work / "ketiga"
        ketiga.mkdir()
        relocate.JOURNAL = work / "jurnal.json"
        plan = relocate.plan_move(balik, ketiga)
        t = time.monotonic()
        res = relocate.move(plan)
        dt = time.monotonic() - t
        check("G5 pindah sedisk memakai rename (tanpa menyalin)", not any(i.copy for i in plan.items) and res.moved == names,
              f"{relocate.human(plan.total_bytes)} dalam {dt * 1000:.0f} ms")
        check("G5 isi sama persis (SHA-256), folder asal kosong", sidik(ketiga, names) == want and list(balik.iterdir()) == [])
    finally:
        subprocess.run(["hdiutil", "detach", "-quiet", "-force", str(mount)], capture_output=True)
        shutil.rmtree(work, ignore_errors=True)
    t = time.monotonic()
    check("rekaman asli tidak berubah (ukuran, waktu ubah, SHA-256 tiap berkas, sebelum vs sesudah)", sidik(source) == asli_before,
          f"{len(asli_before)} berkas, {time.monotonic() - t:.0f} dtk")
    check("semua salinan dan disk image dihapus", not work.exists(), str(work))
    failed = [n for ok, n in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)} lulus, {len(failed)} gagal" + ("" if not failed else ":\n  " + "\n  ".join(failed)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
