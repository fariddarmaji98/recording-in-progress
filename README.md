# recording-in-progress

Perekam meeting pribadi (alternatif rekaman Meet berbayar). Merekam **apa yang masuk dan keluar di perangkatmu**
(mic + suara yang diputar sistem), tanpa API Zoom / Meet / Teams, jadi jalan untuk aplikasi apa pun.
Python, target Windows / Linux / macOS.

**Status: WIP.** Jalan: panel mengambang (rekam audio + layar, jeda, coret-coret layar), timeline per pembicara (termasuk overlap),
potong per pembicara per section, generate full media, video player.

## Cara kerja

| Bagian | Cara |
|---|---|
| Rekam mic → `mic.wav` | `soundcard` (semua OS). Isinya selalu "Me", tanpa tebakan. |
| Rekam suara sistem → `system.wav` | Windows: WASAPI loopback. Linux: monitor source PulseAudio/PipeWire (`soundcard`). macOS: Core Audio tap ([`catap`](https://pypi.org/project/catap/), macOS 14.2+). |
| Rekam layar → `video.mp4` | `mss` mengambil layar di thread sendiri, PyAV meng-encode H.264 (hardware encoder di macOS bila ada). **Tanpa suara**: suara ada di `mic.wav` dan `system.wav`. Jeda memotong video seperti audio. |
| Full media → `full.mp4` | Menggabungkan `video.mp4` + `mic.wav` + `system.wav` jadi satu mp4 (ffmpeg bawaan paket `imageio-ffmpeg`). File asli tidak dihapus. |
| Daftar rekaman + player | Tombol daftar di panel (atau `meetrec player`) membuka jendela sempit berisi **kartu** yang bisa digulir. Kartu: gambar dengan ikon play, nama, ukuran \| durasi \| tipe, tombol **folder**, **hapus** (dipindah ke Sampah, dengan konfirmasi), dan **buat video final**. Klik kartu membuka player (`full.mp4`): pilih track audio **Mix / Mic (Me) / System (Remote)**, kecepatan 0.5×–2×, seek, spasi = putar/jeda, ←/→ = ±5 detik. Panel utama disembunyikan selama daftar atau player terbuka, dan muncul lagi saat ditutup. Gambar kartu di-cache di `~/.meetrec/thumbs` (bukan di folder rekaman). |
| Timeline `speakers.json` | `sherpa-onnx` (pyannote segmentation-3.0). Segmen pembicara berbeda boleh tumpang tindih; zona overlap dicatat. |
| Potong per orang `sections/` | Satu wav per pembicara per section + satu klip campuran per zona overlap. |
| Transkrip `transcript_<model>_<mode>.json` / `.md` | ASR-nya milik repo `ultraman-transkrip` lewat HTTP (alamatnya diambil dari env `MEETREC_TRANSKRIP_URL`; kalau kosong, dari host URL MCP di Pengaturan > MCP dengan port 8000, mis. `http://100.101.14.66:8100/mcp` menjadi `http://100.101.14.66:8000/api`, jadi server di mesin lain lewat Tailscale ikut terbaca; kalau keduanya kosong, `http://127.0.0.1:8000/api`); faster-whisper lokal hanya cadangan saat backend itu mati dan paket opsionalnya terpasang. **Tanpa diarization**: `mic.wav` langsung jadi teks "Me", `system.wav` jadi teks "Remote". Berkas `.md` satu baris per giliran dengan bentuk `<menit>.<detik>: teks`; kalau dua sisi bicara bersamaan, keduanya muncul sebagai dua baris dengan menit yang sama — tidak ada yang ditebak. Waktu kedua track diselaraskan lewat `meta.json`. |

**Buat transkrip** membuka **jendela sendiri** — player tetap terbuka dan bisa diputar selagi proses jalan. Jendela itu belum mengirim apa pun saat dibuka: isinya setelan **Bahasa** dan **Mesin** (pilihan mesin: `Server transkrip — <model>` atau `faster-whisper lokal`), centang **Apa adanya — jangan buang kata**, tombol **Mulai**, **progress bar**, satu baris fase, dan kotak log monospace yang bisa digulir berisi langkah dari server (unggah, antrean, ekstrak audio 16 kHz, ASR mulai, persentase, jumlah segmen, selesai/gagal). Menutup jendela tidak menghentikan pekerjaan — hasilnya dibaca player saat dimuat ulang. Langkahnya datang dari `GET /api/recordings/{id}/progress?since=N` di repo transkrip (poll 0,5 detik, kursor `seq` supaya tidak ada baris dobel).

**Nama berkas transkrip** diturunkan dari mesin dan cara yang menghasilkannya: `transcript_<model>_<mode>.json` dan `.md` di folder rekaman.

| Bagian | Isi |
|---|---|
| `<model>` | Id model yang dipakai, huruf kecil; apa pun selain huruf, angka, dan titik menjadi `-`. Server: model yang dilaporkan server saat pekerjaan dikirim (`GET /api/config`). Mesin di komputer ini: `lokal-<model>`. Server tidak menyebut modelnya: `server`. |
| `<mode>` | `apa-adanya` bila centang **Apa adanya** aktif, `rapi` bila tidak (VAD aktif). Mesin lokal selalu `rapi` (jalur itu selalu memakai VAD). Provider server yang tidak membaca setelan itu (Groq): bagian mode tidak ditulis. |

Contoh: `transcript_large-v3-turbo_apa-adanya.md`, `transcript_large-v3-turbo_rapi.md`, `transcript_cahya-faster-whisper-medium-id_rapi.md`, `transcript_lokal-small_rapi.md`, `transcript_whisper-large-v3-turbo.md` (Groq).

- Model atau mode lain = berkas baru; hasil sebelumnya tetap ada. Pasangan model + mode yang sama dijalankan lagi = berkasnya sendiri ditimpa.
- Player menampilkan transkrip yang **paling baru ditulis** (waktu ubah berkas `.json`). Berkas terbaru yang rusak dilewati, lalu dipakai berkas berikutnya yang bisa dibaca.
- Rekaman lama yang hanya punya `transcript.json` / `transcript.md` tetap terbaca. Berkas lama itu tidak diganti nama, tidak ditimpa, dan tidak dihapus (berkas lama tidak mencatat model dan mode-nya); versi ini tidak lagi menulis nama itu.

Semua orang di Meet/Zoom datang ke perangkatmu sebagai **satu aliran suara**, jadi pemisahan antar peserta remote hanya
lewat diarization. Di zona overlap antar peserta remote, potongan masing-masing orang masih berisi dua suara
(klip `_overlaps/` menandai zonanya). Pemisahan suara sungguhan (speech separation) belum ada.
Pakai headphone supaya suara lawan bicara tidak ikut masuk `mic.wav`.

**Ekspor transkrip.** Tombol **Ekspor…** di player menyimpan transkrip ke berkas pilihanmu; formatnya ikut
ekstensi: `.md` (`<menit>.<detik>: teks`, sama dengan berkas `.md` di folder rekaman), `.txt` (teks saja), atau `.srt`
(subtitle dengan waktu per baris, siap diunggah ke YouTube/editor video). Sumbernya berkas `.json` transkrip yang sedang tampil,
jadi baris yang sudah ada di layar itulah yang ditulis — tanpa memanggil ASR ulang. Nama yang ditawarkan = nama transkrip itu
(mis. `transcript_large-v3-turbo_rapi.md`; rekaman lama: `transcript.md`).

**Kalau `full.mp4` gagal dibuat.** Player tidak mati di situ: video asli diputar tanpa suara dan suaranya
diambil dari `mix.wav` yang dicampur dari `mic.wav` + `system.wav` (detik-an, bukan menit). Pilihan track
audio dikunci di mode ini karena hanya `full.mp4` yang punya tiga track; tombol **Generate full media**
tetap bisa dicoba lagi. Build juga tidak pernah lagi meninggalkan berkas setengah jadi: ffmpeg menulis ke
`full.part.mp4` lalu berkas itu baru diganti nama setelah ffmpeg keluar tanpa error.

## Pengaturan: General, Cloud, dan MCP

Tombol ⚙ membuka jendela Pengaturan dengan **menu di kiri** (sidebar) dan halaman di kanan. Menu baru tinggal ditambah dengan `SidebarPages.add_page`.

| Menu | Isi |
|---|---|
| **General** | **Lokasi penyimpanan**, rekam layar, FPS video, kualitas audio, ekstensi Chrome (kode + port). Disimpan dengan tombol **Simpan**. |
| **Cloud** | Dua section, langsung berlaku (tidak lewat Simpan): **Setup rclone** dan **Login platform penyimpanan cloud**. |
| **MCP** | Daftar server MCP yang bisa disambungkan beserta **URL** dan **Key** per server, dengan tombol sambung / putus / restart. |

**Lokasi penyimpanan.** Folder induk rekaman; tiap rekaman menjadi satu subfolder `<tanggal>_<jam>` di dalamnya. Bawaan `~/Recordings/meetrec`.
Kolom jalur bisa diketik, dipilih lewat **Pilih…**, atau dikembalikan dengan **Bawaan**. Berlaku saat **Simpan**, tanpa membuka ulang aplikasi.

- Satu setelan (`out_dir` di setelan aplikasi) dipakai semua bagian: perekam, daftar rekaman (tab Local), player, unduhan dari tab Cloud, `meetrec player`, dan `meetrec record` tanpa `-o`. Ikon folder di panel utama mengubah setelan yang sama.
- Saat Simpan, folder dibuat bila belum ada lalu dicoba ditulisi. Jalur yang tidak lengkap, tidak bisa dibuat, atau tidak bisa ditulisi **ditolak**: alasannya tampil merah di bawah kolom, jendela tetap terbuka, setelan lama tetap berlaku.

**Rekaman lama ikut pindah.** Kalau folder diganti dan folder lama berisi rekaman, muncul pertanyaan **"Pindahkan N rekaman (ukuran) ke folder baru?"** dengan dua jawaban. Pertanyaan yang sama muncul saat folder diganti lewat ikon folder di panel utama.

| Jawaban | Akibat |
|---|---|
| **Ya, pindahkan** | Rekaman dipindah, lalu folder baru berlaku. Jendela progres dengan tombol **Batal** tampil selama pemindahan. |
| **Tidak** | Folder penyimpanan **tidak jadi diganti**; setelan tetap folder lama dan tidak ada rekaman yang berpindah. Mengganti folder sambil meninggalkan rekaman tidak ditawarkan. |

- **Yang dihitung rekaman:** subfolder langsung di folder lama yang punya `meta.json` (ditulis saat Stop). Folder tanpa `meta.json` (sedang direkam, sisa crash, bukan rekaman) dan berkas lepas tidak disentuh.
- **Nama yang sama sudah ada di folder baru:** rekaman dari folder lama yang dipakai. Folder bernama sama di tujuan tetap memakai nama itu dan **seluruh isinya diganti** dengan rekaman yang dipindahkan; isi yang digantikan dihapus permanen (bukan ke Sampah), tanpa digabung per berkas. Jumlah dan nama rekaman yang isinya akan diganti disebut di pertanyaan sebelum pindah.
- **Semua atau tidak sama sekali.** Pemindahan yang gagal atau dibatalkan tidak mengubah apa pun: kedua folder kembali persis seperti sebelum dimulai (termasuk isi folder bernama sama di tujuan), setelan tetap folder lama, dan alasannya tampil merah di bawah kolom.
  - Disk yang sama: tiap folder rekaman di-rename. Gagal di tengah: yang sudah di-rename dikembalikan.
  - Disk lain: semua rekaman **disalin dulu** ke nama sementara tersembunyi di folder baru (`.pindah-<nama>.part`), tiap berkas di-`fsync` dan ukurannya dicocokkan dengan aslinya; waktu ubah berkas ikut disalin. Baru setelah semuanya lengkap, nama sementara di-rename ke nama akhir. Yang asli dihapus paling akhir, setelah setelan folder baru tersimpan.
  - Isi yang digantikan disisihkan dulu (`.diganti-<nama>`) dan baru dibuang setelah seluruh pemindahan jadi.
- **Ditolak sebelum mulai** (tidak ada yang berubah): ruang kosong di disk tujuan kurang dari ukuran yang harus disalin + 64 MB (angkanya disebut); ada upload atau unduhan cloud yang berjalan; ada transkrip, analisis pembicara, atau pembuatan `full.mp4` yang masih menulis ke rekaman yang akan dipindah atau diganti; nama yang sama di tujuan ternyata berkas, bukan folder; folder baru ada di dalam sebuah rekaman; folder lama ada tetapi tidak bisa dibaca (tidak dianggap kosong); meetrec lain sedang memindah (hanya satu pemindahan pada satu waktu, juga antar jendela/proses, lewat berkas kunci `~/.meetrec/pindah-jurnal.json.kunci`); isi folder berubah selagi pertanyaan terbuka (rekaman baru muncul, mis. unduhan cloud selesai: tekan Simpan lagi untuk pertanyaan yang baru). Folder baru yang ternyata folder lama lewat jalur lain langsung dipakai tanpa memindah apa pun.
- **Batal** berlaku selama menyalin. Begitu rename dimulai tombolnya mati dan jendela menulis "sudah tidak bisa dibatalkan": pemindahan diselesaikan.
- **Setelan folder baru tidak bisa disimpan** (berkas setelan tidak bisa ditulis): pemindahan dikembalikan seperti semula, dengan pesan itu.
- **Aplikasi mati di tengah pemindahan** (crash, listrik padam, kill): tiap langkah dicatat di `~/.meetrec/pindah-jurnal.json`. Saat aplikasi dibuka lagi (panel atau `meetrec player`), pemindahan yang terputus dibereskan dan panel memberi tahu: kalau setelan folder baru belum tersimpan, semuanya **dikembalikan** ke folder lama; kalau sudah tersimpan, sisanya (yang asli dan isi yang digantikan) dibuang. Folder sementara tidak pernah tampil sebagai rekaman di daftar. Kalau salah satu folder di catatan itu tidak terjangkau (disk dicabut) dan rename sudah dimulai, pemulihan **ditunda**: catatannya dibiarkan, panel menyebut folder mana yang hilang, dan folder penyimpanan tidak bisa diganti sampai disk tersambung lagi dan meetrec dibuka (atau catatan itu dihapus sendiri kalau disknya tidak akan kembali). Hal yang sama berlaku bila disk hilang di tengah rename selagi jendela progres terbuka.
- Sisa yang tidak bisa dihapus setelah pemindahan jadi (mis. izin berkas) tidak membatalkan apa pun: rekamannya sudah lengkap di folder baru, dan jalur sisanya disebut di pesan.
- **Batas yang diketahui:** pengecekan "masih ada pekerjaan yang menulis ke rekaman" hanya melihat pekerjaan di jendela meetrec yang sama. `meetrec transcribe` / `analyze` yang dijalankan di terminal, atau meetrec kedua, tidak terlihat: hasil yang mereka tulis ke rekaman di folder lama setelah rekaman itu selesai disalin ikut terhapus bersama aslinya (rekamannya sendiri tetap lengkap di folder baru).

**Server MCP.** Halaman MCP menyambungkan meetrec ke server MCP milik project lain (sekarang satu: `ultraman-transkrip` di `http://127.0.0.1:8100/mcp`). meetrec **hanya menyambung** — servernya dijalankan project pemiliknya sendiri, tombol Sambung tidak menyalakannya.

- **URL** dan **Key** diisi per kartu. **Key opsional**: untuk MCP publik yang tidak memakai autentikasi, biarkan kosong dan tidak ada header `Authorization` yang dikirim; bila diisi, dikirim sebagai `Authorization: Bearer <key>`. Keduanya disimpan di setelan aplikasi (QSettings) saat kolom selesai diedit atau saat tombol ditekan — **bukan** di `~/.meetrec/mcp`, karena folder itu cache koneksi yang dihapus tombol Restart.
- Tombol mengikuti keadaan: belum tersambung → **Sambung**; tersambung → **Putus** + **Restart** (ikon). Restart = putus, hapus cache koneksi, lalu sambung ulang; data rekaman tidak pernah disentuh.
- Pesan status memakai bahasa manusia: server mati → "server MCP tidak bisa dihubungi di `<url>` — jalankan dulu servernya, lalu coba lagi"; berhasil → "Tersambung ke `<nama>` — N tool tersedia."

**Setup rclone.** Menunjukkan apakah [rclone](https://rclone.org) ditemukan (salinan meetrec di `~/.meetrec/bin`, lalu PATH, lalu folder pasang umum) beserta versinya.
**Pasang rclone** mengunduh build resmi untuk OS dan CPU ini (macOS, Windows, Linux; amd64 dan arm64) dari `downloads.rclone.org`, mencocokkan SHA-256 dengan `SHA256SUMS`,
dan menaruh programnya di `~/.meetrec/bin` tanpa hak admin. Unduhan yang checksum-nya tidak cocok dibuang.

**Login platform.** Akun tampil sebagai **kartu** (tiga baris teks: nama · platform / status / folder tujuan) dengan tiga tombol persegi: **select** (centang), **folder**, **hapus**.
Kartu **+** di bawahnya membuka **halaman baru** "Tambah koneksi cloud" (tombol **Kembali**; tombol close jendela dan Esc di halaman itu juga = kembali ke Pengaturan, seperti semua sub halaman). Pilih platform, beri nama, lalu
- Google Drive, Dropbox, OneDrive, Box, pCloud: **Login** menjalankan `rclone config create`; browser terbuka, kamu mengizinkan akses, token ditulis ke konfigurasi. **Batal login** atau menutup jendela menghentikannya.
- Amazon S3 (juga Cloudflare R2, Wasabi, Minio) dan Backblaze B2: isi kunci lalu **Simpan akun**. Kunci ditulis langsung ke file konfigurasi, tidak lewat baris perintah.
- VPS sendiri (SFTP): isi host, port, username, password lalu **Simpan akun**. Password disandikan rclone (`rclone obscure`, lewat stdin) sebelum ditulis. Saat simpan, meetrec login sekali ke server dengan `--sftp-pin-host-key`: host key server dicatat di `rclone.conf` (percaya pada koneksi pertama), dan koneksi berikutnya menolak server dengan host key lain. Login itu juga memeriksa host, port, username, dan password; kalau gagal akunnya tidak disimpan. Jalur rekaman di server = folder awal user SFTP + folder akun (default `meetrec`).

Tombol di kartu:
- **select**: menjalankan tes koneksi (daftar folder atas). Kalau lulus, akun ini menjadi **tujuan upload** (kartu berbingkai hijau; hanya satu akun yang bisa terpilih). Kalau gagal, pilihan lama tetap dan galatnya tampil di kartu.
  Hasil yang lulus menyebut jumlah folder yang terbaca **dan berapa kali rclone harus mencoba ulang** ("tanpa coba ulang, 3.9 detik"), supaya koneksi yang lambat bisa dibedakan dari koneksi yang sehat.
- **folder**: mengubah folder tujuan di akun itu (default `meetrec`, boleh `Rapat/2026`, kosong = level atas).
- **hapus**: dengan konfirmasi; izin di sisi penyedia tetap ada sampai kamu mencabutnya di sana.

Pilihan akun dan folder disimpan di pengaturan aplikasi. Mengganti akun tujuan, folder akun tujuan, atau menghapus akun tujuan **saat ada upload berjalan** memunculkan konfirmasi: upload dibatalkan dan progress-nya hilang.

meetrec memakai **file konfigurasi rclone-nya sendiri**, `~/.meetrec/rclone.conf` (hanya bisa dibaca akunmu), jadi akun rclone yang sudah kamu buat di `~/.config/rclone` tidak dibaca dan tidak diubah.
Platform baru ditambah di daftar `PROVIDERS` (`cloud.py`).

## Daftar rekaman: tab Local dan Cloud

Jendela daftar rekaman punya dua tab (muncul bila aplikasi dibuka dari panel):
- **Local**: rekaman di komputer ini. Tiap kartu bisa **diunggah** (tombol upload, lihat bawah).
- **Cloud**: rekaman yang ada di tujuan cloud terpilih (`<akun>:<folder>/`, lihat Pengaturan > Cloud). Daftar dimuat di latar dari `rclone lsjson`; hanya folder rekaman yang tampil
  (berkas lepas dan nama tidak aman dilewati). Kartu menunjukkan ukuran, jumlah berkas, tanggal, dan "sudah ada di komputer" bila folder lokalnya ada.
  Tombol **unduh** menyalin folder itu ke folder rekaman lokal (`rclone copy`: berkas yang sama persis dilewati), dengan cincin progres dan jeda/lanjut yang sama seperti upload.
  Tombol itu **mati** untuk kartu yang sudah ada di komputer (status "sudah ada di komputer") — mengunduh ulang tidak ada gunanya dan hanya menimpa berkas yang sama.
  Setelah selesai, rekaman muncul di tab Local. Daftar cloud tidak dimuat ulang tiap pindah tab; ia dimuat ulang oleh **Muat ulang**, saat tujuan berubah, dan setelah ada upload selesai.

Unduhan tidak ikut dibatalkan saat tujuan diganti (prosesnya sudah terikat ke akun asalnya); menutup aplikasi saat ada upload atau unduhan meminta konfirmasi.

## Upload rekaman ke cloud

Di daftar rekaman, tiap kartu punya tombol keempat: **upload** (ikon panah ke atas), setelah folder, hapus, dan video final. Satu klik mengunggah **seluruh folder rekaman** ke
`<akun>:<folder>/<nama rekaman>/` pada tujuan yang dipilih di Pengaturan > Cloud (`rclone copy`: berkas yang sama persis dilewati, jadi mengunggah ulang aman).

| Keadaan tombol | Tampilan | Klik |
|---|---|---|
| belum | ikon upload | mulai upload (tanpa tujuan terpilih: muncul penjelasan di mana memilihnya) |
| mengunggah | cincin biru berisi progres, ikon jeda | jeda |
| dijeda | cincin kuning, ikon putar | lanjut |
| selesai | hijau, centang | unggah ulang |
| gagal | merah, alasannya di tooltip | coba lagi |

Jeda = proses rclone dibekukan (`SIGSTOP` di macOS/Linux, `NtSuspendProcess` di Windows) lalu dilanjutkan. Upload berjalan terus saat jendela daftar ditutup dan dibuka lagi;
menutup aplikasi saat ada upload meminta konfirmasi, dan upload dibatalkan. Menghapus rekaman yang sedang diunggah membatalkan upload-nya.

## Siapa bicara apa (di player)

Buka rekaman di player. Di bawah video ada bagian **Pembicara**:

| Bagian | Fungsi |
|---|---|
| **Analisis pembicara** | Menjalankan diarization di komputer ini (±40 detik per 2 menit audio di Mac 8 GB, jalan di latar; file asli tidak diubah) lalu menulis `speakers.json`. |
| **Remote: otomatis ▾** | Jumlah orang di sisi lawan bicara. Otomatis bisa salah hitung (terlalu banyak atau terlalu sedikit); kalau tahu jumlahnya, pilih sendiri lalu **Analisis ulang**. |
| **Jalur pembicara** | Satu jalur per orang (Me paling atas), batang berwarna di menit orang itu bicara, jalur oranye = **tumpang tindih**, garis putih = posisi putar. Klik atau seret = loncat ke menit itu. **Klik dua kali nama** = beri nama ("Remote 1" → "Budi"); disimpan di `speakers.json` (`labels`). |
| **Sedang bicara: …** | Berubah mengikuti putaran: satu nama, dua nama + "(tumpang tindih)", atau "(hening)". |
| **Buat transkrip** | Menulis apa yang dikatakan tiap orang (pilih bahasa di sebelahnya). Pertama kali mengunduh model Whisper `small` ±480 MB. Di Mac 8 GB: 128 detik rekaman (2 track) selesai dalam 222 detik, memori puncak 1,1 GB. Track yang isinya hanya derau tidak menghasilkan baris (filter suara aktif). Klik satu baris = loncat ke menit itu; baris yang sedang diputar ditandai. |

Cek jumlah pembicara otomatis: pada satu rekaman nyata, ambang 0.3 memecah 2 suara menjadi 6 "pembicara"; ambang 0.5 dan 0.6 sama-sama
menemukan 2. Karena itu default sekarang 0.5. Pada sampel TTS lama, 0.5 menggabungkan dua suara TTS yang mirip (A dan B): pilih jumlah sendiri bila itu terjadi.

## Ekstensi Chrome untuk Google Meet (pembeda lebih akurat)

Folder `extension/`. Ekstensi membaca halaman Meet-mu (tanpa API Meet), mencatat **siapa bicara dari menit berapa sampai berapa**,
dan mengirimnya ke aplikasi meetrec di komputer yang sama. Aplikasi memakainya untuk:

1. **Menamai suara**: "Remote 1" menjadi "Budi" (lewat tumpang tindih waktu, dengan koreksi jeda indikator Meet).
2. **Menentukan jumlah pembicara** diarization (jumlah nama yang benar-benar bicara), kecuali kamu set `--speakers` sendiri.
3. **Menamai zona overlap**: "Budi + Sari", bukan "Remote 1|Remote 2".

**Pasang:** Chrome → `chrome://extensions` → nyalakan *Developer mode* → *Load unpacked* → pilih folder `extension/`.
Lalu di aplikasi klik ⚙ Pengaturan → **Kode ekstensi Chrome** → *Salin*, dan tempel di *Opsi* ekstensi → *Tes koneksi*.

**Dua sinyal deteksi**, keduanya tidak memakai nama class Meet yang diacak:
- **Tile peserta**: tile (`[data-participant-id]`) yang atributnya terus berubah = sedang bicara (animasi indikator). Efek hover diabaikan.
- **Caption (CC)**: nama dan teks yang berubah di panel caption = sedang bicara. Menjangkau peserta yang tilenya tidak tampil, tapi caption harus menyala
  (tombol *Aktifkan caption* di popup, atau otomatis lewat Opsi).

**Popup ekstensi** menampilkan status koneksi, siapa yang terdeteksi bicara sekarang, total detik per orang, dan apakah caption terbaca,
untuk memeriksa langsung di rapat apakah deteksinya jalan.

**Keamanan:** penerima hanya mendengarkan `127.0.0.1` (bukan jaringan), setiap permintaan butuh kode, dan tidak ada header CORS, jadi halaman web tidak bisa memanggilnya.
Ekstensi tidak mengirim apa pun ke internet. Data hanya disimpan saat kamu merekam: `meet_events.json` di folder rekaman.

**Status:** logika deteksi dan penerima sudah dites (14 tes JS di DOM tiruan, 33 tes Python). **Belum diuji di rapat Meet sungguhan**: struktur halaman Meet
bukan API publik dan bisa berubah, jadi cek popup di rapat pertamamu; kalau tidak ada yang terdeteksi, nyalakan caption atau ubah *Kepekaan* di Opsi.
Tes JS: `cd extension && npm install && npm test`.

**Jendela:** panel utama = jendela biasa dengan bilah judul bawaan OS yang hanya punya **close** (menutup aplikasi) dan **minimize** (tanpa maximize, ukuran terkunci mengikuti isi), selalu di atas aplikasi lain. Daftar rekaman dan player = **close + minimize + maximize** bawaan OS. **Close di halaman lain = kembali ke halaman sebelumnya**, bukan menutup aplikasi: pilihan "Rekam apa?" → halaman awal, player → daftar rekaman, daftar rekaman → halaman awal. Aplikasi hanya tertutup lewat close di halaman awal (atau force quit).

## Pasang

```bash
scripts/setup.sh               # macOS / Linux: venv + semua dependency + pengecekan (tambah --transcribe untuk Whisper)
```

Manual:

```bash
python3 -m venv .venv
.venv/bin/pip install --only-binary catap -e .
```

Dependency yang kurang dipasang otomatis: tiap perintah (`meetrec`, `record`, `player`, `timeline`, ...) dan tombol Mulai
mengecek dulu, lalu menjalankan `pip install` untuk yang belum ada. Di macOS ini termasuk library Core Audio native milik
`catap` (`libcatap_coreaudio.dylib`), yang hanya ada di wheel `catap`; kalau hilang, `catap` dipasang ulang dari wheel.
Cek manual: `.venv/bin/meetrec doctor` (tambah `--fix` untuk memasang yang kurang). Aplikasi .app hasil PyInstaller tidak bisa
memasang paket sendiri; di sana pengecekan hanya melaporkan apa yang kurang.

Linux: butuh `libpulse` (PulseAudio atau `pipewire-pulse`). macOS: izinkan **Microphone** dan
**Screen & System Audio Recording** untuk aplikasi terminal yang kamu pakai.

## Pakai: panel mengambang

```bash
.venv/bin/meetrec          # buka panel di pojok kanan atas
```

| Keadaan | Isi panel |
|---|---|
| Awal | dua section, atas-bawah. **Atas:** ikon folder + jalur penyimpanan **lengkap** (klik ikon atau teksnya untuk ganti folder; sama dengan **Lokasi penyimpanan** di Pengaturan > General, termasuk pertanyaan memindah rekaman lama). **Bawah:** **▶ mulai** · **daftar rekaman / player** · **⚙ pengaturan**. Tombol tutup dan minimize ada di bilah judul jendela bawaan sistem (bukan tombol buatan sendiri). |
| Klik ▶ | pilihan **Layar penuh** atau **Aplikasi** (daftar jendela yang terbuka; Zoom, Meet, Teams, dan sejenisnya diurutkan paling atas). Klik dua kali atau pilih lalu **Mulai rekam aplikasi ini**. Tidak ada tombol tutup sendiri di halaman ini; close bawaan jendela = kembali ke halaman awal. |
| Merekam | menit berjalan · **Gambar** · **Jeda** · **Stop**. Tombol close bawaan dinonaktifkan dan jendela menolak ditutup (muncul petunjuk); minimize tetap bisa. |
| Mode gambar | + pensil / teks · 6 warna · ketebalan · urungkan · **simpan** · **hapus** |

- **Tombol:** semua tombol ikon adalah satu komponen (`IconButton`): persegi, ukuran sama persis (satu konstanta `IconButton.SIZE`), warna lewat `tone` (hijau/merah/biasa).
- **Pengaturan (⚙):** lokasi penyimpanan, rekam layar on/off, FPS video (4/8/15/30), kualitas audio (16/24/48 kHz). Disimpan, berlaku di rekaman berikutnya.
- **Level suara:** garis bergelombang di bawah tombol saat merekam: **hijau = mikrofon, biru = suara sistem**. Kalau garis biru datar saat ada suara diputar, audio sistem tidak masuk. Garis ini hanya muncul saat merekam.
- **Rekam aplikasi:** video dipotong ke persegi panjang jendela itu dan mengikutinya kalau dipindah (ukuran video tetap sama seperti saat mulai; kalau jendela diubah ukurannya, gambar ikut diskalakan). Jendela harus tetap terlihat di depan: yang menutupinya ikut terekam. **Audio tetap seluruh suara sistem + mic**, bukan audio per aplikasi.
  macOS: daftar jendela lewat Quartz (judul jendela butuh izin Screen Recording). Windows: Win32 (ctypes). Linux: X11 lewat `python-xlib`; di Wayland daftar jendela tidak tersedia, pakai Layar penuh.
- **Gambar:** layar dibekukan dengan screenshot lalu kamu coret di atasnya. Simpan → `drawings/drawing_<jam>.png` di folder rekaman;
  hapus → dibuang. Keduanya menutup mode gambar. Rekaman audio jalan terus.
- **Esc** menutup mode gambar tanpa menyimpan (sama dengan tombol hapus). Esc saat mengetik teks hanya membatalkan teks itu.
- **Panel tetap terlihat:** selama mode gambar, panel menempel di dalam layar gambar (bisa digeser), jadi tidak tertutup coretan atau layar beku.
- **Tanpa screenshot:** kalau OS menolak screenshot (Wayland, atau izin Screen Recording macOS belum diberikan),
  layar tidak dibekukan: kamu mencoret langsung di atas layar yang hidup, dan PNG-nya hanya berisi coretan (latar transparan).
- **Layar:** direkam 8 fps ke `video.mp4`, sejajar dengan audio lewat `offset_sec` di `meta.json`. Panel disembunyikan dari rekaman
  (macOS dan Windows; di Linux panel ikut terlihat). Saat mode gambar aktif, video merekam hasil layar beku + coretan tanpa panel.
  Linux Wayland: layar tidak bisa diambil (hasilnya hitam), butuh X11. macOS: butuh izin Screen Recording; tanpa izin, audio tetap direkam dan panel memberi tahu.
- **Mulai:** perangkat dibuka di background, jadi panel tidak membeku. Timer baru berjalan setelah mic dan audio sistem siap; `meta.json` mencatat `ready_sec` dan `offset_sec` tiap track.
- **Jeda:** audio selama jeda dibuang dari kedua track, jadi keduanya tetap sejajar. `meta.json` mencatat tiap jeda.

## Pasang di Mac (installer)

File: `build/meetrec-0.1.0-macos-arm64.dmg` (±95 MB). Buka, seret **meetrec.app** ke **Applications**, lalu buka dengan klik kanan → Open
(aplikasi ditandatangani ad hoc, bukan Apple Developer ID; isi "Baca saya.txt" di dalam dmg menjelaskan izin Mikrofon, Perekaman Layar,
Perekaman Audio Sistem, dan perintah `xattr` bila macOS memblokir). Hanya Apple Silicon (arm64) dan macOS 14.2+. Sudah berisi PySide6, sherpa-onnx,
faster-whisper, ffmpeg; model pembeda pembicara dan model Whisper diunduh saat pertama dipakai.

Bangun ulang (±4 menit, butuh `.venv` proyek dan PyInstaller):

```bash
.venv/bin/python -m pip install pyinstaller
packaging/mac/build_mac.sh
```

Skrip menjalankan `meetrec --selftest` di dalam aplikasi hasil build lalu membuat dmg di `build/`. Tiap build mengganti tanda tangan ad hoc, jadi macOS
bisa meminta ulang izin Mikrofon / Layar. GitHub menolak file di atas 100 MiB; dmg ini 95 MiB. Kalau lebih besar, unggah lewat GitHub Releases, bukan commit.

## Pakai: baris perintah

```bash
.venv/bin/meetrec devices                      # cek mic dan speaker terdeteksi
.venv/bin/meetrec record                       # Ctrl-C untuk berhenti -> <lokasi penyimpanan>/<waktu>/ (Pengaturan > General; bawaan ~/Recordings/meetrec; -o menimpa)
.venv/bin/meetrec timeline <folder>            # speakers.json (--speakers N bila jumlah orang remote diketahui)
.venv/bin/meetrec split <folder>               # sections/ per pembicara + _overlaps/
.venv/bin/meetrec player [folder]             # putar rekaman (tanpa folder: daftar rekaman di lokasi penyimpanan)
.venv/bin/meetrec fullmedia <folder>           # full.mp4: video + audio digabung (file asli tetap)
.venv/bin/meetrec transcribe <folder>          # transcript_<model>_<mode>.json + .md; opsional, butuh extra [transcribe]
```

`full.mp4` berisi 1 video dan 3 audio: **Mix** (semua suara, default), **Mic (Me)**, dan **System (Remote)**,
semuanya diselaraskan lewat `meta.json`.

`record` menampilkan meter mic dan sistem tiap detik. Kalau sebuah track diam total, ada peringatan di akhir.
Format: WAV 16 kHz mono 16-bit (`--rate` untuk mengubah). `meta.json` menyimpan selisih waktu mulai tiap track.

Uji tanpa rekam: `testdata/` (suara TTS sintetis, kebenaran di `testdata/truth.md`).

Uji terarah lokasi penyimpanan, pemindahan rekaman, dan nama berkas transkrip (tanpa mic, tanpa server transkrip; setelan dan catatan pemindahan yang asli tidak disentuh). Pemindahan diuji dengan gagal dan mati paksa di tiap langkah, Batal di tengah menyalin, dan (macOS) disk kedua sungguhan berupa disk image kecil yang dipasang sementara:

```bash
.venv/bin/python scripts/uji_lokasi_transkrip.py                        # jendela offscreen
QT_QPA_PLATFORM=cocoa .venv/bin/python scripts/uji_lokasi_transkrip.py  # jendela sungguhan di layar (macOS)
.venv/bin/python scripts/uji_pindah_gb.py                               # ukuran GB: klon rekaman di ~/Recordings/meetrec
```

Bagian D skrip pertama berisi temuan fase testing (dua proses meetrec, disk tujuan dicabut, setelan tidak bisa disimpan, objek Qt yang dibuang di thread kerja).
`uji_pindah_gb.py` hanya MEMBACA folder rekaman asli: isinya diklon (`cp -c`, klon APFS) ke folder sementara, dipindah ke disk image sparse dan balik
(termasuk Batal dan `SIGKILL` di tengah menyalin), dicocokkan per berkas dengan SHA-256, lalu sidik folder asli dibandingkan sebelum vs sesudah.

Temuan terukur: [docs/FINDINGS.md](docs/FINDINGS.md).
