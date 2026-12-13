-- K-5: memori koreksi kategori.
-- Satu baris per transaksi hasil import yang punya kunci toko (nama toko yang sudah dirapikan,
-- misalnya "alfamart"). dari_user = kategorinya dipilih atau dikoreksi user; hanya baris ini yang dipakai
-- sebagai memori. Baris lain tetap disimpan supaya kalau nanti dikoreksi, memorinya ikut belajar.
-- Saat import berikutnya, kalau semua pilihan untuk kunci + arah yang sama SELALU satu kategori,
-- kategori itu dipakai otomatis (kategori_dari = 'memori').
-- Satu baris per transaksi (bukan per toko) supaya: koreksi cukup mengubah barisnya, transaksi yang
-- dihapus ikut hilang dari memori, dan eval bisa membangun memori "per waktu" dari kolom diperbarui.

begin;

alter table transaksi drop constraint transaksi_kategori_dari_check;
alter table transaksi add constraint transaksi_kategori_dari_check
    check (kategori_dari in ('user', 'model', 'aturan', 'memori'));

create table memori_kategori (
    transaksi_id bigint primary key references transaksi (id) on delete cascade,
    kunci        text not null,
    arah         text not null check (arah in ('masuk', 'keluar')),
    kategori     text not null,
    dari_user    boolean not null default true,
    diperbarui   timestamptz not null default now()
);
create index memori_kategori_kunci on memori_kategori (kunci, arah);

commit;
