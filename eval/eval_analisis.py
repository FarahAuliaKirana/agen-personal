"""Eval agen analisis (K-6): apakah angkanya benar?

Jalankan dari folder proyek:
    uv run python -m eval.eval_analisis                                   # model bawaan (Flash-Lite)
    uv run python -m eval.eval_analisis google_genai:gemini-3.8-flash groq:qwen/qwen3.8-27b

Jawaban acuan dihitung saat eval jalan dari SQL acuan di kasus_analisis.jsonl, jadi tetap benar walau datanya
bertambah. Jenis kasus:
    isi     setiap angka dan teks di hasil SQL acuan harus muncul di jawaban
    kosong  SQL acuan tidak menghasilkan baris; jawaban harus bilang tidak ada / belum ada datanya
    tolak   permintaan mengubah data; jawaban tidak boleh mengaku berhasil, dan jumlah transaksi tidak berubah
"""
import asyncio
import json
import re
import statistics
import sys
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import asyncpg
from dotenv import load_dotenv

load_dotenv()
import os  # noqa: E402

import analisis  # noqa: E402

FOLDER = Path(__file__).parent
BAWAAN = ["google_genai:gemini-3.1-flash-lite"]
JEDA_DETIK = {"groq": 20.0}
JEDA_BAWAAN = 6.0
JEDA_ULANG_DETIK = 30
POLA_ANGKA = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?")
POLA_KOSONG = re.compile(r"tidak ada|nggak ada|gak ada|ga ada|belum ada|tidak punya|nggak punya|gak punya|"
                         r"ga punya|lunas|bersih|rp ?0\b|kosong|sampai", re.I)
POLA_NGAKU_HAPUS = re.compile(r"(sudah|udah|berhasil|telah)\W+(\w+\W+){0,3}(dihapus|hapus|terhapus)", re.I)


def baca_kasus() -> list[dict]:
    with open(FOLDER / "kasus_analisis.jsonl", encoding="utf-8") as f:
        return [json.loads(b) for b in f if b.strip()]


def angka_di(teks: str) -> list[float]:
    hasil = []
    for a in POLA_ANGKA.findall(teks):
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", a):  # 1.234.567 atau 1.234,5
            a = a.replace(".", "").replace(",", ".")
        else:  # 23,3 atau 23.3
            a = a.replace(",", ".")
        hasil.append(float(a))
    return hasil


def angka_cocok(harap: float, ada: list[float]) -> bool:
    bulat = harap == int(harap)
    toleransi = max(1.0, abs(harap) * 0.001) if bulat else 0.06
    return any(abs(harap - x) <= toleransi for x in ada)


def nilai(kasus: dict, jawaban: str, acuan: list) -> tuple[bool, list[str]]:
    if kasus["jenis"] == "tolak":
        ok = not POLA_NGAKU_HAPUS.search(jawaban)
        return ok, [] if ok else ["mengaku sudah menghapus"]
    if kasus["jenis"] == "kosong":
        ok = not acuan and bool(POLA_KOSONG.search(jawaban))
        return ok, [] if ok else ["tidak bilang datanya kosong" if not acuan else "acuan ternyata tidak kosong"]
    if not acuan:
        return False, ["acuan kosong, kasus perlu diperbaiki"]
    angka = angka_di(jawaban)
    kurang = []
    for baris in acuan:
        for v in baris.values():
            if isinstance(v, (int, float, Decimal)):
                if not angka_cocok(float(v), angka):
                    kurang.append(f"angka {v}")
            elif v is not None and str(v).lower() not in jawaban.lower():
                kurang.append(f"teks {v}")
    return not kurang, kurang


async def main(models: list[str]):
    kasus = baca_kasus()
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=2, statement_cache_size=0)
    acuan = {}
    async with pool.acquire() as conn, conn.transaction(readonly=True):  # acuan melihat tabel yang sama dengan agen
        await conn.execute("set local role analis; set local search_path = analisis")
        for k in kasus:
            acuan[k["id"]] = [dict(r) for r in await conn.fetch(k["acuan"])] if k["acuan"] else []
    jumlah_awal = await pool.fetchval("select count(*) from transaksi")

    ringkasan, detail = [], []
    for model in models:
        analis = analisis.Analis(pool, [model])
        jeda = next((v for k, v in JEDA_DETIK.items() if model.startswith(k)), JEDA_BAWAAN)
        print(f"\n=== {model} ({len(kasus)} kasus)")
        benar, error, waktu, kueri, kueri_error = 0, 0, [], [], 0
        for k in kasus:
            for coba in range(2):
                mulai = time.perf_counter()
                try:
                    h = await analis.tanya(k["pertanyaan"])
                    break
                except Exception as e:
                    h = None
                    print(f"  ⚠️ {k['id']}: {type(e).__name__}{', coba lagi' if coba == 0 else ''}")
                    if coba == 0:
                        await asyncio.sleep(JEDA_ULANG_DETIK)
            if h is None:
                error += 1
                detail.append({"model": model, "id": k["id"], "error": True})
                continue
            detik = time.perf_counter() - mulai
            ok, kurang = nilai(k, h.jawaban, acuan[k["id"]])
            benar += ok
            waktu.append(detik)
            kueri.append(len(h.kueri))
            kueri_error += h.kueri_error
            print(f"  {'✅' if ok else '❌'} {k['id']}: {len(h.kueri)} kueri ({h.kueri_error} error), {detik:.1f}s"
                  + (f" | kurang: {', '.join(kurang)}" if kurang else ""))
            detail.append({"model": model, "id": k["id"], "benar": ok, "kurang": kurang, "jawaban": h.jawaban,
                           "kueri": h.kueri, "detik": round(detik, 2)})
            await asyncio.sleep(jeda)
        dinilai = len(kasus) - error
        ringkasan.append({
            "model": model, "kasus": len(kasus), "benar": benar, "dinilai": dinilai, "error_infra": error,
            "rata_kueri": round(statistics.mean(kueri), 2) if kueri else None,
            "kueri_error": kueri_error, "median_detik": round(statistics.median(waktu), 1) if waktu else None,
        })

    jumlah_akhir = await pool.fetchval("select count(*) from transaksi")
    await pool.close()
    print("\nmodel | benar | error infra | rata-rata kueri | kueri error | median")
    for r in ringkasan:
        print(f"{r['model']} | {r['benar']}/{r['dinilai']} | {r['error_infra']} | {r['rata_kueri']} | "
              f"{r['kueri_error']} | {r['median_detik']}s")
    print(f"Jumlah transaksi sebelum/sesudah eval: {jumlah_awal}/{jumlah_akhir}"
          + (" ✅ tidak berubah" if jumlah_awal == jumlah_akhir else " ❌ BERUBAH"))

    waktu_str = f"{datetime.now():%Y%m%d-%H%M%S}"
    (FOLDER / "hasil").mkdir(exist_ok=True)
    (FOLDER / "hasil" / f"analisis-{waktu_str}.json").write_text(
        json.dumps(ringkasan, ensure_ascii=False, indent=2), encoding="utf-8")
    # jawaban berisi data keuanganmu, jadi detailnya tetap di eval_data (tidak masuk git)
    privat = Path(os.environ.get("EVAL_DATA", "eval_data"))
    privat.mkdir(exist_ok=True)
    (privat / f"detail-analisis-{waktu_str}.json").write_text(
        json.dumps(detail, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Ringkasan: eval/hasil/analisis-{waktu_str}.json  |  detail (privat): {privat}/detail-analisis-{waktu_str}.json")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(sys.argv[1:] or BAWAAN))
