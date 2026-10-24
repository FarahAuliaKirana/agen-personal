import asyncio
import logging
import os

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


@dp.message(F.text)
async def echo(message: Message):
    await message.answer(f"Kamu bilang: {message.text}")


async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())