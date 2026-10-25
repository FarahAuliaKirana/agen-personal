from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal
import operator
import os

import asyncpg
from langchain.chat_models import init_chat_model
from langchain.messages import AIMessage, AnyMessage, SystemMessage, ToolMessage
from langchain.tools import tool
from langchain_core.messages import trim_messages
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from typing_extensions import TypedDict

import db

WIB = timezone(timedelta(hours=7), "WIB")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
TOOL_TULIS = {"tambah_tugas", "selesaikan_tugas"}  # tool yang mengubah data, wajib konfirmasi
BATAS_RIWAYAT = 30  # jumlah pesan terakhir yang dikirim ke LLM

SISTEM = """Kamu asisten pribadi seorang mahasiswa di Telegram. Pakai bahasa Indonesia santai dan singkat.
Waktu sekarang: {sekarang} WIB.

Kalau user menyebut tugas, deadline, atau sesuatu yang harus dikerjakan, panggil tambah_tugas.
Ubah waktu relatif ("besok jam 10", "kamis") jadi waktu lengkap format ISO dengan zona +07:00.
Selalu isi langkah_pertama dengan satu aksi kecil yang bisa dikerjakan dalam 2 menit.
Kalau user bilang sudah selesai mengerjakan sesuatu, panggil lihat_tugas dulu untuk mencari nomornya, lalu panggil selesaikan_tugas.
User akan diminta konfirmasi lewat tombol sebelum data diubah, jadi jangan tanya konfirmasi sendiri.
Kalau user tanya tugasnya apa saja, panggil lihat_tugas.
Kalau bukan soal tugas, jawab singkat saja.
Jangan pakai titik koma dan jangan pakai em dash."""


class State(TypedDict):
    messages: Annotated[list[AnyMessage], operator.add]


def format_waktu(waktu: datetime | None) -> str:
    if waktu is None:
        return "tanpa deadline"
    return waktu.astimezone(WIB).strftime("%d/%m %H:%M")


def format_deadline_iso(teks: str | None) -> str:
    if not teks:
        return "tanpa deadline"
    try:
        return format_waktu(datetime.fromisoformat(teks))
    except ValueError:
        return teks


def ringkas_aksi(call: dict) -> str:
    args = call["args"]
    if call["name"] == "tambah_tugas":
        return (
            f"📝 Tambah: {args.get('judul')}\n"
            f"⏰ {format_deadline_iso(args.get('deadline'))}\n"
            f"👣 {args.get('langkah_pertama') or '-'}"
        )
    if call["name"] == "selesaikan_tugas":
        return f"🎉 Tandai selesai: {args.get('judul') or '#' + str(args.get('tugas_id'))}"
    return f"{call['name']}: {args}"


def buat_asisten(pool: asyncpg.Pool, checkpointer: BaseCheckpointSaver):
    @tool
    async def tambah_tugas(judul: str, deadline: str | None = None, langkah_pertama: str = "") -> str:
        """Simpan tugas baru milik user.

        Args:
            judul: Nama tugas singkat, misalnya "Kuis Computer Vision".
            deadline: Waktu deadline format ISO 8601 dengan zona, misalnya "2026-10-27T10:00:00+07:00". Kosongkan kalau tidak disebut.
            langkah_pertama: Satu langkah kecil 2 menit untuk mulai mengerjakan.
        """
        waktu = datetime.fromisoformat(deadline) if deadline else None
        tugas_id = await db.simpan_tugas(pool, judul=judul, deadline=waktu, langkah_pertama=langkah_pertama)
        return f"Tugas #{tugas_id} tersimpan. Deadline: {format_waktu(waktu)}."

    @tool
    async def lihat_tugas() -> str:
        """Lihat semua tugas user yang masih aktif, urut dari deadline terdekat."""
        rows = await db.daftar_tugas_aktif(pool)
        if not rows:
            return "Tidak ada tugas aktif."
        return "\n".join(f"#{r['id']} {r['judul']} ({format_waktu(r['deadline'])})" for r in rows)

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

    tools = [tambah_tugas, lihat_tugas, selesaikan_tugas]
    tools_by_name = {t.name: t for t in tools}

    utama = init_chat_model(
        f"google_genai:{GEMINI_MODEL}", temperature=0, max_retries=1, timeout=20
    ).bind_tools(tools)
    cadangan = init_chat_model("google_genai:gemini-3.1-flash-lite", temperature=0).bind_tools(tools)
    model = utama.with_fallbacks([cadangan])

    async def panggil_llm(state: State):
        sekarang = datetime.now(WIB).strftime("%A %Y-%m-%d %H:%M")
        sistem = SystemMessage(content=SISTEM.format(sekarang=sekarang))
        riwayat = trim_messages(
            state["messages"],
            strategy="last",
            token_counter=len,  # hitung per pesan, bukan per token
            max_tokens=BATAS_RIWAYAT,
            start_on="human",
        )
        jawaban = await model.ainvoke([sistem] + riwayat)
        return {"messages": [jawaban]}

    async def konfirmasi(state: State) -> Command[Literal["jalankan_tool", "__end__"]]:
        calls = state["messages"][-1].tool_calls
        tulis = [c for c in calls if c["name"] in TOOL_TULIS]
        if not tulis:  # cuma baca data, tidak perlu tanya
            return Command(goto="jalankan_tool")

        keputusan = interrupt("\n\n".join(ringkas_aksi(c) for c in tulis))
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
            hasil.append(ToolMessage(content=output, tool_call_id=call["id"]))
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