# YOLO11n snapshot CPU dan audit lokal

SFTP snapshot stabil → ONNX Runtime CPU satu thread → CSV atomik per pelabuhan/hari WIB. Setiap baris merupakan observasi objek, dengan SHA-256 foto, model, parameter, waktu modifikasi file, waktu inferensi dan jumlah mobil/motor. File mtime adalah waktu penerimaan yang tersedia, bukan waktu kamera yang tervalidasi. SQLite mendukung pemulihan CSV dan mencegah penghitungan ulang versi foto yang sama. Timer systemd terpisah menjadwalkan sinkronisasi CSV setiap menit melalui rclone, menggunakan remote aisdrive yang sudah dikonfigurasi. Hasil audit belum digunakan sebagai hitungan kendaraan masuk/ML2; foto berurutan bisa memuat kendaraan yang sama.

## Instalasi VPS

1. Ekspor model terpercaya di PC yang sudah memiliki Ultralytics:

   ```powershell
   yolo export model=yolo11n.pt format=onnx imgsz=640 dynamic=False nms=False opset=17 simplify=False device=cpu
   scp yolo11n.onnx root@192.236.226.247:/root/yolo11n.onnx
   ```

2. Pada VPS:

   ```bash
   cd /root/ETA-ETD-BARU
   git pull --ff-only
   bash snapshot_yolo/install.sh /root/yolo11n.onnx
   journalctl -u bima2-snapshot-yolo.service -n 30 --no-pager
   ```

3. CSV lokal: /var/lib/bima2-snapshot-yolo/bengkalis/YYYY-MM-DD.csv. Folder Pakning otomatis digunakan setelah tersedia snapshot pada path konfigurasi. CSV Drive: aisdrive:CCTV_YOLO/SNAPSHOT_AUDIT/VPS/{port}/{day}.csv. Config aktual: /opt/BIMA2_SNAPSHOT_YOLO/config.json. Log sync: journalctl -u bima2-snapshot-csv-sync.service.
4. Worker dibatasi 65% satu CPU dan 650 MB RAM dengan prioritas rendah. Uji kecepatan inferensi dan penggunaan RAM pada VPS sebelum menerapkan beban kedua pelabuhan.

## Audit lokal

Sinkronkan CSV VPS dan folder foto dari Drive. Gunakan model lokal yang dipilih, lalu jalankan:

```powershell
python snapshot_yolo/audit_local.py --vps-csv bengkalis.csv --images "G:\\My Drive\\FOLDER_SNAPSHOT" --output audit.csv --model yolo11n.pt
```

Folder gambar harus berisi BENGKALIS/ dan PAKNING/ dengan nama/path yang sama seperti foto SFTP. SHA-256 menjamin pasangan file. DIFFERENCE perlu evaluasi manual untuk ground truth; MATCH menyatakan kesepakatan kedua inferensi. WAITING_IMAGE dan HASH_MISMATCH dikeluarkan dari evaluasi. 

Upgrade installer yang sudah berjalan: git pull --ff-only; bash snapshot_yolo/install.sh (model ONNX yang ada dipakai kembali).

## Retensi snapshot VPS

Aktifkan penghapusan snapshot lokal setelah CSV dan foto berhasil diarsipkan:

```bash
CCTV_DRIVE_FOLDER_ID=<ID-folder-DATA-KENDARAAN> bash snapshot_yolo/install.sh
```

Timer CSV mengambil versi CSV yang tidak berubah selama pengiriman dan menyimpan salinan lokal sebagai bukti unggahan berhasil. Service cleanup terpisah setiap dua menit memeriksa SHA-256 gambar terhadap baris CSV tersebut. Gambar lokal dihapus hanya jika arsip foto Drive pada BENGKALIS/ atau PAKNING/ memiliki nama unik, ukuran, dan MD5 yang cocok. Foto yang belum tersedia atau belum cocok akan dipertahankan dan diperiksa ulang pada menit berikutnya. Arsip Drive tidak dihapus.

Log pembersihan: journalctl -u bima2-snapshot-cleanup.service. Batas waktu listing foto 150 detik; unggahan CSV tetap independen.
