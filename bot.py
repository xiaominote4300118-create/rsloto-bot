import asyncio
import hashlib
import json
import logging
import os
import random
import re
from typing import Dict, List, Optional, Tuple

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "30"))

DATA_DIR = os.getenv("DATA_DIR", "/app/data")
os.makedirs(DATA_DIR, exist_ok=True)
DATA_FILE = os.path.join(DATA_DIR, "data.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Referer": "https://www.stoloto.ru/",
}

# ================== ЛОТЕРЕИ ==================
LOTTERIES: Dict[str, dict] = {
    "keno": {"name": "Кено", "emoji": "🎲", "provider": "stoloto", "game_id": "keno2"},
    "top3": {"name": "Топ-3", "emoji": "🎲", "provider": "stoloto", "game_id": "top3"},
    "rapido": {"name": "Рапидо", "emoji": "⚡", "provider": "stoloto", "game_id": "rapido"},
    "fortune": {"name": "Фортуна", "emoji": "🍀", "provider": "nloto", "product_id": "104011"},
    "trilogy": {"name": "Трилогия", "emoji": "🔺", "provider": "nloto", "product_id": "104012"},
    "big8": {"name": "Большая 8", "emoji": "8️⃣", "provider": "nloto", "product_id": "104013"},
    "super8": {"name": "Супер 8", "emoji": "🎱", "provider": "nloto", "product_id": "104014"},
    "turnir": {"name": "Турнир", "emoji": "🏆", "provider": "nloto", "product_id": "104015"},
    "colored": {"name": "Цветные шары", "emoji": "🎨", "provider": "nloto", "product_id": "104016"},
}

COMMANDS = {
    "!кено": "keno", "!топ": "top3", "!топ3": "top3", "!рапидо": "rapido",
    "!фортуна": "fortune", "!трилогия": "trilogy", "!большая8": "big8", "!б8": "big8",
    "!супер8": "super8", "!с8": "super8", "!турнир": "turnir",
    "!цветные": "colored", "!шары": "colored",
}

# ================== ХРАНИЛИЩЕ ==================
def load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return {"bindings": {}, "last_sig": {}}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
            d.setdefault("bindings", {})
            d.setdefault("last_sig", {})
            return d
    except Exception:
        return {"bindings": {}, "last_sig": {}}

def save_data(data: dict) -> None:
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)

def place_key(chat_id: int, thread_id: Optional[int]) -> str:
    return f"{chat_id}:{thread_id or 0}"

def set_binding(chat_id: int, thread_id: Optional[int], key: str) -> None:
    d = load_data()
    d["bindings"][place_key(chat_id, thread_id)] = key
    save_data(d)

def remove_binding(chat_id: int, thread_id: Optional[int]) -> bool:
    d = load_data()
    k = place_key(chat_id, thread_id)
    if k in d["bindings"]:
        del d["bindings"][k]
        save_data(d)
        return True
    return False

def get_binding(chat_id: int, thread_id: Optional[int]) -> Optional[str]:
    return load_data()["bindings"].get(place_key(chat_id, thread_id))

def get_places_for_lottery(key: str) -> List[Tuple[int, int]]:
    res = []
    for pk, lk in load_data()["bindings"].items():
        if lk == key:
            try:
                c, t = pk.split(":")
                res.append((int(c), int(t)))
            except Exception:
                pass
    return res

def get_last_sig(key: str) -> Optional[str]:
    return load_data()["last_sig"].get(key)

def set_last_sig(key: str, sig: str) -> None:
    d = load_data()
    d["last_sig"][key] = sig
    save_data(d)

# ================== ПОЛУЧЕНИЕ ДАННЫХ ==================
async def get_result(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    info = LOTTERIES[key]
    timeout = aiohttp.ClientTimeout(total=15)

    async with aiohttp.ClientSession() as session:
        if info["provider"] == "stoloto":
            url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={info['game_id']}"
            headers = dict(HEADERS)
            headers["Gosloto-Partner"] = "bXMjXFRXZ3coWXh6R3s1NTdUX3dnWlBMLUxmdg"
        else:
            url = f"https://nloto.ru/api/v2/products/{info['product_id']}/draws/history?page=0&size=1"
            headers = dict(HEADERS)
            headers["Referer"] = "https://nloto.ru/"

        try:
            async with session.get(url, headers=headers, timeout=timeout) as r:
                if r.status != 200:
                    body = await r.text()
                    return None, None, f"HTTP {r.status}: {body[:150]}"
                data = await r.json()
        except Exception as e:
            return None, None, f"Ошибка сети: {type(e).__name__}: {e}"

    if info["provider"] == "stoloto":
        draws = data.get("draws") if isinstance(data, dict) else None
        if not draws:
            return None, None, f"Нет ключа 'draws' в ответе: {str(data)[:150]}"
        draw = draws[0]
        draw_id = draw.get("drawNumber") or draw.get("number")
        nums = (
            draw.get("winningNumbers")
            or draw.get("winningCombination")
            or draw.get("numbers")
            or []
        )
    else:
        draws = data.get("draws") or data.get("items") or data.get("content") if isinstance(data, dict) else None
        if not draws:
            return None, None, f"Нет списка тиражей в ответе: {str(data)[:150]}"
        draw = draws[0]
        draw_id = draw.get("drawNumber") or draw.get("number") or draw.get("id")
        nums = (
            draw.get("winningNumbers")
            or draw.get("winningCombination")
            or draw.get("numbers")
            or draw.get("balls")
            or []
        )

    if not nums:
        return None, None, f"Тираж найден, но нет чисел: {str(draw)[:200]}"

    sep = " - " if len(nums) <= 3 else ", "
    combo = sep.join(map(str, nums))
    draw_str = f"№{draw_id}" if draw_id else "—"
    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(map(str, nums))}".encode()).hexdigest()[:16]

    text = (
        f"{info['emoji']} <b>{info['name']}</b>\n"
        f"Тираж: <b>{draw_str}</b>\n"
        f"<code>{combo}</code>"
    )
    return sig, text, None

# ================== БОТ ==================
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def get_thread_id(msg: Message) -> Optional[int]:
    return msg.message_thread_id if msg.is_topic_message else None

async def send_result(chat_id: int, thread_id: Optional[int], text: str):
    kwargs = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if thread_id:
        kwargs["message_thread_id"] = thread_id
    await bot.send_message(**kwargs)

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "👋 <b>Бот результатов лотерей</b>\n\n"
        "Отправьте в нужной ветке команду:\n"
        "<code>!кено</code>, <code>!топ</code>, <code>!рапидо</code>, "
        "<code>!фортуна</code>, <code>!трилогия</code>, <code>!большая8</code>, "
        "<code>!супер8</code>, <code>!турнир</code>, <code>!цветные</code>\n\n"
        "Проверка: <code>!итог</code>",
        parse_mode="HTML",
    )

@dp.message(F.text)
async def handle_text(message: Message):
    text_low = message.text.strip().lower()
    chat_id = message.chat.id
    thread_id = get_thread_id(message)

    for cmd, key in COMMANDS.items():
        if text_low == cmd or text_low.startswith(cmd + " "):
            set_binding(chat_id, thread_id, key)
            info = LOTTERIES[key]
            await message.reply(
                f"✅ Ветка привязана к <b>{info['name']}</b>.",
                parse_mode="HTML",
            )
            sig, res_text, err = await get_result(key)
            if res_text:
                await send_result(chat_id, thread_id, res_text)
                if sig:
                    set_last_sig(key, sig)
            else:
                await send_result(chat_id, thread_id, f"⚠️ Ошибка: <code>{err}</code>")
            return

    if text_low == "!итог":
        key = get_binding(chat_id, thread_id)
        if not key:
            await message.reply("⚠️ Сначала привяжите: <code>!топ</code>", parse_mode="HTML")
            return
        msg = await message.reply("⏳ Загружаю...")
        sig, res_text, err = await get_result(key)
        if not res_text:
            await msg.edit_text(f"❌ Ошибка: <code>{err}</code>", parse_mode="HTML")
            return
        await msg.edit_text(res_text, parse_mode="HTML")
        if sig:
            set_last_sig(key, sig)
        return

    if text_low == "!статус":
        key = get_binding(chat_id, thread_id)
        await message.reply(
            f"📌 Привязано: <b>{LOTTERIES[key]['name']}</b>" if key else "Привязки нет.",
            parse_mode="HTML",
        )
        return

    if text_low == "!отвязать":
        await message.reply("🗑 Отвязано." if remove_binding(chat_id, thread_id) else "Привязки не было.")
        return

async def polling_loop():
    await asyncio.sleep(5)
    while True:
        try:
            active = set(load_data()["bindings"].values())
            for key in active:
                sig, res_text, err = await get_result(key)
                if sig and res_text and get_last_sig(key) != sig:
                    set_last_sig(key, sig)
                    for cid, tid in get_places_for_lottery(key):
                        try:
                            await send_result(cid, tid or None, res_text)
                        except Exception as e:
                            logging.warning(f"Send {cid}:{tid}: {e}")
                await asyncio.sleep(random.uniform(2, 4))
        except Exception as e:
            logging.error(f"Loop: {e}")
        await asyncio.sleep(CHECK_INTERVAL)

async def main():
    asyncio.create_task(polling_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
