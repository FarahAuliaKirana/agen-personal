"""Sensor e-statement PDF di laptop sebelum ada yang dikirim ke Gemini.

Cara kerja (tanpa OCR, tanpa internet):
1. Ambil teks yang tertanam di PDF digital (pdfplumber).
2. DAFTAR PUTIH: hanya baris yang terlihat seperti transaksi (ada tanggal DAN nominal) yang diambil,
   ditambah baris ringkasan (periode, saldo awal/akhir) dan baris lanjutan di tengah tabel transaksi.
   Kepala dan kaki PDF (nama, alamat, nomor rekening) otomatis terbuang.
3. Sensor sisa data diri di baris yang lolos: nama pemilik, deretan angka 9–16 digit (rekening/NIK/HP),
   email, nomor +62.
4. Cek terakhir: kalau masih ada yang mencurigakan, hasilnya ditandai TIDAK AMAN.

Mode cek (tidak mengirim apa pun ke mana pun):
    uv run python -m sensor "C:\\mutasi-pribadi\\seabank-okt.pdf"
    uv run python -m sensor file.pdf --buangan      # tampilkan juga baris yang dibuang
"""
import getpass
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber
from dotenv import load_dotenv
from pdfminer.pdfdocument import PDFPasswordIncorrect

load_dotenv()

BULAN = r"(?:jan|feb|mar|apr|mei|may|jun|jul|agu|agt|aug|sep|okt|oct|nov|des|dec)[a-z]*"
POLA_TANGGAL = re.compile(
    rf"\b(?:\d{{1,2}}[/.-]\d{{1,2}}(?:[/.-]\d{{2,4}})?|\d{{4}}-\d{{2}}-\d{{2}}|\d{{1,2}}\s+{BULAN}(?:\s+\d{{2,4}})?)\b",
    re.IGNORECASE)
# nominal dengan pemisah ribuan (1.500.000 / 1,500,000.00 / 25.000,00) atau berawalan Rp
POLA_NOMINAL = re.compile(r"(?:\b\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{2})?\b|rp\.?\s?\d[\d.,]*)", re.IGNORECASE)
POLA_RINGKASAN = re.compile(
    r"\b(periode|period|saldo awal|saldo akhir|opening balance|closing balance|ending balance|beginning balance)\b",
    re.IGNORECASE)
POLA_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
POLA_HP = re.compile(r"\+62[\d\s-]{8,15}")
# 9–16 digit: rekening, NIK, nomor HP. Bisa menyambung (1234567890) atau dikelompokkan (9012 3456 7890).
# Nomor referensi bank biasanya 17+ digit dan bukan data diri, jadi dibiarkan (dipakai untuk cek dobel).
POLA_ANGKA_PANJANG = re.compile(
    r"(?<![\d.,])(?:\d{9,16}|\d{3,4}(?:[ -]\d{3,4}){2,3})(?![\d.,])")
# kata yang hampir pasti hanya muncul di bagian data diri, jangan pernah lolos
POLA_DATA_DIRI = re.compile(
    r"\b(alamat|address|nik|no\.? ?ktp|nomor rekening|no\.? ?rek(?:ening)?|account (?:no|number)|"
    r"nama nasabah|customer name|tanggal lahir|date of birth|npwp|kode pos|rt\s*/\s*rw|kelurahan|kecamatan|"
    r"no\.? ?seri|serial(?: no| number)?|no\.? ?dokumen|cif)\b|\bS/N\b",
    re.IGNORECASE)


@dataclass
class HasilSensor:
    teks: str  # yang akan dikirim ke model
    halaman: int
    total_baris: int
    baris_diambil: int
    buangan: list[str] = field(default_factory=list)
    peringatan: list[str] = field(default_factory=list)  # masalah privasi: kalau ada, teks tidak dikirim
    jumlah_transaksi: int = 0
    arah_terisi: int = 0  # transaksi yang arahnya (keluar/masuk) terbukti dari perubahan saldo
    saldo_putus: list[str] = field(default_factory=list)  # tanda ada transaksi yang mungkin terlewat

    @property
    def aman(self) -> bool:
        return not self.peringatan and self.baris_diambil > 0


def kata_nama_pemilik() -> list[str]:
    nama = os.environ.get("NAMA_PEMILIK", "")
    return [k for k in re.split(r"\s+", nama.strip()) if len(k) >= 3]


def baris_transaksi(baris: str) -> bool:
    return bool(POLA_TANGGAL.search(baris) and POLA_NOMINAL.search(baris))


def samarkan_angka(m: re.Match) -> str:
    digit = re.sub(r"\D", "", m.group())
    return "****" + digit[-4:]


def sensor_baris(baris: str, nama: list[str]) -> str:
    nama_lengkap = os.environ.get("NAMA_PEMILIK", "").strip()
    if nama_lengkap:
        baris = re.sub(re.escape(nama_lengkap), "[PEMILIK]", baris, flags=re.IGNORECASE)
    for kata in nama:  # nama sering terpotong atau disingkat di deskripsi transfer
        baris = re.sub(rf"\b{re.escape(kata)}\b", "[PEMILIK]", baris, flags=re.IGNORECASE)
    baris = re.sub(r"\[PEMILIK\](?:\s+\[PEMILIK\])+", "[PEMILIK]", baris)
    baris = POLA_EMAIL.sub("[EMAIL]", baris)
    baris = POLA_HP.sub("[HP]", baris)
    baris = POLA_ANGKA_PANJANG.sub(samarkan_angka, baris)
    return baris


def cek_akhir(teks: str, nama: list[str]) -> list[str]:
    masalah = []
    for kata in nama:
        if re.search(rf"\b{re.escape(kata)}\b", teks, re.IGNORECASE):
            masalah.append(f"nama pemilik masih muncul: {kata[0]}***")
    if POLA_EMAIL.search(teks):
        masalah.append("masih ada email")
    if m := POLA_ANGKA_PANJANG.search(teks):
        masalah.append(f"masih ada deretan angka panjang (mungkin rekening/NIK): ...{m.group()[-4:]}")
    if m := POLA_DATA_DIRI.search(teks):
        masalah.append(f"masih ada kata data diri: '{m.group()}'")
    return masalah


def baca_halaman(sumber: str | Path | bytes, password: str | None = None) -> list[list[str]]:
    import io
    berkas = io.BytesIO(sumber) if isinstance(sumber, bytes) else sumber
    with pdfplumber.open(berkas, password=password or "") as pdf:
        return [[b.strip() for b in (hal.extract_text() or "").splitlines() if b.strip()] for hal in pdf.pages]


POLA_NOMOR_HALAMAN = re.compile(r"^(?:halaman|hal\.?|page)\s*\d+\s*(?:dr|dari|of|/)\s*\d+$", re.IGNORECASE)
KATA_KOLOM = ("tanggal", "date", "keterangan", "deskripsi", "description", "debit", "kredit", "credit",
              "saldo", "balance", "masuk", "keluar", "mutasi", "transaksi")


def judul_kolom(baris: str) -> bool:
    kecil = baris.lower()
    return sum(k in kecil for k in KATA_KOLOM) >= 3 and not POLA_NOMINAL.search(baris)


def cari_kepala_halaman(halaman: list[list[str]]) -> int:
    """Kepala halaman = baris-baris PALING ATAS yang teksnya persis sama di sebagian besar halaman
    (judul, S/N, tanggal cetak), berhenti di judul kolom tabel. Hasilnya: berapa baris teratas yang dibuang.
    Sengaja ketat: baris transaksi seperti 'Bunga Tabungan' juga sering berulang, jadi jangan ikut terbuang."""
    if len(halaman) < 2:
        return 0
    batas = max(2, round(0.6 * len(halaman)))
    panjang = 0
    for i in range(8):
        hitung: dict[str, int] = {}
        for h in halaman:
            if i < len(h):
                hitung[h[i]] = hitung.get(h[i], 0) + 1
        teratas, n = max(hitung.items(), key=lambda x: x[1], default=("", 0))
        if n < batas or baris_transaksi(teratas):
            break
        panjang = i + 1
        if judul_kolom(teratas):
            break
    return panjang


def kepala_halaman(h: list[str], i: int, panjang: int, contoh: list[str]) -> bool:
    if POLA_NOMOR_HALAMAN.match(h[i]):
        return True
    return i < panjang and i < len(contoh) and h[i] == contoh[i]


POLA_UJUNG = re.compile(r"(\d[\d.,]*)\s+(\d[\d.,]*)\s*$")  # dua angka terakhir di baris = jumlah, saldo
POLA_SALDO_AWAL = re.compile(r"(?:saldo awal|opening balance|beginning balance)\D*?(\d[\d.,]*)", re.IGNORECASE)


def ke_angka(teks: str) -> int | None:
    teks = teks.rstrip(".,")
    if re.search(r"[.,]\d{2}$", teks):  # sen: 1.250.000,00 / 1,250,000.00
        teks = teks[:-3]
    digit = re.sub(r"[.,]", "", teks)
    return int(digit) if digit.isdigit() else None


def tandai_arah(baris: list[str], indeks_trx: list[int]) -> tuple[int, list[str]]:
    """Kolom KELUAR/MASUK hilang saat PDF jadi teks, jadi arah dibuktikan dari saldo:
    saldo turun sebesar jumlah = KELUAR, naik = MASUK. Kalau tidak nyambung, kemungkinan ada baris terlewat."""
    saldo_lalu = None
    for b in baris:
        if m := POLA_SALDO_AWAL.search(b):
            saldo_lalu = ke_angka(m.group(1))
            break
    terisi, putus = 0, []
    for i in indeks_trx:
        m = POLA_UJUNG.search(baris[i])
        jumlah, saldo = (ke_angka(m.group(1)), ke_angka(m.group(2))) if m else (None, None)
        if jumlah is None or saldo is None:
            saldo_lalu = None
            continue
        if saldo_lalu is not None:
            if saldo == saldo_lalu - jumlah:
                baris[i] += "  [KELUAR]"
                terisi += 1
            elif saldo == saldo_lalu + jumlah:
                baris[i] += "  [MASUK]"
                terisi += 1
            else:
                tanggal = POLA_TANGGAL.search(baris[i])
                putus.append(f"saldo tidak nyambung sebelum transaksi {tanggal.group() if tanggal else ''} "
                             f"Rp{jumlah:,}".replace(",", "."))
        saldo_lalu = saldo
    return terisi, putus


def sensor_pdf(sumber: str | Path | bytes, password: str | None = None) -> HasilSensor:
    halaman = baca_halaman(sumber, password)
    total = sum(len(h) for h in halaman)
    if not total:
        return HasilSensor("", len(halaman), 0, 0, peringatan=[
            "PDF tidak punya teks (kemungkinan hasil scan/foto). Tidak bisa disensor tanpa OCR."])

    nama = kata_nama_pemilik()
    panjang_kepala = cari_kepala_halaman(halaman)
    contoh = halaman[-1][:panjang_kepala] if panjang_kepala else []  # halaman terakhir tidak punya blok data diri
    # 1. buang kepala halaman (judul, S/N, tanggal cetak) dan nomor halaman, lalu sambung semua halaman
    isi, buangan = [], []
    for h in halaman:
        for i, b in enumerate(h):
            (buangan if kepala_halaman(h, i, panjang_kepala, contoh) else isi).append(b)

    # 2. daftar putih: tabel transaksi = dari transaksi pertama sampai terakhir, ditambah 1 baris sebelum
    #    (deskripsi yang ditulis di atas baris tanggal) dan 2 baris sesudah (jenis transaksi, rekening lawan)
    indeks_trx = [i for i, b in enumerate(isi) if baris_transaksi(b)]
    awal, akhir = (indeks_trx[0] - 1, indeks_trx[-1] + 2) if indeks_trx else (len(isi), -1)
    terisi, putus = tandai_arah(isi, indeks_trx)

    diambil = []
    for i, b in enumerate(isi):
        if POLA_DATA_DIRI.search(b):
            buangan.append(b)
        elif awal <= i <= akhir or POLA_RINGKASAN.search(b):
            diambil.append(sensor_baris(b, nama))
        else:
            buangan.append(b)

    teks = "\n".join(diambil)
    peringatan = cek_akhir(teks, nama)
    if not indeks_trx:
        peringatan.append("tidak ada baris transaksi yang dikenali (format bank ini belum didukung?)")
    if not nama:
        peringatan.append("NAMA_PEMILIK belum diisi di .env, nama kamu tidak bisa disensor")
    return HasilSensor(teks, len(halaman), total, len(diambil), buangan, peringatan,
                       len(indeks_trx), terisi, putus)


def main(argv: list[str]) -> None:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return
    path = Path(argv[0])
    if not path.exists():
        sys.exit(f"File tidak ditemukan: {path}")
    try:
        hasil = sensor_pdf(path)
    except PDFPasswordIncorrect:
        # beberapa bank mengunci e-statement. Password diketik di terminal, tidak tampil dan tidak tersimpan.
        hasil = sensor_pdf(path, getpass.getpass("PDF ini dikunci. Password PDF (tidak tampil saat diketik): "))

    garis = "─" * 60
    print(f"\n{garis}\nTEKS YANG AKAN DIKIRIM KE GEMINI (mode cek: tidak ada yang dikirim)\n{garis}")
    print(hasil.teks or "(kosong)")
    print(garis)
    print(f"{hasil.halaman} halaman, {hasil.total_baris} baris di PDF, "
          f"{hasil.baris_diambil} diambil, {len(hasil.buangan)} dibuang")
    print(f"{hasil.jumlah_transaksi} transaksi terdeteksi, {hasil.arah_terisi} arahnya terbukti dari saldo "
          f"(sisanya ditebak model)")
    for p in hasil.saldo_putus:
        print(f"   ⚠️ {p}")
    if "--buangan" in argv:
        print(f"\nBARIS YANG DIBUANG (hanya tampil di laptopmu):\n" + "\n".join(f"  ✂ {b}" for b in hasil.buangan))
    if hasil.aman:
        print("\n✅ AMAN: tidak ditemukan nama, rekening, NIK, email, atau kata data diri.")
        print("   Tetap baca teks di atas sekali lagi dengan matamu sendiri.")
    else:
        print("\n⛔ TIDAK AMAN, teks ini tidak akan dikirim:")
        for p in hasil.peringatan:
            print(f"   - {p}")


if __name__ == "__main__":
    main(sys.argv[1:])
