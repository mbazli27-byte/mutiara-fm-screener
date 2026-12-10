import json
import os
import subprocess
import sys
import time
import wave
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import requests
from faster_whisper import WhisperModel
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

MY_TZ = ZoneInfo("Asia/Kuala_Lumpur")

STREAM_URLS = [
    "https://playerservices.streamtheworld.com/api/livestream-redirect/MUTIARA_FMAAC_SC",
    "https://playerservices.streamtheworld.com/pls/MUTIARA_FMAAC.pls",
]

APPS_SCRIPT_URL = os.environ.get("APPS_SCRIPT_URL", "").strip()
APPS_SCRIPT_SECRET = os.environ.get("APPS_SCRIPT_SECRET", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()

TEST_MINUTES = int(os.environ.get("TEST_MINUTES", "0") or "0")
RECORD_ONLY = os.environ.get("RECORD_ONLY", "false").lower() == "true"

# Senarai produk makanan/minuman yang disahkan bukan ubat (kosong pada permulaan)
SKIP_LIST = []

# Jadual 1 jam setiap hari (0=Isnin, 1=Selasa, 2=Rabu, 3=Khamis, 4=Jumaat)
# Format: weekday: (jam_mula_24j, minit_mula)
DAILY_SCHEDULE = {
    0: (10, 0),  # Isnin: 10:00 - 11:00 pagi
    1: (14, 0),  # Selasa: 2:00 - 3:00 petang
    2: (9, 0),   # Rabu: 9:00 - 10:00 pagi
    3: (15, 0),  # Khamis: 3:00 - 4:00 petang
    4: (11, 0),  # Jumaat: 11:00 pagi - 12:00 tengah hari
}


class AdEntry(BaseModel):
    masa: str = Field(
        description="Offset masa dari mula slot dan anggaran waktu jam, cth: [00:12:30] ~14:12"
    )
    produk: str = Field(
        description="Nama jenama dan produk atau nama klinik/perkhidmatan"
    )
    kategori: str = Field(
        description="Pilih satu: Produk, Perkhidmatan, atau Semak"
    )
    teks_iklan: str = Field(
        description="Teks penuh iklan secara verbatim dari transkrip. Tandakan bahagian tidak jelas sebagai [tidak jelas]."
    )
    mal_not: str = Field(
        description="Nombor MAL atau NOT jika disebut dalam iklan, jika tiada tulis 'Tidak disebut'"
    )
    kkliu: str = Field(
        description="Tulis 'Ya - [petikan ayat kelulusan]' jika ayat kelulusan Lembaga Iklan Ubat / KKLIU kedengaran di hujung iklan, jika tiada tulis 'Tidak kedengaran'"
    )
    keyakinan: str = Field(
        description="Pilih satu: Tinggi, Sederhana, atau Rendah"
    )
    nota_semakan: str = Field(
        description="Nota untuk pegawai semak semasa mendengar audio. Mulakan dengan 'EJAAN NAMA TIDAK PASTI - ' jika ejaan nama produk tidak pasti."
    )
    dalam_waktu: str = Field(
        description="Tulis 'Ya (HH:MM-HH:MM)' mengikut slot masa saringan jika iklan disiarkan dalam waktu tersebut, jika tidak tulis 'Tidak (HH:MM-HH:MM)'"
    )
    nama_quest: str = Field(
        description="Nama carian bersih dalam HURUF BESAR (jenama + produk, 1 hingga 4 patah perkataan, tanpa saiz pek). Isi sekali sahaja bagi setiap produk pada hari tersebut; biarkan kosong '' jika ulangan atau bukan produk QUEST3+."
    )
    kategori_quest: str = Field(
        description="Pilih satu: Farmaseutikal, Kosmetik, Bukan QUEST3+ (alat perubatan), atau Bukan QUEST3+ (perkhidmatan perubatan)"
    )


class ScreeningResult(BaseModel):
    ads: list[AdEntry]


def now_my() -> datetime:
    return datetime.now(MY_TZ)


def format_offset(seconds: float) -> str:
    total_sec = max(0, int(seconds))
    hrs = total_sec // 3600
    mins = (total_sec % 3600) // 60
    secs = total_sec % 60
    return f"[{hrs:02d}:{mins:02d}:{secs:02d}]"


def wait_until_target() -> tuple[datetime, datetime, list[str], datetime]:
    """Tunggu sehingga waktu sasaran hari ini mengikut DAILY_SCHEDULE."""
    notes = []
    current = now_my()

    if TEST_MINUTES > 0:
        end_time = current + timedelta(minutes=TEST_MINUTES)
        print(f"[MOD UJIAN] Merekod selama {TEST_MINUTES} minit bermula {current.strftime('%H:%M:%S')} MYT.")
        return current, end_time, notes, current

    weekday = current.weekday()
    if weekday not in DAILY_SCHEDULE:
        print(f"[JADUAL] Hari ini (weekday={weekday}) tiada dalam jadual saringan. Keluar.")
        sys.exit(0)

    start_hour, start_min = DAILY_SCHEDULE[weekday]
    target_start = current.replace(hour=start_hour, minute=start_min, second=0, microsecond=0)
    target_end = target_start + timedelta(hours=1)
    window_label = f"{target_start.strftime('%H:%M')} - {target_end.strftime('%H:%M')} MYT"

    if current < target_start:
        wait_seconds = (target_start - current).total_seconds()
        max_wait = 5 * 3600  # Maksimum 5 jam menunggu
        if wait_seconds > max_wait:
            print(f"[AMARAN] Masa menunggu ({wait_seconds/60:.1f} minit) melebihi 5 jam. Keluar.")
            sys.exit(0)
        print(f"[JADUAL] Kini {current.strftime('%H:%M:%S')} MYT. Menunggu {wait_seconds/60:.1f} minit sehingga {window_label}...")
        time.sleep(wait_seconds)
        actual_start = now_my()
    elif current < target_end:
        late_mins = (current - target_start).total_seconds() / 60.0
        msg = f"PERHATIAN: Kerja GitHub bermula lewat pada {current.strftime('%H:%M:%S')} MYT (terlepas {late_mins:.1f} minit pertama selepas {target_start.strftime('%H:%M')})."
        print(f"[LEWAT] {msg}")
        notes.append(msg)
        actual_start = current
    else:
        print(f"[TERLEPAS] Kini sudah {current.strftime('%H:%M:%S')} MYT (melepasi {target_end.strftime('%H:%M')}). Tiada rakaman dibuat.")
        sys.exit(0)

    return actual_start, target_end, notes, target_start


def record_stream(end_time: datetime, output_mp3: str) -> list[str]:
    """Rakam strim sehingga end_time, sambung semula jika terputus, dan cantum semua bahagian."""
    os.makedirs("chunks", exist_ok=True)
    chunk_files = []
    log_notes = []
    chunk_idx = 0
    url_idx = 0

    while now_my() < end_time:
        remaining_sec = (end_time - now_my()).total_seconds()
        if remaining_sec <= 1:
            break

        chunk_idx += 1
        chunk_path = f"chunks/part_{chunk_idx:03d}.mp3"
        stream_url = STREAM_URLS[url_idx % len(STREAM_URLS)]
        print(f"[RAKAM] Bahagian {chunk_idx} | Baki masa: {remaining_sec:.0f}s | URL: {stream_url}")

        cmd = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "10",
            "-i",
            stream_url,
            "-t",
            str(int(remaining_sec)),
            "-ac",
            "1",
            "-ar",
            "22050",
            "-b:a",
            "64k",
            chunk_path,
        ]

        try:
            subprocess.run(cmd, timeout=remaining_sec + 30, check=False)
        except subprocess.TimeoutExpired:
            print("[RAKAM] Proses ffmpeg tamat tempoh mengikut had masa.")

        if os.path.exists(chunk_path) and os.path.getsize(chunk_path) > 2048:
            chunk_files.append(chunk_path)
            print(f"[RAKAM] Bahagian {chunk_idx} berjaya disimpan ({os.path.getsize(chunk_path)/1024:.1f} KB).")
        else:
            print(f"[AMARAN] Bahagian {chunk_idx} gagal atau kosong. Menukar URL strim dan cuba semula dalam 5 saat...")
            log_notes.append(f"Strim terputus pada {now_my().strftime('%H:%M:%S')} MYT.")
            url_idx += 1
            time.sleep(5)

    if not chunk_files:
        raise RuntimeError("Gagal merakam sebarang audio daripada strim Mutiara FM.")

    if len(chunk_files) == 1:
        os.replace(chunk_files[0], output_mp3)
    else:
        list_file = "chunks/concat.txt"
        with open(list_file, "w", encoding="utf-8") as f:
            for c in chunk_files:
                f.write(f"file '{os.path.abspath(c)}'\n")
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-hide_banner",
                "-loglevel",
                "warning",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                list_file,
                "-c",
                "copy",
                output_mp3,
            ],
            check=True,
        )

    size_mb = os.path.getsize(output_mp3) / (1024 * 1024)
    print(f"[RAKAM] Fail MP3 akhir siap: {output_mp3} ({size_mb:.2f} MB)")
    return log_notes


def decode_to_16k_mono(mp3_path: str) -> np.ndarray:
    """Nyahkod MP3 kepada 16kHz mono float32 menggunakan ffmpeg supaya bebas ralat PyAV."""
    wav_path = "temp_16k.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "warning",
            "-i",
            mp3_path,
            "-ar",
            "16000",
            "-ac",
            "1",
            "-c:a",
            "pcm_s16le",
            wav_path,
        ],
        check=True,
    )
    with wave.open(wav_path, "rb") as wf:
        frames = wf.readframes(wf.getnframes())
        audio = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return audio


def transcribe_audio(mp3_path: str, base_offset_sec: float, header_notes: list[str]) -> str:
    """Transkripsi audio menggunakan faster-whisper (model medium, CPU, int8)."""
    print("[TRANSKRIP] Menyahkod audio 16kHz mono...")
    audio_samples = decode_to_16k_mono(mp3_path)

    print("[TRANSKRIP] Memuatkan model faster-whisper 'medium' (int8)...")
    model = WhisperModel("medium", device="cpu", compute_type="int8")

    segments, info = model.transcribe(
        audio_samples,
        language="ms",
        initial_prompt="Siaran radio RTM Mutiara FM Pulau Pinang. Iklan ubat, suplemen kesihatan, produk tradisional, kosmetik, klinik, nombor MAL, kelulusan Lembaga Iklan Ubat KKLIU.",
        condition_on_previous_text=False,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=1000, threshold=0.35),
    )

    lines = []
    for note in header_notes:
        lines.append(f"*** {note} ***")
    if header_notes:
        lines.append("")

    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        stamp = format_offset(base_offset_sec + seg.start)
        lines.append(f"{stamp} {text}")

    transcript = "\n".join(lines)
    print(f"[TRANSKRIP] Selesai. Jumlah baris: {len(lines)}")
    return transcript


def fetch_confirmed_names() -> str:
    if not APPS_SCRIPT_URL or not APPS_SCRIPT_SECRET:
        return ""
    try:
        resp = requests.get(
            APPS_SCRIPT_URL,
            params={"secret": APPS_SCRIPT_SECRET, "action": "get_confirmed_names"},
            timeout=30,
        )
        data = resp.json()
        if data.get("status") == "ok":
            return data.get("confirmed_names", "")
    except Exception as exc:
        print(f"[AMARAN] Gagal membaca senarai nama disahkan dari Doc: {exc}")
    return ""


def upload_transcript(filename: str, content: str) -> None:
    resp = requests.post(
        APPS_SCRIPT_URL,
        json={
            "secret": APPS_SCRIPT_SECRET,
            "action": "save_transcript",
            "filename": filename,
            "content": content,
        },
        timeout=60,
    )
    print(f"[DRIVE] Respons muat naik transkrip: {resp.text}")


def screen_with_gemini(transcript: str, confirmed_names: str, date_str: str, slot_str: str) -> list[dict]:
    if not transcript.strip():
        return [
            {
                "tarikh": date_str,
                "masa": "[00:00:00]",
                "produk": "Tiada iklan perubatan dikesan (Transkrip kosong)",
                "kategori": "Semak",
                "teks_iklan": "-",
                "mal_not": "-",
                "kkliu": "-",
                "keyakinan": "Rendah",
                "nota_semakan": "Transk
