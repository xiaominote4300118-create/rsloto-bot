import asyncio
import hashlib
import json
import logging
import os
import random
import re
from typing import List, Optional, Tuple

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "15"))

DATA_DIR = os.getenv("DATA_DIR", "/app/data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except Exception:
    DATA_DIR = "."
DATA_FILE = os.path.join(DATA_DIR, "data.json")

# Заголовки как в рабочей версии (без no-cache)
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Referer": "https://www.stoloto.ru/",
    "Gosloto-Partner": "bXMjXFRXZ3coWXh6R3s1NTdUX3dnWlBMLUxmdg",
    "Device-Type": "STOLOTO",
}

LOTTERIES = {
    "keno": ("Кено", "🎲", "keno2"),
    "top3": ("Топ-3", "🎲", "top3"),
}

# Минимально допустимый номер тиража (отсекает старый кэш 267755)
MIN_DRAW = {
    "keno": 333000,
    "top3": 272000,
}

COMMANDS = {
    "!кено": "keno",
    "!keno": "keno",
    "!топ": "top3",
    "!топ3": "top3",
    "!top3": "top3",
}

# ================== ХРАНИЛИЩЕ ==================
def load_data() -> dict:
    if not os.path.exists(DATA_FILE):
        return {"bindings": {}, "last_sig": {}, "last_draw": {}}
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
            d.setdefault("bindings", {})
            d.setdefault("last_sig", {})
            d.setdefault("last_draw", {})
            return d
    except Exception:
        return {"bindings": {}, "last_sig": {}, "last_draw": {}}

def save_data(d: dict) -> None:
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)

def pkey(chat_id: int, thread_id: Optional[int]) -> str:
    return f"{chat_id}:{thread_id or 0}"

def set_bind(chat_id: int, thread_id: Optional[int], key: str) -> None:
    d = load_data()
    d["bindings"][pkey(chat_id, thread_id)] = key
    save_data(d)

def get_bind(chat_id: int, thread_id: Optional[int]) -> Optional[str]:
    return load_data()["bindings"].get(pkey(chat_id, thread_id))

def del_bind(chat_id: int, thread_id: Optional[int]) -> bool:
    d = load_data()
    k = pkey(chat_id, thread_id)
    if k in d["bindings"]:
        del d["bindings"][k]
        save_data(d)
        return True
    return False

def get_places(key: str) -> List[Tuple[int, int]]:
    res = []
    for pk, lk in load_data()["bindings"].items():
        if lk == key:
            try:
                c, t = pk.split(":")
                res.append((int(c), int(t)))
            except Exception:
                pass
    return res

def get_sig(key: str) -> Optional[str]:
    return load_data()["last_sig"].get(key)

def set_sig(key: str, sig: str) -> None:
    d = load_data()
    d["last_sig"][key] = sig
    save_data(d)

def get_last_draw(key: str) -> Optional[int]:
    v = load_data()["last_draw"].get(key)
    return int(v) if str(v).isdigit() else None

def set_last_draw(key: str, draw_id: str) -> None:
    if str(draw_id).isdigit():
        d = load_data()
        d["last_draw"][key] = str(int(draw_id))
        save_data(d)

# ================== ЛОГИКА И ФОРМАТ ==================
def clean_nums(raw) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        out = []
        for x in raw:
            s = str(x).strip()
            if s.isdigit():
                out.append(str(int(s)))
        return out
    if isinstance(raw, str):
        return [str(int(x)) for x in re.findall(r"\d+", raw)]
    return []

def calc_keno_label(main20: List[str]) -> str:
    ints = [int(x) for x in main20 if str(x).isdigit()]
    if not ints:
        return "Столбец 1"

    odd = sum(1 for x in ints if x % 2 == 1)
    even = len(ints) - odd
    if odd > even:
        parity = "Больше нечётных"
    elif even > odd:
        parity = "Больше чётных"
    else:
        parity = "Поровну"

    counts = {i: 0 for i in range(1, 11)}
    for x in ints:
        c = x % 10
        if c == 0:
            c = 10
        counts[c] += 1

    mx = max(counts.values())
    best_col = max(k for k, v in counts.items() if v == mx)
    return f"{parity} · Столбец {best_col}"

def build_result(key: str, draw_id: str, nums: List[str]) -> Tuple[str, str]:
    name, emoji, gid = LOTTERIES[key]
    did = f"№{draw_id}" if draw_id else "—"

    if gid == "top3":
        combo = " - ".join(nums[:3])
        text = f"{emoji} {name}\nТираж: {did}\n{combo}"
    else:
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        row1 = " ".join(main20[:10])
        row2 = " ".join(main20[10:20])
        label = calc_keno_label(main20)
        text = f"{emoji} {name}\nТираж: {did}\n{label}\n{row1}\n{row2}"

    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    return sig, text

# ================== ЗАПРОС К API ==================
async def fetch_draw(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    name, emoji, gid = LOTTERIES[key]
    url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={gid}"

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status != 200:
                    return None, None, f"HTTP {r.status}"
                data = await r.json()
    except Exception as e:
        return None, None, f"{type(e).__name__}: {e}"

    draws = data.get("draws") if isinstance(data, dict) else None
    if not draws or not isinstance(draws, list):
        return None, None, "Нет списка тиражей"

    draw = draws[0]
    draw_id = str(draw.get("number") or draw.get("drawNumber") or draw.get("id") or "")
    nums = clean_nums(
        draw.get("winningCombination")
        or draw.get("winningNumbers")
        or draw.get("numbers")
        or []
    )

    if not draw_id.isdigit() or not nums:
        return None, None, f"Нет данных в тираже: {str(draw)[:100]}"

    # Отбрасываем старый кэш (например, 267755 для Топ-3)
    min_allowed = MIN_DRAW.get(key, 0)
    if int(draw_id) < min_allowed:
        return None, None, f"Устаревший тираж {draw_id} (допустимо от {min_allowed})"

    set_last_draw(key, draw_id)
    sig, text = build_result(key, draw_id, nums)
    return sig, text, None

# ================== БОТ ==================
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if not BOT_TOKEN:
    raise RuntimeError("Не задана переменная окружения BOT_TOKEN!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def tid(msg: Message) -> Optional[int]:
    return msg.message_thread_id if msg.is_topic_message else None

async def send_res(chat_id: int, thread_id: Optional[int], text: str) -> None:
    kwargs = {"chat_id": chat_id, "text": text}
    if thread_id:
        kwargs["message_thread_id"] = thread_id
    await bot.send_message(**kwargs)

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "👋 Бот результатов Топ-3 и Кено\n\n"
        "В нужной ветке отправьте:\n"
        "!топ или !топ3 — привязать Топ-3\n"
        "!кено — привязать Кено\n\n"
        "Проверка: !итог\n"
        "Статус: !статус\n"
        "Отвязать: !отвязать"
    )

@dp.message(F.text)
async def on_msg(message: Message):
    text_low = message.text.strip().lower()
    chat_id = message.chat.id
    thread_id = tid(message)

    for cmd, key in COMMANDS.items():
        if text_low == cmd or text_low.startswith(cmd + " "):
            set_bind(chat_id, thread_id, key)
            name = LOTTERIES[key][0]
            await message.reply(f"✅ Ветка привязана к {name}.")
            sig, res_text, err = await fetch_draw(key)
            if res_text:
                await send_res(chat_id, thread_id, res_text)
                if sig:
                    set_sig(key, sig)
            else:
                await send_res(chat_id, thread_id, f"⚠️ Ошибка: {err}")
            return

    if text_low == "!итог":
        key = get_bind(chat_id, thread_id)
        if not key:
            await message.reply("⚠️ Сначала привяжите: !кено или !топ")
            return
        msg = await message.reply("⏳ Загружаю...")
        sig, res_text, err = await fetch_draw(key)
        if not res_text:
            await msg.edit_text(f"❌ Ошибка: {err}")
            return
        await msg.edit_text(res_text)
        if sig:
            set_sig(key, sig)
        return

    if text_low == "!статус":
        key = get_bind(chat_id, thread_id)
        if key:
            await message.reply(f"📌 Привязано: {LOTTERIES[key][0]}")
        else:
            await message.reply("Привязки нет.")
        return

    if text_low == "!отвязать":
        if del_bind(chat_id, thread_id):
            await message.reply("🗑 Привязка удалена.")
        else:
            await message.reply("Привязки не было.")
        return

async def polling_loop():
    await asyncio.sleep(5)
    while True:
        try:
            active = set(load_data()["bindings"].values())
            for key in active:
                sig, res_text, err = await fetch_draw(key)
                if sig and res_text and get_sig(key) != sig:
                    set_sig(key, sig)
                    for cid, th in get_places(key):
                        try:
                            await send_res(cid, th or None, res_text)
                        except Exception as e:
                            logging.warning(f"Send {cid}:{th}: {e}")
                elif err:
                    logging.info(f"Poll {key}: {err}")
                await asyncio.sleep(random.uniform(1.5, 3.0))
        except Exception as e:
            logging.error(f"Loop error: {e}")
        await asyncio.sleep(CHECK_INTERVAL)

async def main():
    asyncio.create_task(polling_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
