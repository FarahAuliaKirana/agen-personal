from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
import operator
import os

import asyncpg
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage
from langchain.tools import tool
from langchain_core.messages import trim_messages
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

import db
import logging
import keuangan 

WIB = timezone(timedelta(hours=7), "WIB")
TOOL_TULIS = {"tambah_tugas", "selesaikan_tugas", "catat_transaksi", "ubah_kategori"}  # tool yang mengubah data, wajib konfirmasi
BATAS_RIWAYAT = 30  # jumlah pesan terakhir yang dikirim ke LLM
JAM_TENANG_MULAI = 23
JAM_TENANG_SELESAI = 5
JAM_GESER = 22  # reminder yang jatuh di jam tenang dipindah ke jam ini

SISTEM = """Kamu asisten pribadi seorang mahasiswa di Telegram. Pakai bahasa Indonesia santai dan singkat.
Waktu sekarang: {sekarang} WIB.

Kalau user menyebut tugas, deadline, atau sesuatu yang harus dikerjakan, panggil tambah_tugas.
Ubah waktu relatif ("besok jam 10", "kamis") jadi waktu lengkap format ISO dengan zona +07:00.
Selalu isi langkah_pertama dengan satu aksi kecil yang bisa dikerjakan dalam 2 menit.
Kalau user bilang sudah selesai mengerjakan sesuatu, panggil lihat_tugas dulu untuk mencari nomornya, lalu panggil selesaikan_tugas.
User akan diminta konfirmasi lewat tombol sebelum data diubah, jadi jangan tanya konfirmasi sendiri.
Kalau user minta lihat daftar tugas atau jadwalnya, panggil tampilkan_daftar_tugas, lalu jawab satu kalimat pendek saja karena daftarnya tampil otomatis.
Kalau user tanya hal spesifik soal satu tugas, panggil lihat_tugas lagi (jangan pakai hasil lama) dan salin teks waktunya persis.

Keuangan:
Kalau user menyebut uang masuk, uang keluar, beli sesuatu, atau pindah dana, panggil catat_transaksi sekali per transaksi.
Akun yang sah: {akun}
Kategori pengeluaran: {pengeluaran}
Kategori pemasukan: {pemasukan}
Pilih akun dan kategori HANYA dari daftar di atas. Kalau akun tidak disebut, tanya dulu, jangan menebak.
"15rb" artinya 15000, "1,5jt" artinya 1500000. Tanggal default hari ini.
Pindah uang antar akun sendiri (tarik tunai, top up Dana, nabung ke Jago) itu tipe Transfer, tanpa kategori.
Kalau user tanya saldo, panggil lihat_saldo. Kalau tanya pengeluaran atau ringkasan bulan, panggil ringkasan_bulan.
Kalau user heran dengan suatu angka, jangan menebak penyebabnya (misalnya "mungkin belum tercatat").
Lihat rincian kategori di hasil tool, atau sarankan /analisis untuk menelusuri, misalnya "/analisis kenapa pengeluaran juli besar?".
Hasil kedua tool itu tampil otomatis ke user, jadi jangan tulis ulang angkanya. Cukup satu kalimat komentar singkat yang membantu, misalnya kategori yang lewat anggaran.
Kalau user bilang ada transaksi yang salah kategori, cari dulu dengan cari_transaksi (pakai nama toko, tanggal, atau jumlah yang disebut user),
lalu panggil ubah_kategori dengan id yang cocok. Kalau hasilnya lebih dari satu dan tidak jelas yang mana, tunjukkan pilihannya dan tanya user.

Kalau bukan soal tugas atau keuangan, jawab singkat saja.
Jangan pakai titik koma dan jangan pakai em dash."""


# nama lain yang mungkin user ketik untuk tiap akun (huruf kecil)
SEBUTAN_AKUN = {
    "Seabank": ["seabank", "sea bank", "sea"],
    "Mandiri": ["mandiri", "livin"],
    "Jago": ["jago"],
    "Dana": ["dana"],
    "Cash": ["cash", "tunai", "cas", "kes"],
    "BNI": ["bni"],
}


def akun_disebut(messages: list, akun: str) -> bool:
    """Cek apakah user benar-benar menyebut akun ini di 2 pesan terakhirnya.
    2 pesan supaya jawaban susulan ("pake dana") tetap terhitung."""
    pesan_user = [m.text.lower() for m in messages if isinstance(m, HumanMessage)][-2:]
    teks = " ".join(pesan_user)
    return any(s in teks for s in SEBUTAN_AKUN.get(akun, [akun.lower()]))


class State(TypedDict):
    messages: Annotated[list[AnyMessage], operator.add]


HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


def baca_waktu(teks: str | None) -> datetime | None:
    if not teks:
        return None
    waktu = datetime.fromisoformat(teks)
    return waktu if waktu.tzinfo else waktu.replace(tzinfo=WIB)


def hitung_mundur(waktu: datetime) -> str:
    detik = int((waktu - datetime.now(WIB)).total_seconds())
    lewat = detik < 0
    hari, sisa = divmod(abs(detik), 86400)
    jam, sisa = divmod(sisa, 3600)
    menit = sisa // 60
    bagian = []
    if hari:
        bagian.append(f"{hari} hari")
    if jam:
        bagian.append(f"{jam} jam")
    if menit:
        bagian.append(f"{menit} menit")
    teks = " ".join(bagian) or "kurang dari 1 menit"
    return f"lewat {teks}" if lewat else f"{teks} lagi"


def format_waktu(waktu: datetime | None) -> str:
    if waktu is None:
        return "tanpa deadline"
    lokal = waktu.astimezone(WIB)
    return f"{hitung_mundur(lokal)} ({HARI[lokal.weekday()]} {lokal:%d/%m %H:%M})"


def format_deadline_iso(teks: str | None) -> str:
    try:
        return format_waktu(baca_waktu(teks))
    except ValueError:
        return teks or "tanpa deadline"


def format_daftar_tugas(rows: list) -> str:
    if not rows:
        return "🎉 Nggak ada tugas aktif. Santai dulu."

    sekarang = datetime.now(WIB)
    grup: dict[str, list[str]] = {}
    tanpa_deadline, terlewat = [], []
    for r in rows:
        if r["deadline"] is None:
            tanpa_deadline.append(f"• {r['judul']}")
            continue
        lokal = r["deadline"].astimezone(WIB)
        if lokal < sekarang:
            terlewat.append(f"• {r['judul']}")
            continue
        selisih_hari = (lokal.date() - sekarang.date()).days
        if selisih_hari == 0:
            kepala = "⚡ Hari ini"
        elif selisih_hari == 1:
            kepala = f"📅 Besok, {HARI[lokal.weekday()]} {lokal:%d/%m}"
        else:
            kepala = f"🗓 {HARI[lokal.weekday()]} {lokal:%d/%m}"
        grup.setdefault(kepala, []).append(f"• {lokal:%H:%M}  {r['judul']}")

    bagian = []
    fokus = next((r for r in rows if r["deadline"] and r["deadline"] > sekarang), None)
    if fokus:
        bagian.append(f"🎯 Fokus: {fokus['judul']}\n⏳ {hitung_mundur(fokus['deadline'])}")
    for kepala, baris in grup.items():
        bagian.append(kepala + "\n" + "\n".join(baris))
    if tanpa_deadline:
        bagian.append("📌 Kapan aja\n" + "\n".join(tanpa_deadline))
    if terlewat:
        bagian.append("🕰 Udah lewat (tandai selesai kalau udah)\n" + "\n".join(terlewat))
    return "\n\n".join(bagian)


def di_jam_tenang(waktu: datetime) -> bool:
    jam = waktu.astimezone(WIB).hour
    return jam >= JAM_TENANG_MULAI or jam < JAM_TENANG_SELESAI


def geser_dari_jam_tenang(waktu: datetime) -> datetime:
    lokal = waktu.astimezone(WIB)
    if not di_jam_tenang(lokal):
        return waktu
    pindah = lokal.replace(hour=JAM_GESER, minute=0, second=0, microsecond=0)
    return pindah if lokal.hour >= JAM_TENANG_MULAI else pindah - timedelta(days=1)


def jadwal_reminder(deadline: datetime | None) -> list[datetime]:
    if deadline is None:
        return []
    sekarang = datetime.now(WIB)
    # H-1 digeser keluar jam tenang; 1 jam sebelum tetap (deadline < 24 jam boleh ganggu)
    calon = [geser_dari_jam_tenang(deadline - timedelta(days=1)), deadline - timedelta(hours=1)]
    hasil = [w for w in calon if w > sekarang]
    # deadline mepet: semua jadwal normal sudah lewat, pakai 15 menit sebelum
    if not hasil and deadline - timedelta(minutes=15) > sekarang:
        hasil = [deadline - timedelta(minutes=15)]
    return hasil


def format_reminder(r) -> str:
    pembuka = {
        1: "⏰ Pengingat",
        2: "🔔 Masih nunggu kamu",
        3: "🔔 Terakhir aku ingetin ya, abis ini aku diem dulu",
    }
    baris = [pembuka.get(r["jumlah_kirim"], "⏰ Pengingat"), "", f"📝 {r['judul']}", f"⏳ {format_waktu(r['deadline'])}"]
    if r["catatan"]:
        baris.append(f"📍 Terakhir: {r['catatan']}")
    if r["langkah_pertama"]:
        baris.append(f"👣 Mulai dari: {r['langkah_pertama']}")
    return "\n".join(baris)


def ringkas_aksi(call: dict) -> str:
    args = call["args"]
    if call["name"] == "tambah_tugas":
        teks = (
            f"📝 Tambah: {args.get('judul')}\n"
            f"⏰ {format_deadline_iso(args.get('deadline'))}\n"
            f"👣 {args.get('langkah_pertama') or '-'}"
        )
        try:
            pengingat = jadwal_reminder(baca_waktu(args.get("deadline")))
        except ValueError:
            pengingat = []
        if pengingat:
            jam = ", ".join(f"{HARI[w.astimezone(WIB).weekday()]} {w.astimezone(WIB):%H:%M}" for w in pengingat)
            teks += f"\n🔔 Diingetin: {jam}"
        return teks
    if call["name"] == "selesaikan_tugas":
        return f"🎉 Tandai selesai: {args.get('judul') or '#' + str(args.get('tugas_id'))}"
    if call["name"] == "catat_transaksi":
        ikon = {"Pemasukan": "💰", "Pengeluaran": "💸", "Transfer": "🔁"}.get(args.get("tipe"), "📒")
        try:
            jumlah = keuangan.rupiah(int(args.get("jumlah", 0)))
        except (TypeError, ValueError):
            jumlah = str(args.get("jumlah"))
        if args.get("tipe") == "Transfer":
            bagian = [f"{ikon} Transfer {jumlah}", f"{args.get('akun')} → {args.get('ke_akun')}"]
        else:
            bagian = [f"{ikon} {args.get('tipe')} {jumlah}", args.get("kategori"), args.get("akun"), args.get("orang")]
        baris = " · ".join(b for b in bagian if b)
        if args.get("keterangan"):
            baris += f"\n📝 {args['keterangan']}"
        try:
            tgl = date.fromisoformat(args["tanggal"]) if args.get("tanggal") else datetime.now(WIB).date()
            baris += f"\n📅 {HARI[tgl.weekday()]} {tgl:%d/%m}"
        except ValueError:
            baris += f"\n📅 {args.get('tanggal')}"
        return baris
    if call["name"] == "ubah_kategori":
        return f"✏️ Ubah kategori transaksi #{args.get('transaksi_id')} jadi {args.get('kategori')}"
    return f"{call['name']}: {args}"


class PemilihModel:
    """Coba model berurutan. Model yang baru gagal diistirahatkan dulu, supaya pesan berikutnya
    tidak buang waktu mencoba model yang kuotanya habis."""

    def __init__(self, models: list[tuple[str, object]]):
        self.models = models  # pasangan (nama, model yang sudah bind_tools)
        self.istirahat_sampai: dict[str, datetime] = {}

    async def ainvoke(self, pesan, config=None):
        sekarang = datetime.now(WIB)
        siap = [(n, m) for n, m in self.models if self.istirahat_sampai.get(n, sekarang) <= sekarang]
        if not siap:  # semua lagi istirahat: coba yang paling cepat selesai istirahatnya
            siap = sorted(self.models, key=lambda nm: self.istirahat_sampai[nm[0]])

        error_terakhir = None
        for nama, model in siap:
            try:
                return await model.ainvoke(pesan, config)
            except Exception as e:
                error_terakhir = e
                teks = str(e)
                if "per day" in teks.lower() or "PerDay" in teks:
                    jeda = timedelta(hours=1)  # jatah harian habis
                elif "429" in teks or "RESOURCE_EXHAUSTED" in teks:
                    jeda = timedelta(minutes=1)  # jatah per menit habis, cepat pulih
                elif "503" in teks or "UNAVAILABLE" in teks:
                    jeda = timedelta(minutes=5)  # server lagi penuh
                else:
                    jeda = timedelta(minutes=1)
                self.istirahat_sampai[nama] = datetime.now(WIB) + jeda
                logging.warning("Model %s gagal (%s), diistirahatkan %s", nama, type(e).__name__, jeda)
        raise error_terakhir
    

def buat_asisten(pool: asyncpg.Pool, checkpointer: BaseCheckpointSaver, model_ids: list[str] | None = None):
    """model_ids: paksa pakai model tertentu, misalnya ["groq:qwen/qwen3.8-27b"]. Dipakai untuk eval."""
    @tool
    async def tambah_tugas(judul: str, deadline: str | None = None, langkah_pertama: str = "") -> str:
        """Simpan tugas baru milik user.

        Args:
            judul: Nama tugas singkat, misalnya "Kuis Computer Vision".
            deadline: Waktu deadline format ISO 8601 dengan zona, misalnya "2026-10-27T10:00:00+07:00". Kosongkan kalau tidak disebut.
            langkah_pertama: Satu langkah kecil 2 menit untuk mulai mengerjakan.
        """
        waktu = baca_waktu(deadline)
        tugas_id = await db.simpan_tugas(pool, judul=judul, deadline=waktu, langkah_pertama=langkah_pertama)
        for w in jadwal_reminder(waktu):
            await db.tambah_reminder(pool, tugas_id, w)
        return f"Tugas #{tugas_id} tersimpan. Deadline: {format_waktu(waktu)}."

    @tool
    async def lihat_tugas() -> str:
        """Ambil data tugas aktif beserta nomornya. Pakai untuk menjawab pertanyaan spesifik
        atau mencari nomor tugas sebelum selesaikan_tugas. Jangan pakai untuk menampilkan daftar lengkap."""
        rows = await db.daftar_tugas_aktif(pool)
        if not rows:
            return "Tidak ada tugas aktif."
        return "\n".join(f"#{r['id']} {r['judul']} ({format_waktu(r['deadline'])})" for r in rows)

    @tool
    async def tampilkan_daftar_tugas() -> str:
        """Tampilkan daftar lengkap tugas aktif ke user dalam format rapi."""
        return "Daftar sudah ditampilkan ke user. Jangan tulis ulang daftarnya."

    @tool
    async def selesaikan_tugas(tugas_id: int, judul: str = "") -> str:
        """Tandai tugas user sebagai selesai.

        Args:
            tugas_id: Nomor tugas dari hasil lihat_tugas (angka setelah #).
            judul: Judul tugas itu, untuk ditampilkan ke user saat konfirmasi.
        """
        selesai = await db.selesaikan_tugas(pool, tugas_id)
        if selesai is None:
            return f"Tugas #{tugas_id} tidak ditemukan atau sudah tidak aktif."
        return f"Tugas #{tugas_id} '{selesai}' ditandai selesai."

    @tool
    async def catat_transaksi(
        tipe: Literal["Pemasukan", "Pengeluaran", "Transfer", "Pinjamkan", "Dibayar Balik", "Pinjam", "Bayar Utang"],
        jumlah: int,
        akun: str,
        kategori: str | None = None,
        ke_akun: str | None = None,
        keterangan: str = "",
        orang: str | None = None,
        tanggal: str | None = None,
        keyakinan: float | None = None,
    ) -> str:
        """Catat satu transaksi keuangan user.

        Args:
            tipe: Jenis transaksi. Pindah dana antar akun sendiri = Transfer.
            jumlah: Nominal rupiah sebagai angka bulat positif, misalnya 15000.
            akun: Akun sumber uang (atau akun penerima untuk Pemasukan), harus dari daftar akun.
            kategori: Wajib untuk Pemasukan dan Pengeluaran, harus dari daftar kategori. Kosongkan untuk tipe lain.
            ke_akun: Wajib hanya untuk Transfer, akun tujuan.
            keterangan: Catatan singkat, misalnya "nasgor depan kos".
            orang: Wajib untuk Pinjamkan, Dibayar Balik, Pinjam, Bayar Utang. Nama orangnya.
            tanggal: Format YYYY-MM-DD. Kosongkan kalau hari ini.
            keyakinan: Seberapa yakin kamu dengan kategori yang dipilih, 0 sampai 1.
        """
        tgl = date.fromisoformat(tanggal) if tanggal else datetime.now(WIB).date()
        transaksi_id = await keuangan.simpan_transaksi(
            pool, tanggal=tgl, tipe=tipe, akun=akun, jumlah=jumlah,
            kategori=kategori if tipe in ("Pemasukan", "Pengeluaran") else None,
            ke_akun=ke_akun if tipe == "Transfer" else None,
            keterangan=keterangan or None, orang=orang,
            sumber="chat", kategori_dari="model", keyakinan=keyakinan,
        )
        return f"Transaksi #{transaksi_id} tercatat."

    @tool
    async def lihat_saldo() -> str:
        """Lihat saldo terkini setiap akun dan totalnya."""
        return keuangan.format_saldo(await keuangan.saldo_per_akun(pool))

    @tool
    async def ringkasan_bulan(bulan: str | None = None) -> str:
        """Ringkasan pemasukan, pengeluaran, dan kategori terbesar dalam satu bulan.

        Args:
            bulan: Tanggal mana saja di bulan itu, format YYYY-MM-DD. Kosongkan untuk bulan ini.
        """
        tgl = date.fromisoformat(bulan) if bulan else datetime.now(WIB).date()
        return keuangan.format_ringkasan(await keuangan.ringkasan_bulan(pool, tgl))

    @tool
    async def cari_transaksi(kata: str | None = None, tanggal: str | None = None, jumlah: int | None = None) -> str:
        """Cari transaksi yang sudah tercatat, misalnya sebelum mengoreksi kategorinya. Isi minimal satu.

        Args:
            kata: Potongan nama toko, orang, catatan, atau kategori, misalnya "teras" atau "bensin".
            tanggal: Format YYYY-MM-DD.
            jumlah: Nominal rupiah, misalnya 30000.
        """
        tgl = date.fromisoformat(tanggal) if tanggal else None
        return keuangan.format_cari(await keuangan.cari_transaksi(pool, kata or None, tgl, jumlah))

    @tool
    async def ubah_kategori(transaksi_id: int, kategori: str) -> str:
        """Ubah kategori satu transaksi yang sudah tercatat. Ambil id dari hasil cari_transaksi.

        Args:
            transaksi_id: Nomor transaksi, angka setelah tanda #.
            kategori: Kategori baru, harus dari daftar kategori.
        """
        return await keuangan.ubah_kategori(pool, transaksi_id, kategori)

    tools = [tambah_tugas, lihat_tugas, tampilkan_daftar_tugas, selesaikan_tugas,
             catat_transaksi, lihat_saldo, ringkasan_bulan, cari_transaksi, ubah_kategori]
    tools_by_name = {t.name: t for t in tools}

    if model_ids:  # eval: satu model tertentu, tanpa cadangan
        daftar = [(m, init_chat_model(m, temperature=0, max_retries=0, timeout=60).bind_tools(tools)) for m in model_ids]
    else:
        daftar = [
            ("gemini-3.1-flash-lite", init_chat_model(
                "google_genai:gemini-3.1-flash-lite", temperature=0, max_retries=0, timeout=60
            ).bind_tools(tools)),
        ]
        if os.environ.get("GROQ_API_KEY"):
            nama_groq = os.environ["GROQ_MODEL"]
            daftar.append((nama_groq, init_chat_model(
                f"groq:{nama_groq}", temperature=0, max_retries=0, timeout=60
            ).bind_tools(tools)))
        daftar.append(("gemini-3.8-flash", init_chat_model(
            "google_genai:gemini-3.8-flash", temperature=0, max_retries=0, timeout=30
        ).bind_tools(tools)))
    model = PemilihModel(daftar)
    referensi: dict = {}  # daftar akun & kategori, diambil sekali dari database lalu disimpan

    async def panggil_llm(state: State):
        sekarang = datetime.now(WIB).strftime("%A %Y-%m-%d %H:%M")
        if not referensi:
            referensi.update(await keuangan.daftar_referensi(pool))
        sistem = SystemMessage(content=SISTEM.format(
            sekarang=sekarang,
            akun=", ".join(referensi["akun"]),
            pengeluaran=", ".join(referensi["pengeluaran"]),
            pemasukan=", ".join(referensi["pemasukan"]),
        ))
        riwayat = trim_messages(
            state["messages"],
            strategy="last",
            token_counter=len,  # hitung per pesan, bukan per token
            max_tokens=BATAS_RIWAYAT,
            start_on="human",
        )
        try:
            jawaban = await model.ainvoke([sistem] + riwayat)
        except Exception:
            logging.exception("Semua model gagal menjawab")
            jawaban = AIMessage(content="Maaf, semua model AI lagi penuh. Coba lagi beberapa menit lagi ya 🙏")
        return {"messages": [jawaban]}
    

    async def konfirmasi(state: State) -> Command[Literal["jalankan_tool", "panggil_llm", "__end__"]]:
        calls = state["messages"][-1].tool_calls
        tulis = [c for c in calls if c["name"] in TOOL_TULIS]
        if not tulis:  # cuma baca data, tidak perlu tanya
            return Command(goto="jalankan_tool")

        # pengaman: model sering menebak akun. Kalau user tidak menyebutnya, suruh model bertanya.
        tebakan = [
            c for c in tulis
            if c["name"] == "catat_transaksi" and not akun_disebut(state["messages"], c["args"].get("akun", ""))
        ]
        if tebakan:
            tolak = [
                ToolMessage(
                    content="Belum dicatat: user tidak menyebut akunnya. Tanya user pakai akun apa, jangan menebak.",
                    tool_call_id=c["id"], name=c["name"],
                )
                for c in calls
            ]
            return Command(goto="panggil_llm", update={"messages": tolak})

        ringkasan = []
        for c in tulis:
            teks = ringkas_aksi(c)
            if c["name"] == "ubah_kategori":  # tampilkan transaksinya, user tidak hafal nomor
                try:
                    rows = await pool.fetch("select id, tanggal, tipe, kategori, akun, ke_akun, jumlah, keterangan, orang "
                                            "from transaksi where id = $1", int(c["args"].get("transaksi_id", 0)))
                except (TypeError, ValueError):
                    rows = []
                if rows:
                    teks += "\n" + keuangan.format_cari(rows)
            ringkasan.append(teks)
        keputusan = interrupt("\n\n".join(ringkasan))
        if keputusan == "ya":
            return Command(goto="jalankan_tool")

        batal = [ToolMessage(content="Dibatalkan oleh user.", tool_call_id=c["id"]) for c in calls]
        return Command(
            goto=END,
            update={"messages": batal + [AIMessage(content="Oke, nggak jadi.")]},
        )

    async def jalankan_tool(state: State):
        hasil = []
        for call in state["messages"][-1].tool_calls:
            try:
                output = await tools_by_name[call["name"]].ainvoke(call["args"])
            except Exception as e:
                output = f"Error: {e}"
            hasil.append(ToolMessage(content=output, tool_call_id=call["id"], name=call["name"]))
        return {"messages": hasil}

    def lanjut_atau_selesai(state: State) -> Literal["konfirmasi", END]:
        return "konfirmasi" if state["messages"][-1].tool_calls else END

    graph = StateGraph(State)
    graph.add_node("panggil_llm", panggil_llm)
    graph.add_node("konfirmasi", konfirmasi)
    graph.add_node("jalankan_tool", jalankan_tool)
    graph.add_edge(START, "panggil_llm")
    graph.add_conditional_edges("panggil_llm", lanjut_atau_selesai, ["konfirmasi", END])
    graph.add_edge("jalankan_tool", "panggil_llm")
    return graph.compile(checkpointer=checkpointer)