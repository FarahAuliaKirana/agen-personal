import json

import asyncpg


async def buat_pool(url: str) -> asyncpg.Pool:
    return await asyncpg.create_pool(url, min_size=1, max_size=3)


def _ke_dict(row: asyncpg.Record) -> dict:
    data = dict(row)
    data["poin_penting"] = json.loads(data["poin_penting"])
    data["istilah"] = json.loads(data["istilah"])
    return data


async def cari_inbox(pool: asyncpg.Pool, url: str) -> dict | None:
    row = await pool.fetchrow("select * from inbox where url = $1", url)
    return _ke_dict(row) if row else None


async def ambil_inbox(pool: asyncpg.Pool, inbox_id: int) -> dict | None:
    row = await pool.fetchrow("select * from inbox where id = $1", inbox_id)
    return _ke_dict(row) if row else None


async def simpan_inbox(
    pool: asyncpg.Pool, *, sumber: str, url: str, penulis: str, isi_asli: str, p: dict
) -> None:
    await pool.execute(
        """
        insert into inbox (sumber, url, penulis, isi_asli, judul, ringkasan, poin_penting,
                           analogi, istilah, kategori, topik, keyakinan, alasan_keyakinan)
        values ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9::jsonb, $10, $11, $12, $13)
        on conflict (url) do nothing
        """,
        sumber, url, penulis, isi_asli,
        p["judul"], p["ringkasan"], json.dumps(p["poin_penting"]),
        p["analogi"], json.dumps(p["istilah"]),
        p["kategori"], p["topik"], p["keyakinan"], p["alasan_keyakinan"],
    )


async def hitung_per_kategori(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        "select kategori, count(*) as jumlah from inbox group by kategori order by jumlah desc"
    )


async def hitung_topik(pool: asyncpg.Pool, kategori: str, batas: int = 12) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        select t as topik, count(*) as jumlah
        from inbox, unnest(topik) as t
        where kategori = $1
        group by t
        order by jumlah desc, t
        limit $2
        """,
        kategori, batas,
    )


async def daftar_inbox(
    pool: asyncpg.Pool, kategori: str, topik: str | None, *, offset: int, limit: int
) -> tuple[list[asyncpg.Record], int]:
    rows = await pool.fetch(
        """
        select id, judul from inbox
        where kategori = $1 and ($2::text is null or $2::text = any(topik))
        order by dibuat_pada desc
        limit $3 offset $4
        """,
        kategori, topik, limit, offset,
    )
    total = await pool.fetchval(
        "select count(*) from inbox where kategori = $1 and ($2::text is null or $2::text = any(topik))",
        kategori, topik,
    )
    return rows, total



async def simpan_tugas(
    pool: asyncpg.Pool, *, judul: str, deadline, langkah_pertama: str
) -> int:
    return await pool.fetchval(
        "insert into tasks (judul, deadline, langkah_pertama) values ($1, $2, $3) returning id",
        judul, deadline, langkah_pertama,
    )


async def daftar_tugas_aktif(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        select id, judul, deadline, langkah_pertama from tasks
        where status = 'aktif'
        order by deadline nulls last, id
        """
    )




async def selesaikan_tugas(pool: asyncpg.Pool, tugas_id: int) -> str | None:
    return await pool.fetchval(
        """
        update tasks set status = 'selesai', selesai_pada = now()
        where id = $1 and status = 'aktif'
        returning judul
        """,
        tugas_id,
    )