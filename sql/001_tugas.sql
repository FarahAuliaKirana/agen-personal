-- Skema tugas dan reminder. Dibuat ulang dari database, tanpa data.

create table tasks (
    id bigint generated always as identity not null,
    judul text not null,
    deadline timestamp with time zone,
    langkah_pertama text,
    status text default 'aktif'::text not null,
    dibuat_pada timestamp with time zone default now() not null,
    selesai_pada timestamp with time zone,
    catatan text,
    matkul text,
    rincian jsonb,
    constraint tasks_pkey PRIMARY KEY (id),
    constraint tasks_status_check CHECK ((status = ANY (ARRAY['aktif'::text, 'selesai'::text, 'dibatalkan'::text])))
);

create table langkah_tugas (
    id bigint generated always as identity not null,
    tugas_id bigint not null,
    urutan integer not null,
    teks text not null,
    selesai boolean default false not null,
    constraint langkah_tugas_pkey PRIMARY KEY (id),
    constraint langkah_tugas_tugas_id_fkey FOREIGN KEY (tugas_id) REFERENCES tasks(id) ON DELETE CASCADE
);

create table reminders (
    id bigint generated always as identity not null,
    tugas_id bigint not null,
    waktu_kirim timestamp with time zone not null,
    status text default 'terjadwal'::text not null,
    jumlah_kirim integer default 0 not null,
    terakhir_dikirim timestamp with time zone,
    dibuat_pada timestamp with time zone default now() not null,
    dimulai_pada timestamp with time zone,
    checkin_terkirim boolean default false not null,
    constraint reminders_pkey PRIMARY KEY (id),
    constraint reminders_tugas_id_fkey FOREIGN KEY (tugas_id) REFERENCES tasks(id) ON DELETE CASCADE,
    constraint reminders_status_check CHECK ((status = ANY (ARRAY['terjadwal'::text, 'terkirim'::text, 'dimulai'::text, 'selesai'::text, 'diabaikan'::text, 'dibatalkan'::text, 'terlewat'::text])))
);
CREATE INDEX reminders_jatuh_tempo_idx ON reminders USING btree (status, waktu_kirim);

create table inbox (
    id bigint generated always as identity not null,
    sumber text not null,
    url text not null,
    penulis text,
    isi_asli text,
    judul text not null,
    ringkasan text not null,
    poin_penting jsonb not null,
    analogi text,
    istilah jsonb default '[]'::jsonb not null,
    kategori text not null,
    topik text[] default '{}'::text[] not null,
    keyakinan text,
    alasan_keyakinan text,
    dibuat_pada timestamp with time zone default now() not null,
    constraint inbox_url_key UNIQUE (url),
    constraint inbox_pkey PRIMARY KEY (id)
);
CREATE INDEX inbox_kategori_idx ON inbox USING btree (kategori);
CREATE INDEX inbox_topik_idx ON inbox USING gin (topik);
