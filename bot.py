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

# Рабочие заголовки v34 (без Device-Type)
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
}

LOTTERIES = {
    "keno": ("Кено", "🎲", "keno2"),
    "top3": ("Топ-3", "🎲", "top3"),
}

ALL_KEYS = ("keno", "top3")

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

def set_bind(chat_id: int, thread_id: Optional[int], val: str) -> None:
    """val: 'keno', 'top3' или 'all'."""
    d = load_data()
    d["bindings"][pkey(chat_id, thread_id)] = val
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
    """Все места, куда нужно слать лотерею key (включая привязку 'all')."""
    res = []
    for pk, val in load_data()["bindings"].items():
        if val == key or val == "all":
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

# ================== ЛОГИКА ==================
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
    best_cols = sorted(k for k, v in counts.items() if v == mx)
    best_col = best_cols[len(best_cols) // 2]
    return f"{parity} · Столбец {best_col}"

def build_result(key: str, draw_id: str, nums: List[str]) -> Tuple[str, str]:
    name, emoji, gid = LOTTERIES[key]
    did = f"№{draw_id}" if draw_id else "—"

    if gid == "top3":
        combo = " - ".join(nums[:3])
        text = f"{emoji} {name}\nТираж: {did}\n{combo}"
    else:
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        main20_sorted = sorted(main20, key=lambda x: int(x))
        main20_fmt = [f"{int(x):02d}" for x in main20_sorted]
        row1 = " ".join(main20_fmt[:10])
        row2 = " ".join(main20_fmt[10:20])
        label = calc_keno_label(main20_sorted)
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
    draw_id = str(draw.get("drawNumber") or draw.get("number") or draw.get("id") or "")
    nums = clean_nums(
        draw.get("winningCombination")
        or draw.get("winningNumbers")
        or draw.get("numbers")
        or []
    )

    if not draw_id.isdigit() or not nums:
        return None, None, f"Нет данных в тираже: {str(draw)[:100]}"

    last = get_last_draw(key)
    if last is not None and int(draw_id) < last:
        return None, None, f"Кэш вернул старый тираж {draw_id} (ожидался >= {last})"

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

async def send_by_key(key: str, chat_id: int, thread_id: Optional[int]) -> None:
    sig, res_text, err = await fetch_draw(key)
    if res_text:
        await send_res(chat_id, thread_id, res_text)
        if sig:
            set_sig(key, sig)
    else:
        await send_res(chat_id, thread_id, f"⚠️ {LOTTERIES[key][0]}: {err}")

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "👋 Бот результатов Топ-3 и Кено\n\n"
        "Привязка по веткам (как раньше):\n"
        "!кено — ветка только для Кено\n"
        "!топ или !топ3 — ветка только для Топ-3\n\n"
        "Если нужно всё в одной ветке / чате без веток:\n"
        "!все (или !лотто) — привязать сразу Кено и Топ-3 сюда\n"
        "!всеитоги — вывести итоги обеих лотерей прямо сейчас\n\n"
        "Остальное:\n"
        "!итог — итог привязанной сюда лотереи\n"
        "!статус — что привязано\n"
        "!отвязать — убрать привязку"
    )

@dp.message(F.text)
async def on_msg(message: Message):
    text_low = message.text.strip().lower()
    chat_id = message.chat.id
    thread_id = tid(message)

    # --- ОТДЕЛЬНАЯ ФУНКЦИЯ: все лотереи в одной ветке/чате ---
    if text_low in ("!все", "!лотто", "!обе"):
        set_bind(chat_id, thread_id, "all")
        await message.reply("✅ Ветка/чат привязаны ко всем лотереям: Кено и Топ-3.")
        for key in ALL_KEYS:
            await send_by_key(key, chat_id, thread_id)
        return

    # --- РУЧНОЙ ВЫВОД ВСЕХ ИТОГОВ СРАЗУ ---
    if text_low in ("!всеитоги", "!все_итоги"):
        msg = await message.reply("⏳ Загружаю итоги Кено и Топ-3...")
        await msg.delete()
        for key in ALL_KEYS:
            await send_by_key(key, chat_id, thread_id)
        return

    # --- ПРИВЯЗКА ОТДЕЛЬНОЙ ЛОТЕРЕИ (КАК РАНЬШЕ, ПЕРЕЗАПИСЫВАЕТ ВЕТКУ) ---
    for cmd, key in COMMANDS.items():
        if text_low == cmd or text_low.startswith(cmd + " "):
            set_bind(chat_id, thread_id, key)
            name = LOTTERIES[key][0]
            await message.reply(f"✅ Ветка привязана к {name}.")
            await send_by_key(key, chat_id, thread_id)
            return

    # --- РУЧНОЙ ИТОГ ПО ПРИВЯЗКЕ ВЕТКИ ---
    if text_low == "!итог":
        val = get_bind(chat_id, thread_id)
        if not val:
            await message.reply("⚠️ Сначала привяжите: !кено, !топ или !все")
            return
        msg = await message.reply("⏳ Загружаю...")
        await msg.delete()
        if val == "all":
            for key in ALL_KEYS:
                await send_by_key(key, chat_id, thread_id)
        elif val in LOTTERIES:
            await send_by_key(val, chat_id, thread_id)
        return

    if text_low == "!статус":
        val = get_bind(chat_id, thread_id)
        if val == "all":
            await message.reply("📌 Привязано: все лотереи (Кено + Топ-3)")
        elif val in LOTTERIES:
            await message.reply(f"📌 Привязано: {LOTTERIES[val][0]}")
        else:
            await message.reply("Привязки нет.")
        return

    if text_low == "!отвязать" or text_low.startswith("!отвязать "):
        if del_bind(chat_id, thread_id):
            await message.reply("🗑 Привязка удалена.")
        else:
            await message.reply("Привязки не было.")
        return

async def polling_loop():
    await asyncio.sleep(5)
    while True:
        try:
            for key in ALL_KEYS:
                places = get_places(key)
                if not places:
                    continue
                sig, res_text, err = await fetch_draw(key)
                if sig and res_text and get_sig(key) != sig:
                    set_sig(key, sig)
                    for cid, th in places:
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
