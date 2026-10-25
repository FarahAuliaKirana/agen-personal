import asyncio
import logging
import os
import re
import httpx

from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message
from dotenv import load_dotenv

load_dotenv(override=True)
TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.environ["OWNER_CHAT_ID"])

dp = Dispatcher()
dp.message.filter(F.chat.id == OWNER_ID)  # cuma kamu yang dilayani


@dp.message(CommandStart())
async def start(message: Message):
    await message.answer("Halo! Bot kamu udah hidup 👋")


@dp.message(F.text.lower().startswith("ide:"))
async def handle_ide_command(message: Message):
    await message.answer("Masuk Parking Lot 🅿️")


X_LINK = re.compile(r"https?://(?:www\.)?(?:x|twitter)\.com/(\w+)/status/(\d+)")


async def ambil_post_x(user: str, post_id: str) -> dict:
    url = f"https://api.fxtwitter.com/{user}/status/{post_id}"
    headers = {"User-Agent": "agen-personal/0.1 (bot Telegram pribadi)"}
    async with httpx.AsyncClient(timeout=15, headers=headers) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()["tweet"]


@dp.message(F.text.contains("x.com/") | F.text.contains("twitter.com/"))
async def handle_link_x(message: Message):
    match = X_LINK.search(message.text)
    if not match:
        await message.answer("Ini kayak link X, tapi bukan link post. Kirim link post-nya ya.")
        return

    user, post_id = match.groups()
    try:
        tweet = await ambil_post_x(user, post_id)
    except (httpx.HTTPError, KeyError):
        logging.exception("Gagal ambil post X: %s", post_id)
        await message.answer("Gagal ambil post X. Coba kirim screenshot-nya aja.")
        return

    author = tweet["author"]
    await message.answer(
        f"{author['name']} (@{author['screen_name']})\n\n"
        f"{tweet['text']}\n\n"
        f"❤️ {tweet['likes']}"
    )

    media = tweet.get("media", {}).get("all", [])
    logging.info("Jumlah media: %d", len(media))
    for item in media[:4]:
        gambar = item["url"] if item["type"] == "photo" else item["thumbnail_url"]
        await message.answer_photo(gambar)


@dp.message(F.text)
async def echo(message: Message):
    await message.answer(f"Kamu bilang: {message.text}")


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())