import asyncio
import os
import sys
import time

from dotenv import load_dotenv

load_dotenv(override=True)

from google import genai

import dokumen


async def main():
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    with open(sys.argv[1], "rb") as f:
        pdf = f.read()
    for model, level in [("gemini-3.8-flash", "low"), ("gemini-3.1-flash-lite", None)]:
        mulai = time.perf_counter()
        try:
            r = await dokumen.rinci_tugas(client, model, pdf=pdf, thinking_level=level)
            print(f"{model} ({level}): {time.perf_counter() - mulai:.1f} detik, judul: {r.judul}")
        except Exception as e:
            print(f"{model} ({level}): {time.perf_counter() - mulai:.1f} detik, GAGAL: {e!r}")


asyncio.run(main())