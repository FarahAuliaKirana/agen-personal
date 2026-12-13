-- K-6: agen analisis hanya boleh membaca view di skema `analisis`, lewat role `analis`.
-- Kode menjalankan setiap kueri model di transaksi read-only dengan `set local role analis`,
-- jadi tabel lain (tugas, checkpoint) dan semua perintah tulis ditolak oleh database sendiri.

create schema if not exists analisis;

create or replace view analisis.transaksi as
select t.id, t.tanggal, t.tipe, t.kategori, k.kelompok, t.akun, t.ke_akun, t.jumlah,
       t.keterangan, t.orang, t.sumber
from public.transaksi t
left join public.kategori k on k.nama = t.kategori and k.tipe = t.tipe;

create or replace view analisis.kategori as
select nama, tipe, kelompok, anggaran_bulanan from public.kategori;

create or replace view analisis.akun as
select nama, jenis, aktif from public.akun;

do $$ begin
    if not exists (select 1 from pg_roles where rolname = 'analis') then
        create role analis nologin;
    end if;
end $$;

revoke all on schema public from analis;
grant usage on schema analisis to analis;
grant select on all tables in schema analisis to analis;
grant analis to current_user;
