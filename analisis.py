"""K-6: agen analisis keuangan. Model menulis SQL, database yang menjaga.

Setiap kueri model dijalankan di transaksi READ ONLY dengan role `analis` (lihat sql/005_analisis.sql),
yang hanya bisa SELECT dari view di skema `analisis`. Jadi perintah tulis, tabel tugas/checkpoint,
dan kueri yang terlalu lama ditolak oleh Postgres sendiri, bukan oleh prompt.
"""
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

import asyncpg
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import tool
from langchain_core.runnables import RunnableLambda

from asisten import WIB, PemilihModel

MAKS_KUERI = 6
MAKS_BARIS = 50
BATAS_WAKTU = "5s"
# lapisan kedua di atas role database: role login bisa dipulihkan dengan SET ROLE, jadi tolak dari awal
POLA_BOLEH = re.compile(r"^\s*(select|with)\b", re.I)
POLA_TERLARANG = re.compile(r"\bset_config\b|\bset\s+(local\s+|session\s+)?(role|session)\b|\breset\b", re.I)

SISTEM = """Kamu analis keuangan pribadi untuk satu mahasiswa. Hari ini {hari_ini}.
Data transaksi tercatat dari {awal} sampai {akhir}.
Jawab pertanyaan user dengan menjalankan SQL PostgreSQL lewat tool jalankan_sql. Kamu hanya bisa membaca.

Tabel (semua jumlah dalam rupiah dan selalu positif):
transaksi(id, tanggal date, tipe, kategori, kelompok, akun, ke_akun, jumlah bigint, keterangan, orang, sumber)
  tipe:
    'Pengeluaran'    uang dipakai. kategori terisi, kelompok 'Kebutuhan' | 'Keinginan' | 'Lainnya'.
    'Pemasukan'      uang masuk. kategori terisi, kelompok null.
    'Transfer'       pindah antar akun sendiri (akun -> ke_akun). BUKAN pengeluaran atau pemasukan.
    'Pinjamkan'      user meminjamkan uang ke orang; 'Dibayar Balik' orang itu mengembalikan.
    'Pinjam'         user meminjam dari orang; 'Bayar Utang' user mengembalikan.
    'Saldo Awal'     saldo pembuka akun, bukan pemasukan.
  keterangan: nama toko dan catatan user, teks bebas. Cari dengan ilike '%kata%'.
  orang: nama orang untuk tipe pinjam-meminjam.
kategori(nama, tipe, kelompok, anggaran_bulanan)   anggaran per bulan; null atau 0 berarti tanpa anggaran.
  Nama kategori bisa sama di tipe berbeda (misalnya 'Lain-lain'): join selalu pakai nama DAN tipe,
  dan beri alias tabel karena kolom tipe ada di kedua tabel.
akun(nama, jenis, aktif)

Aturan:
- Semua angka WAJIB dihitung oleh SQL (sum, count, avg, selisih, persen). Jangan menghitung sendiri.
- "Pengeluaran", "boros", "belanja" = SEMUA transaksi tipe 'Pengeluaran', semua kategori ikut dihitung.
  Jangan membuang kategori apa pun kecuali user memintanya. Kategori 'Kendaraan & Parkir' terpisah dari 'Transport'.
- Orang yang masih utang ke user = sum Pinjamkan - sum Dibayar Balik per orang, yang hasilnya > 0.
  Utang user = sum Pinjam - sum Bayar Utang per orang, yang hasilnya > 0.
- Bulan tanpa tahun berarti bulan itu yang terakhir sebelum hari ini. "Bulan ini" = bulan hari ini.
- Kalau hasilnya kosong karena di luar rentang data, bilang datanya baru ada sampai {akhir}.
- Sebisa mungkin jawab dengan satu kueri. Maksimal {maks} kueri. Kalau kueri error, baca pesannya lalu perbaiki.
- Pertanyaan yang tidak bisa dijawab dari data ini, atau permintaan mengubah data, bilang terus terang.

Jawaban:
- Bahasa Indonesia santai, singkat (maksimal 8 baris), teks biasa tanpa markdown.
- Rupiah ditulis lengkap seperti Rp1.234.567, jangan dibulatkan jadi "1,2 juta".
- Sebut periodenya dengan nama bulan dan tahun. Jangan bilang "bulan lalu" kecuali memang bulan sebelum bulan hari ini.
- Sebut periodenya. Kalau ada insight yang jelas (naik/turun, lewat anggaran), tambahkan satu kalimat."""


@dataclass
class HasilAnalisis:
    jawaban: str
    kueri: list[str] = field(default_factory=list)  # semua kueri yang dijalankan, termasuk yang error
    kueri_error: int = 0
    kueri_dipakai: list[str] = field(default_factory=list)  # yang berhasil, ditampilkan ke user


def teks_nilai(v) -> str:
    if v is None:
        return "null"
    if isinstance(v, Decimal):
        return str(int(v)) if v == v.to_integral_value() else str(round(v, 2))
    if isinstance(v, float):
        return str(round(v, 2))
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return str(v)


def format_baris(rows: list[asyncpg.Record]) -> str:
    if not rows:
        return "(0 baris)"
    isi = ["\t".join(rows[0].keys())]
    isi += ["\t".join(teks_nilai(v) for v in r.values()) for r in rows[:MAKS_BARIS]]
    if len(rows) > MAKS_BARIS:
        isi.append(f"... {len(rows) - MAKS_BARIS} baris lagi tidak ditampilkan. Pakai agregasi atau limit.")
    return "\n".join(isi)


async def jalankan_sql(pool: asyncpg.Pool, sql: str) -> str:
    """Jalankan satu kueri sebagai role analis, read-only, dengan batas waktu. Error dikembalikan sebagai teks
    supaya model bisa memperbaiki kuerinya."""
    sql = re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S).strip().rstrip(";")
    if not POLA_BOLEH.match(sql) or POLA_TERLARANG.search(sql):
        return "ERROR: hanya satu kueri SELECT (boleh diawali WITH) yang diizinkan."
    try:
        async with pool.acquire() as conn, conn.transaction(readonly=True):
            await conn.execute(
                f"set local role analis; set local search_path = analisis; set local statement_timeout = '{BATAS_WAKTU}'")
            rows = await conn.fetch(sql)  # protokol extended: satu perintah saja
    except (asyncpg.PostgresError, asyncpg.InterfaceError) as e:
        return f"ERROR: {e}"
    return format_baris(rows)


@tool
def jalankan_sql_tool(sql: str) -> str:
    """Jalankan satu kueri SELECT PostgreSQL pada tabel transaksi, kategori, dan akun. Hasilnya maksimal 50 baris.

    Args:
        sql: Satu kueri SELECT (boleh pakai WITH). Hitung angka di SQL, misalnya sum(jumlah).
    """
    raise NotImplementedError  # dijalankan oleh Analis, bukan langsung


jalankan_sql_tool.name = "jalankan_sql"


def teks_jawaban(pesan: AIMessage) -> str:
    return pesan.text if isinstance(pesan.text, str) else pesan.text()


class Analis:
    def __init__(self, pool: asyncpg.Pool, model_ids: list[str] | None = None):
        self.pool = pool
        if model_ids:  # eval: satu model tertentu, tanpa cadangan
            ids = model_ids
        else:
            ids = ["google_genai:gemini-3.1-flash-lite"]
            if os.environ.get("GROQ_API_KEY"):
                ids.append(f"groq:{os.environ['GROQ_MODEL']}")
            ids.append("google_genai:gemini-3.8-flash")
        self.model = PemilihModel([
            (m, init_chat_model(m, temperature=0, max_retries=0, timeout=60).bind_tools([jalankan_sql_tool]))
            for m in ids
        ])
        self._jalan = RunnableLambda(self._tanya, name="analisis")

    async def tanya(self, pertanyaan: str, config: dict | None = None) -> HasilAnalisis:
        return await self._jalan.ainvoke(pertanyaan, config)

    async def _tanya(self, pertanyaan: str, config=None) -> HasilAnalisis:
        awal, akhir = await self.pool.fetchrow("select min(tanggal), max(tanggal) from transaksi")
        pesan = [
            SystemMessage(SISTEM.format(hari_ini=datetime.now(WIB).strftime("%A %Y-%m-%d"),
                                        awal=awal, akhir=akhir, maks=MAKS_KUERI)),
            HumanMessage(pertanyaan),
        ]
        hasil = HasilAnalisis(jawaban="")
        while True:
            ai = await self.model.ainvoke(pesan, config)
            pesan.append(ai)
            if not ai.tool_calls:
                hasil.jawaban = teks_jawaban(ai).strip() or "Maaf, aku belum bisa menjawab itu."
                return hasil
            for c in ai.tool_calls:
                if len(hasil.kueri) >= MAKS_KUERI:
                    isi = "ERROR: batas kueri habis. Jawab sekarang dengan data yang sudah ada."
                else:
                    sql = str(c["args"].get("sql", ""))
                    hasil.kueri.append(sql)
                    isi = await jalankan_sql(self.pool, sql)
                    if isi.startswith("ERROR"):
                        hasil.kueri_error += 1
                    else:
                        hasil.kueri_dipakai.append(sql)
                pesan.append(ToolMessage(content=isi, tool_call_id=c["id"], name=c["name"]))
            if len(hasil.kueri) >= MAKS_KUERI and sum(isinstance(m, AIMessage) for m in pesan) > MAKS_KUERI + 1:
                hasil.jawaban = "Maaf, pertanyaannya belum bisa aku jawab. Coba dipecah jadi lebih sederhana ya."
                return hasil
