"""Compare VPS snapshot measurements against independent local YOLO inference."""
import argparse
import csv
import hashlib
from pathlib import Path

from ultralytics import YOLO


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vps-csv", type=Path, required=True)
    parser.add_argument("--images", type=Path, required=True, help="Drive folder containing BENGKALIS and PAKNING")
    parser.add_argument("--model", default="yolo11n.pt")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    model = YOLO(args.model)
    model_path = Path(model.ckpt_path or args.model)
    model_sha = hashlib.sha256(model_path.read_bytes()).hexdigest()
    fields = ["snapshot_id", "port", "snapshot_path", "sha256", "jumlah_motor_vps", "jumlah_mobil_vps",
              "jumlah_motor_lokal", "jumlah_mobil_lokal", "selisih_motor", "selisih_mobil", "status", "model_lokal_sha256"]
    with args.vps_csv.open(newline="", encoding="utf-8-sig") as source, args.output.open("w", newline="", encoding="utf-8") as dest:
        writer = csv.DictWriter(dest, fieldnames=fields)
        writer.writeheader()
        for row in csv.DictReader(source):
            record = {k: row[k] for k in ("snapshot_id", "port", "snapshot_path", "sha256")}
            record.update(jumlah_motor_vps=row["jumlah_motor"], jumlah_mobil_vps=row["jumlah_mobil"], model_lokal_sha256=model_sha)
            root = (args.images / row["port"].upper()).resolve()
            path = (root / row["snapshot_path"]).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                record["status"] = "WAITING_IMAGE"
            elif hashlib.sha256(path.read_bytes()).hexdigest() != row["sha256"]:
                record["status"] = "HASH_MISMATCH"
            else:
                result = model.predict(str(path), imgsz=int(row["image_size"]), conf=float(row["confidence"]),
                                       iou=float(row["iou"]), classes=[2, 3], device=args.device, verbose=False)[0]
                labels = result.boxes.cls.int().cpu().tolist()
                motors, cars = labels.count(3), labels.count(2)
                dm, dc = motors-int(row["jumlah_motor"]), cars-int(row["jumlah_mobil"])
                record.update(jumlah_motor_lokal=motors, jumlah_mobil_lokal=cars, selisih_motor=dm,
                              selisih_mobil=dc, status="MATCH" if dm == dc == 0 else "DIFFERENCE")
            writer.writerow(record)


if __name__ == "__main__":
    main()
