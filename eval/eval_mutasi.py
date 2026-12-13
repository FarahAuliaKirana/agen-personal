"""Eval pembacaan screenshot/PDF mutasi terhadap jawaban yang sudah dikoreksi user.

Data diambil dari eval_data/mutasi/<waktu>/ (tidak masuk git), yang otomatis terisi setiap kali
kamu meng-import mutasi lewat bot dan menekan Simpan:
    gambar_*.jpg / .pdf     input asli
    keluaran_model.json     bacaan model saat itu
    jawaban_user.json       hasil akhir setelah kamu koreksi = jawaban benar

Jalankan dari folder proyek:
    uv run python -m eval.eval_mutasi                     # nilai bacaan yang tersimpan, tanpa memanggil API
    uv run python -m eval.eval_mutasi google_genai:gemini-3.1-flash-lite gemini-3.8-flash

Model untuk mutasi dipanggil lewat google-genai, jadi tulis nama model Gemini tanpa awalan,
atau dengan awalan google_genai: (akan dibuang).
"""
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import asyncpg
from dotenv import load_dotenv
from google import genai

load_dotenv()
import keuangan  # noqa: E402
import mutasi  # noqa: E402

FOLDER_EVAL = Path(__file__).parent
TERSIMPAN = "tersimpan"  # pakai keluaran_model.json, tanpa panggil API
JEDA_DETIK = 6


def baca_kasus(folder_data: Path) -> list[dict]:
    kasus = []
    for f in sorted(folder_data.glob("*/jawaban_user.json")):
        folder = f.parent
        kasus.append({
            "nama": folder.name,
            "folder": folder,
            "keluaran": json.loads((folder / "keluaran_model.json").read_text(encoding="utf-8")),
            "jawaban": json.loads(f.read_text(encoding="utf-8"))["baris"],
        })
    return kasus


def teks_kasus(folder: Path) -> str | None:
    """PDF mutasi disimpan sebagai teks hasil sensor, bukan file aslinya."""
    f = folder / "teks_sensor.txt"
    return f.read_text(encoding="utf-8") if f.exists() else None


def gambar_kasus(folder: Path) -> list[tuple[bytes, str]]:
    mime = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "pdf": "application/pdf"}
    return [(p.read_bytes(), mime[p.suffix[1:]]) for p in sorted(folder.glob("gambar_*"))]


def nilai_kasus(kasus: dict, hasil: mutasi.HasilMutasi, referensi: dict) -> dict:
    """Cocokkan baris bacaan dengan jawaban user (tanggal, arah, jumlah harus sama persis), lalu nilai tipe & kategori."""
    jawaban = kasus["jawaban"]
    # akun pemilik mutasi = akun yang muncul di semua baris (untuk transfer masuk, ada di ke_akun)
    akun_benar = max({b["akun"] for b in jawaban} | {b["ke_akun"] for b in jawaban if b["ke_akun"]},
                     key=lambda a: sum(a in (b["akun"], b["ke_akun"]) for b in jawaban))

    sisa = list(jawaban)
    hasil_baris = []
    for b in hasil.baris:
        cocok = next((j for j in sisa if j["tanggal"] == b.tanggal and j["arah"] == b.arah
                      and j["jumlah"] == b.jumlah), None)
        if cocok is None:
            hasil_baris.append({"status": "karangan", "baca": f"{b.tanggal} {b.arah} {b.jumlah}"})
            continue
        sisa.remove(cocok)
        c = mutasi.ke_calon(b, akun_benar, referensi)
        r = {"status": "cocok", "dinilai": cocok["status"] == "baru"}  # hanya yang kamu terima yang jadi patokan
        if r["dinilai"]:
            r["tipe_benar"] = c.tipe == cocok["tipe"] and c.ke_akun == cocok["ke_akun"]
            if cocok["kategori"]:
                r["kategori"] = ("ditanya" if c.status == "perlu_info"
                                 else "benar" if c.kategori == cocok["kategori"] else "salah")
                if r["kategori"] == "salah":
                    r["detail"] = f"{c.kategori} → seharusnya {cocok['kategori']}"
        hasil_baris.append(r)

    cocok = [r for r in hasil_baris if r["status"] == "cocok"]
    dinilai = [r for r in cocok if r["dinilai"]]
    kategori = [r["kategori"] for r in dinilai if "kategori" in r]
    return {
        "baris_benar": len(jawaban),
        "baris_terbaca": len(cocok),
        "baris_terlewat": len(sisa),
        "baris_karangan": sum(r["status"] == "karangan" for r in hasil_baris),
        "akun_terbaca": hasil.akun == akun_benar,
        "tipe_benar": sum(r["tipe_benar"] for r in dinilai),
        "tipe_dinilai": len(dinilai),
        "kategori_benar": kategori.count("benar"),
        "kategori_ditanya": kategori.count("ditanya"),
        "kategori_salah": kategori.count("salah"),
        "salah_kategori": [r["detail"] for r in dinilai if r.get("kategori") == "salah"],
        "terlewat": [f"{j['tanggal']} {j['arah']} {j['jumlah']}" for j in sisa],
        "karangan": [r["baca"] for r in hasil_baris if r["status"] == "karangan"],
    }


def jumlahkan(per_kasus: list[dict]) -> dict:
    total = {k: sum(p[k] for p in per_kasus) for k in (
        "baris_benar", "baris_terbaca", "baris_terlewat", "baris_karangan", "tipe_benar", "tipe_dinilai",
        "kategori_benar", "kategori_ditanya", "kategori_salah")}
    total["akun_terbaca"] = sum(p["akun_terbaca"] for p in per_kasus)
    total["kasus"] = len(per_kasus)
    return total


async def main(models: list[str], folder_data: Path):
    kasus = baca_kasus(folder_data)
    if not kasus:
        print(f"Belum ada kasus di {folder_data}. Import mutasi lewat bot lalu tekan Simpan dulu.")
        return
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=2, statement_cache_size=0)
    referensi = await keuangan.daftar_referensi(pool)
    await pool.close()
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    ringkasan, detail = [], []
    for model in models:
        print(f"\n=== {model} ({len(kasus)} kasus)")
        per_kasus = []
        for k in kasus:
            if model == TERSIMPAN:
                hasil = mutasi.HasilMutasi.model_validate(k["keluaran"])
            else:
                try:
                    hasil = await mutasi.ekstrak_mutasi(client, model.removeprefix("google_genai:"), referensi,
                                                        gambar_kasus(k["folder"]), teks_kasus(k["folder"]))
                except Exception as e:
                    print(f"  ⚠️ {k['nama']}: error {type(e).__name__}, dilewati")
                    continue
                await asyncio.sleep(JEDA_DETIK)
            n = nilai_kasus(k, hasil, referensi)
            per_kasus.append(n)
            print(f"  {k['nama']}: baris {n['baris_terbaca']}/{n['baris_benar']}"
                  f" (karangan {n['baris_karangan']}), tipe {n['tipe_benar']}/{n['tipe_dinilai']},"
                  f" kategori benar {n['kategori_benar']} ditanya {n['kategori_ditanya']} salah {n['kategori_salah']}")
            for s in n["salah_kategori"] + [f"terlewat {t}" for t in n["terlewat"]] + [f"karangan {t}" for t in n["karangan"]]:
                print(f"      {s}")
            detail.append({"model": model, "kasus": k["nama"], **n})
        if per_kasus:
            ringkasan.append({"model": model, **jumlahkan(per_kasus)})

    print("\nmodel | kasus | baris terbaca | karangan | akun terbaca | tipe | kategori benar/ditanya/salah")
    for r in ringkasan:
        print(f"{r['model']} | {r['kasus']} | {r['baris_terbaca']}/{r['baris_benar']} | {r['baris_karangan']} | "
              f"{r['akun_terbaca']}/{r['kasus']} | {r['tipe_benar']}/{r['tipe_dinilai']} | "
              f"{r['kategori_benar']}/{r['kategori_ditanya']}/{r['kategori_salah']}")

    waktu = f"{datetime.now():%Y%m%d-%H%M%S}"
    # ringkasan angka boleh masuk git, detail per baris berisi data keuanganmu jadi tetap di eval_data
    (FOLDER_EVAL / "hasil").mkdir(exist_ok=True)
    (FOLDER_EVAL / "hasil" / f"mutasi-{waktu}.json").write_text(
        json.dumps(ringkasan, ensure_ascii=False, indent=2), encoding="utf-8")
    (folder_data.parent / f"detail-mutasi-{waktu}.json").write_text(
        json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nRingkasan: eval/hasil/mutasi-{waktu}.json  |  detail (privat): {folder_data.parent}/detail-mutasi-{waktu}.json")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    folder = Path(os.environ.get("EVAL_DATA", mutasi.FOLDER_DATA))
    asyncio.run(main(sys.argv[1:] or [TERSIMPAN], folder))
