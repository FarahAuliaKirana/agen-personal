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
    judul = await pool.fetchval(
        """
        update tasks set status = 'selesai', selesai_pada = now()
        where id = $1 and status = 'aktif'
        returning judul
        """,
        tugas_id,
    )
    await pool.execute(
        "update reminders set status = 'dibatalkan' where tugas_id = $1 and status in ('terjadwal', 'terkirim')",
        tugas_id,
    )
    return judul




async def tambah_reminder(pool: asyncpg.Pool, tugas_id: int, waktu_kirim) -> None:
    await pool.execute(
        "insert into reminders (tugas_id, waktu_kirim) values ($1, $2)", tugas_id, waktu_kirim
    )


async def ambil_reminder_jatuh_tempo(
    pool: asyncpg.Pool, *, jeda_menit: int, maks_kirim: int, tenang: bool
) -> list[asyncpg.Record]:
    async with pool.acquire() as conn:
        async with conn.transaction():
            # reminder yang kelewat lama (misalnya bot mati) tidak dikirim lagi
            await conn.execute(
                "update reminders set status = 'terlewat' "
                "where status = 'terjadwal' and waktu_kirim < now() - interval '2 hours'"
            )
            # sudah ditanya maksimal kali dan tetap tidak direspons
            await conn.execute(
                """
                update reminders set status = 'diabaikan'
                where status = 'terkirim' and jumlah_kirim >= $1
                  and terakhir_dikirim <= now() - make_interval(mins => $2::int)
                """,
                maks_kirim, jeda_menit,
            )
            # klaim yang jatuh tempo; saat jam tenang hanya yang deadline-nya < 24 jam
            return await conn.fetch(
                """
                update reminders r
                set status = 'terkirim', jumlah_kirim = r.jumlah_kirim + 1, terakhir_dikirim = now()
                from tasks t
                where r.tugas_id = t.id and t.status = 'aktif'
                  and (not $3::bool or t.deadline < now() + interval '24 hours')
                  and (
                    (r.status = 'terjadwal' and r.waktu_kirim <= now())
                    or (r.status = 'terkirim' and r.jumlah_kirim < $1
                        and r.terakhir_dikirim <= now() - make_interval(mins => $2::int))
                  )
                returning r.id, r.jumlah_kirim, t.id as tugas_id, t.judul, t.deadline,
                          t.langkah_pertama, t.catatan
                """,
                maks_kirim, jeda_menit, tenang,
            )


async def ubah_reminder(pool: asyncpg.Pool, reminder_id: int, status: str) -> int | None:
    return await pool.fetchval(
        "update reminders set status = $2 where id = $1 returning tugas_id", reminder_id, status
    )


async def tunda_reminder(pool: asyncpg.Pool, reminder_id: int, menit: int) -> None:
    await pool.execute(
        """
        update reminders
        set status = 'terjadwal', jumlah_kirim = 0, waktu_kirim = now() + make_interval(mins => $2::int)
        where id = $1
        """,
        reminder_id, menit,
    )




async def mulai_reminder(pool: asyncpg.Pool, reminder_id: int) -> None:
    await pool.execute(
        """
        update reminders set status = 'dimulai', dimulai_pada = now(), checkin_terkirim = false
        where id = $1
        """,
        reminder_id,
    )


async def ambil_checkin_jatuh_tempo(pool: asyncpg.Pool, *, menit: int) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        update reminders r set checkin_terkirim = true
        from tasks t
        where r.tugas_id = t.id and t.status = 'aktif'
          and r.status = 'dimulai' and not r.checkin_terkirim
          and r.dimulai_pada <= now() - make_interval(mins => $1::int)
        returning r.id, t.judul
        """,
        menit,
    )


async def simpan_catatan(pool: asyncpg.Pool, tugas_id: int, catatan: str) -> None:
    await pool.execute("update tasks set catatan = $2 where id = $1", tugas_id, catatan)




async def simpan_tugas_rinci(
    pool: asyncpg.Pool, *, judul: str, deadline, matkul: str | None, rincian: dict, langkah: list[str]
) -> int:
    async with pool.acquire() as conn:
        async with conn.transaction():
            tugas_id = await conn.fetchval(
                """
                insert into tasks (judul, deadline, langkah_pertama, matkul, rincian)
                values ($1, $2, $3, $4, $5::jsonb) returning id
                """,
                judul, deadline, langkah[0] if langkah else "", matkul, json.dumps(rincian),
            )
            await conn.executemany(
                "insert into langkah_tugas (tugas_id, urutan, teks) values ($1, $2, $3)",
                [(tugas_id, i, teks) for i, teks in enumerate(langkah, start=1)],
            )
            return tugas_id