"""Eval agen keuangan lewat chat: apakah pesan diterjemahkan ke aksi yang benar?

Jalankan dari folder proyek:
    uv run python -m eval.eval_chat                                  # model bawaan (Flash-Lite)
    uv run python -m eval.eval_chat groq:qwen/qwen3.8-27b             # model lain
    uv run python -m eval.eval_chat google_genai:gemini-3.1-flash-lite groq:qwen/qwen3.8-27b

Yang diuji adalah SISTEM, bukan model saja: prompt + tool + pengaman akun ikut jalan.
Tidak ada data yang disimpan: tool tulis berhenti di konfirmasi (interrupt) dan tidak pernah disetujui.
"""
import asyncio
import json
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

import asyncpg
from dotenv import load_dotenv
from langchain.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

load_dotenv()
import os  # noqa: E402

import asisten  # noqa: E402

FOLDER = Path(__file__).parent
BAWAAN = ["google_genai:gemini-3.1-flash-lite"]
# jeda antar kasus supaya tidak kena batas kuota tier gratis.
# Groq dibatasi 7.000 token input per menit, satu request agen ini ~1.800 token, jadi butuh ~16 detik.
JEDA_DETIK = {"groq": 16.0}
JEDA_BAWAAN = 4.5
JEDA_ULANG_DETIK = 30  # kalau error (biasanya kuota), tunggu lalu coba sekali lagi
FIELD = ["tipe", "jumlah", "akun", "ke_akun", "kategori", "orang"]


def baca_kasus() -> list[dict]:
    with open(FOLDER / "kasus_chat.jsonl", encoding="utf-8") as f:
        return [json.loads(baris) for baris in f if baris.strip()]


async def jalankan_satu(agen, kasus: dict) -> dict:
    """Kirim satu pesan, lalu baca apa yang dilakukan sistem."""
    config = {"configurable": {"thread_id": kasus["id"]}}
    mulai = time.perf_counter()
    hasil = await agen.ainvoke({"messages": [HumanMessage(kasus["pesan"])]}, config)
    detik = time.perf_counter() - mulai
    pesan = hasil["messages"]

    if "__interrupt__" in hasil:  # tool tulis menunggu konfirmasi: ambil argumennya
        call = next(c for c in pesan[-1].tool_calls if c["name"] == "catat_transaksi")
        return {"hasil": "catat", "args": call["args"], "detik": detik}

    tools = [m.name for m in pesan if isinstance(m, ToolMessage)]
    for nama in ("lihat_saldo", "ringkasan_bulan"):
        if nama in tools:
            return {"hasil": nama, "detik": detik}
    terakhir = pesan[-1]
    teks = terakhir.text if isinstance(terakhir, AIMessage) else ""
    if "semua model AI lagi penuh" in teks:
        return {"hasil": "error", "detik": detik}
    # tidak ada tool yang jalan: model membalas dengan teks (diharapkan berupa pertanyaan balik)
    return {"hasil": "tanya", "teks": teks[:120], "detik": detik,
            "dicegat": "catat_transaksi" in tools}  # True kalau pengaman akun yang memaksa bertanya


def nilai(kasus: dict, out: dict) -> dict:
    """Bandingkan keluaran dengan jawaban benar, per field."""
    harap = kasus["harap"]
    skor = {"hasil": out["hasil"] == harap["hasil"]}
    if harap["hasil"] == "catat" and out["hasil"] == "catat":
        args = out["args"]
        for f in FIELD:
            if f not in harap:
                continue
            dapat = args.get(f)
            if f == "kategori":
                skor[f] = dapat in harap[f]
            elif f == "orang":
                skor[f] = (dapat or "").strip().lower() == harap[f].lower()
            elif f == "jumlah":
                skor[f] = int(dapat or 0) == harap[f]
            else:
                skor[f] = dapat == harap[f]
    skor["benar_semua"] = all(skor.values())
    return skor


async def eval_model(pool, model_id: str | None, kasus: list[dict]) -> dict:
    agen = asisten.buat_asisten(pool, InMemorySaver(), [model_id] if model_id else None)
    baris = []
    for i, k in enumerate(kasus):
        for percobaan in range(2):
            try:
                # thread baru per percobaan supaya sisa percobaan gagal tidak ikut terbaca
                out = await jalankan_satu(agen, {**k, "id": f"{k['id']}-{percobaan}"})
            except Exception as e:  # satu kasus gagal jangan menghentikan semuanya
                out = {"hasil": "error", "pesan_error": f"{type(e).__name__}: {e}"[:200], "detik": 0}
            if out["hasil"] != "error":
                break
            await asyncio.sleep(JEDA_ULANG_DETIK)
        out["percobaan"] = percobaan + 1
        skor = nilai(k, out)
        tanda = "✅" if skor["benar_semua"] else "❌"
        salah = [f for f, v in skor.items() if not v and f != "benar_semua"]
        ulang = " (diulang)" if out["percobaan"] > 1 else ""
        print(f"  {tanda} {k['id']:<18} {out['hasil']:<15} {out['detik']:5.1f}s{ulang}  "
              f"{'salah: ' + ', '.join(salah) if salah else ''}", flush=True)
        if not skor["benar_semua"] and out["hasil"] == "catat":
            print(f"      dapat: { {f: out['args'].get(f) for f in FIELD if out['args'].get(f) is not None} }", flush=True)
        baris.append({"id": k["id"], "pesan": k["pesan"], "harap": k["harap"], "keluaran": out, "skor": skor})
        if i < len(kasus) - 1:
            await asyncio.sleep(JEDA_DETIK.get((model_id or "").split(":")[0], JEDA_BAWAAN))
    return ringkas(model_id or "bawaan", baris)


def ringkas(model: str, baris: list[dict]) -> dict:
    def persen(field: str) -> str:
        nilai = [b["skor"][field] for b in baris if field in b["skor"]]
        return f"{sum(nilai)}/{len(nilai)}" if nilai else "-"

    waktu = [b["keluaran"]["detik"] for b in baris if b["keluaran"]["hasil"] != "error"]
    return {
        "model": model,
        "benar_semua": persen("benar_semua"),
        "aksi_tepat": persen("hasil"),
        **{f: persen(f) for f in FIELD},
        "error": sum(b["keluaran"]["hasil"] == "error" for b in baris),
        "median_detik": round(statistics.median(waktu), 1) if waktu else None,
        "kasus": baris,
    }


async def main(model_ids: list[str]):
    kasus = baca_kasus()
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], min_size=1, max_size=2, statement_cache_size=0)
    hasil = []
    try:
        for m in model_ids:
            print(f"\n=== {m} ({len(kasus)} kasus)")
            hasil.append(await eval_model(pool, m, kasus))
    finally:
        await pool.close()

    print("\n" + " | ".join(["model", "benar semua", "aksi", "tipe", "jumlah", "akun", "kategori", "error", "median"]))
    for h in hasil:
        print(" | ".join(str(x) for x in [h["model"], h["benar_semua"], h["aksi_tepat"], h["tipe"], h["jumlah"],
                                          h["akun"], h["kategori"], h["error"], f"{h['median_detik']}s"]))
    keluar = FOLDER / "hasil" / f"chat-{datetime.now():%Y%m%d-%H%M%S}.json"
    keluar.parent.mkdir(exist_ok=True)
    keluar.write_text(json.dumps(hasil, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"\nDetail tersimpan di {keluar}")


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main(sys.argv[1:] or BAWAAN))
