from datetime import date

import asyncpg

TIPE_MASUK = ("Saldo Awal", "Pemasukan", "Dibayar Balik", "Pinjam")  # menambah saldo akun
TIPE_UTANG = ("Pinjamkan", "Dibayar Balik", "Pinjam", "Bayar Utang")  # wajib ada nama orang


def rupiah(n: int) -> str:
    """15000 -> 'Rp15.000' (titik sebagai pemisah ribuan, gaya Indonesia)."""
    tanda = "-" if n < 0 else ""
    return f"{tanda}Rp{abs(n):,}".replace(",", ".")


def awal_bulan(d: date) -> date:
    return d.replace(day=1)


# ---------- data referensi ----------
async def daftar_referensi(pool: asyncpg.Pool) -> dict:
    """Akun dan kategori yang sah. Dipakai di prompt supaya LLM hanya memilih dari daftar ini."""
    akun = await pool.fetch("select nama from akun where aktif order by nama")
    kategori = await pool.fetch("select nama, tipe from kategori order by tipe, nama")
    return {
        "akun": [r["nama"] for r in akun],
        "pengeluaran": [r["nama"] for r in kategori if r["tipe"] == "Pengeluaran"],
        "pemasukan": [r["nama"] for r in kategori if r["tipe"] == "Pemasukan"],
    }


async def kategori_populer(pool: asyncpg.Pool, tipe: str, batas: int = 8) -> list[str]:
    """Kategori yang paling sering dipakai 90 hari terakhir dari transaksi terakhir, untuk tombol pilihan cepat."""
    rows = await pool.fetch(
        """
        select kategori from transaksi
        where tipe = $1 and kategori is not null
          and tanggal > (select max(tanggal) from transaksi) - 90
          and kategori not in ('Tunai Tak Tercatat', 'Penyesuaian Saldo')
        group by kategori order by count(*) desc limit $2
        """,
        tipe, batas,
    )
    return [r["kategori"] for r in rows]


# ---------- tulis ----------
async def simpan_transaksi(
    pool: asyncpg.Pool,
    *,
    tanggal: date,
    tipe: str,
    akun: str,
    jumlah: int,
    kategori: str | None = None,
    ke_akun: str | None = None,
    keterangan: str | None = None,
    orang: str | None = None,
    sumber: str = "chat",
    kategori_dari: str | None = "model",
    keyakinan: float | None = None,
) -> int:
    """Simpan satu transaksi. Aturan bisnis (transfer wajib ke_akun, kategori harus sah, dll)
    dijaga oleh CHECK dan FOREIGN KEY di database, jadi kalau LLM salah, insert-nya ditolak."""
    return await pool.fetchval(
        """
        insert into transaksi (tanggal, tipe, kategori, akun, ke_akun, jumlah, keterangan,
                               orang, sumber, kategori_dari, keyakinan)
        values ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
        returning id
        """,
        tanggal, tipe, kategori, akun, ke_akun, jumlah, keterangan,
        orang, sumber, kategori_dari, keyakinan,
    )


# ---------- baca ----------
async def saldo_per_akun(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        select a.nama,
               coalesce(sum(case
                 when t.akun = a.nama and t.tipe = any($1::text[]) then t.jumlah
                 when t.akun = a.nama then -t.jumlah
                 when t.ke_akun = a.nama then t.jumlah
               end), 0)::bigint as saldo
        from akun a
        left join transaksi t on a.nama in (t.akun, t.ke_akun)
        where a.aktif
        group by a.nama
        order by saldo desc
        """,
        list(TIPE_MASUK),
    )


async def ringkasan_bulan(pool: asyncpg.Pool, bulan: date) -> dict:
    """Pemasukan, pengeluaran, dan realisasi vs anggaran per kategori untuk satu bulan.
    UKT tidak dihitung karena uangnya cuma numpang lewat."""
    mulai = awal_bulan(bulan)
    total = await pool.fetchrow(
        """
        select
          coalesce(sum(jumlah) filter (where tipe = 'Pemasukan' and kategori <> 'Dana UKT'), 0)::bigint as pemasukan,
          coalesce(sum(jumlah) filter (where tipe = 'Pengeluaran' and kategori <> 'UKT'), 0)::bigint as pengeluaran
        from transaksi
        where tanggal >= $1 and tanggal < ($1::date + interval '1 month')
        """,
        mulai,
    )
    per_kategori = await pool.fetch(
        """
        select k.nama as kategori, k.kelompok, k.anggaran_bulanan as anggaran,
               coalesce(sum(t.jumlah), 0)::bigint as realisasi
        from kategori k
        left join transaksi t
          on t.kategori = k.nama and t.tipe = k.tipe
         and t.tanggal >= $1 and t.tanggal < ($1::date + interval '1 month')
        where k.tipe = 'Pengeluaran' and k.nama <> 'UKT'
        group by k.nama, k.kelompok, k.anggaran_bulanan
        order by realisasi desc
        """,
        mulai,
    )
    return {"bulan": mulai, **dict(total), "per_kategori": [dict(r) for r in per_kategori]}


# ---------- format untuk Telegram ----------
def format_saldo(rows: list[asyncpg.Record]) -> str:
    baris = [f"• {r['nama']}: {rupiah(r['saldo'])}" for r in rows]
    total = sum(r["saldo"] for r in rows)
    return "💰 Saldo sekarang\n" + "\n".join(baris) + f"\n\nTotal: {rupiah(total)}"


def format_ringkasan(r: dict) -> str:
    selisih = r["pemasukan"] - r["pengeluaran"]
    baris = [
        f"📊 {r['bulan']:%B %Y}",
        f"⬇️ Masuk: {rupiah(r['pemasukan'])}",
        f"⬆️ Keluar: {rupiah(r['pengeluaran'])}",
        f"{'✅' if selisih >= 0 else '⚠️'} Selisih: {rupiah(selisih)}",
        "",
        "Pengeluaran terbesar:",
    ]
    for k in [k for k in r["per_kategori"] if k["realisasi"] > 0][:5]:
        catatan = ""
        if k["anggaran"] and k["realisasi"] > k["anggaran"]:
            catatan = f"  (lewat {rupiah(k['realisasi'] - k['anggaran'])})"
        baris.append(f"• {k['kategori']}: {rupiah(k['realisasi'])}{catatan}")
    return "\n".join(baris)