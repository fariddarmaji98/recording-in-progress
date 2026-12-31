import json
from datetime import datetime
from pathlib import Path

DEFAULT_OUT = Path.home() / "Recordings" / "meetrec"
OUT_SETTING = "out_dir"  # kunci QSettings: folder induk rekaman (Pengaturan > General, atau ikon folder di panel)


def recordings_root(settings=None) -> Path:
    """Folder induk rekaman yang berlaku: isi Pengaturan, kalau kosong `DEFAULT_OUT`.

    Satu sumber untuk panel, daftar rekaman, pemutar, unduhan cloud, dan CLI, supaya semuanya
    menunjuk folder yang sama. `settings` = QSettings yang sudah dibuka pemanggil; tanpa itu
    dibuka sendiri. Tanpa Qt (CLI minimal) atau setelan tak terbaca: `DEFAULT_OUT`.
    """
    try:
        if settings is None:
            from PySide6.QtCore import QSettings

            settings = QSettings("meetrec", "meetrec")
        value = str(settings.value(OUT_SETTING, "") or "").strip()
    except Exception:  # noqa: BLE001
        value = ""
    return Path(value).expanduser() if value else DEFAULT_OUT


def store_root(settings, path) -> None:
    """Simpan folder induk rekaman. Folder bawaan = kunci dihapus, jadi tetap mengikuti `DEFAULT_OUT`."""
    root = Path(str(path).strip()).expanduser()
    if root == DEFAULT_OUT:
        settings.remove(OUT_SETTING)
    else:
        settings.setValue(OUT_SETTING, str(root))
    settings.sync()


def commit_root(settings, path) -> None:
    """`store_root` yang memastikan nilainya benar-benar tersimpan; dipakai saat rekaman ikut dipindah.

    Kalau penyimpanan setelan gagal (berkas setelan tidak bisa ditulis), nilai lama dikembalikan dan `OSError`
    dilempar: pemindahan dibatalkan utuh, bukan selesai dengan setelan yang kembali ke folder lama (yang
    sudah kosong) saat aplikasi dibuka lagi.
    """
    before = str(settings.value(OUT_SETTING, "") or "")
    store_root(settings, path)
    if _persisted(settings):
        return
    if before:
        settings.setValue(OUT_SETTING, before)
    else:
        settings.remove(OUT_SETTING)
    settings.sync()
    raise OSError("setelan folder penyimpanan tidak bisa disimpan (berkas setelan meetrec tidak bisa ditulis)")


def _persisted(settings) -> bool:
    """Tulis nilai folder sekali lagi lewat objek QSettings BARU dan baca statusnya. Status galat QSettings
    menempel pada objeknya, jadi status objek setelan yang hidup sepanjang sesi tidak bisa dipakai: satu
    kegagalan lama akan membuat semua penyimpanan berikutnya tampak gagal."""
    try:
        from PySide6.QtCore import QSettings

        fresh = type(settings)(settings.format(), settings.scope(), settings.organizationName(), settings.applicationName())
        value = settings.value(OUT_SETTING, None)
        if value is None:
            fresh.remove(OUT_SETTING)
        else:
            fresh.setValue(OUT_SETTING, value)
        fresh.sync()
        return fresh.status() == QSettings.Status.NoError
    except Exception:  # noqa: BLE001 - objek setelan yang bukan QSettings: tidak ada yang bisa diperiksa
        return True


def check_root(path) -> str:
    """"" kalau `path` bisa dipakai sebagai folder induk rekaman, selain itu alasannya.

    Folder dibuat bila belum ada, lalu dicoba ditulisi: lebih baik ditolak di Pengaturan
    daripada rekaman gagal disimpan saat Stop.
    """
    text = str(path or "").strip()
    if not text:
        return "jalur folder kosong"
    p = Path(text).expanduser()
    if not p.is_absolute():
        return f"jalur harus lengkap dari akar (mis. {DEFAULT_OUT}), bukan '{text}'"
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe = p / ".meetrec-tulis"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError as e:
        return f"folder tidak bisa dibuat atau ditulisi: {e.strerror or e}"
    return ""


def list_recordings(root: Path = DEFAULT_OUT) -> list[tuple[Path, str]]:
    """Finished recordings (meta.json is written on stop), newest first, with a label for a picker.
    A folder still being recorded has no meta.json yet, so it is not listed."""
    out: list[tuple[Path, str]] = []
    if not root.exists():
        return out
    # nama berawalan titik = folder sementara pemindahan (relocate.py), bukan rekaman
    for d in sorted((p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")), reverse=True):
        if not ((d / "video.mp4").exists() and (d / "meta.json").exists()):
            continue
        try:
            sec = int(json.loads((d / "meta.json").read_text(encoding="utf-8")).get("duration_sec") or 0)
            when = datetime.strptime(d.name, "%Y-%m-%d_%H-%M-%S").strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            sec, when = 0, d.name
        out.append((d, f"{when}  ·  {sec // 60}:{sec % 60:02d}"))
    return out
