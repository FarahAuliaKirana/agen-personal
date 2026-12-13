-- Skema keuangan (K-1). Dibuat ulang dari database, tanpa data.

create table akun (
    nama text not null,
    jenis text not null,
    aktif boolean default true not null,
    constraint akun_pkey PRIMARY KEY (nama)
);

create table kategori (
    nama text not null,
    tipe text not null,
    kelompok text,
    anggaran_bulanan bigint,
    constraint kategori_pkey PRIMARY KEY (nama, tipe),
    constraint kategori_anggaran_bulanan_check CHECK ((anggaran_bulanan >= 0)),
    constraint kategori_kelompok_check CHECK ((kelompok = ANY (ARRAY['Kebutuhan'::text, 'Keinginan'::text, 'Lainnya'::text]))),
    constraint kategori_tipe_check CHECK ((tipe = ANY (ARRAY['Pemasukan'::text, 'Pengeluaran'::text])))
);

create table transaksi (
    id bigint generated always as identity not null,
    tanggal date not null,
    tipe text not null,
    kategori text,
    akun text not null,
    ke_akun text,
    jumlah bigint not null,
    keterangan text,
    orang text,
    sumber text default 'manual'::text not null,
    ref_bank text,
    kategori_dari text,
    keyakinan real,
    dibuat_pada timestamp with time zone default now() not null,
    constraint transaksi_pkey PRIMARY KEY (id),
    constraint transaksi_akun_fkey FOREIGN KEY (akun) REFERENCES akun(nama),
    constraint transaksi_kategori_tipe_fkey FOREIGN KEY (kategori, tipe) REFERENCES kategori(nama, tipe),
    constraint transaksi_ke_akun_fkey FOREIGN KEY (ke_akun) REFERENCES akun(nama),
    constraint transaksi_check CHECK (((tipe = 'Transfer'::text) = (ke_akun IS NOT NULL))),
    constraint transaksi_check1 CHECK (((ke_akun IS NULL) OR (ke_akun <> akun))),
    constraint transaksi_check2 CHECK (((tipe = ANY (ARRAY['Pemasukan'::text, 'Pengeluaran'::text])) = (kategori IS NOT NULL))),
    constraint transaksi_check3 CHECK (((tipe = ANY (ARRAY['Pinjamkan'::text, 'Dibayar Balik'::text, 'Pinjam'::text, 'Bayar Utang'::text])) = (orang IS NOT NULL))),
    constraint transaksi_jumlah_check CHECK ((jumlah > 0)),
    constraint transaksi_kategori_dari_check CHECK ((kategori_dari = ANY (ARRAY['user'::text, 'model'::text, 'aturan'::text, 'memori'::text]))),
    constraint transaksi_keyakinan_check CHECK (((keyakinan >= (0)::double precision) AND (keyakinan <= (1)::double precision))),
    constraint transaksi_sumber_check CHECK ((sumber = ANY (ARRAY['impor_sheet'::text, 'manual'::text, 'chat'::text, 'screenshot'::text, 'pdf'::text]))),
    constraint transaksi_tipe_check CHECK ((tipe = ANY (ARRAY['Saldo Awal'::text, 'Pemasukan'::text, 'Pengeluaran'::text, 'Transfer'::text, 'Pinjamkan'::text, 'Dibayar Balik'::text, 'Pinjam'::text, 'Bayar Utang'::text])))
);
CREATE INDEX transaksi_tanggal ON transaksi USING btree (tanggal);
CREATE UNIQUE INDEX transaksi_ref_unik ON transaksi USING btree (akun, ref_bank) WHERE (ref_bank IS NOT NULL);
