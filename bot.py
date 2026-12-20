import asyncio
import hashlib
import json
import logging
import os
import random
import re
import time
from typing import List, Optional, Tuple

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message
from bs4 import BeautifulSoup

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "15"))

DATA_DIR = os.getenv("DATA_DIR", "/app/data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except Exception:
    DATA_DIR = "."
DATA_FILE = os.path.join(DATA_DIR, "data.json")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Referer": "https://www.stoloto.ru/",
    "Device-Type": "MOBILE",
    "Gosloto-Partner": "bXMjXFRXZ3coWXh6R3s1NTdUX3dnWlBMLUxmdg",
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}

# Только Топ-3 и Кено
LOTTERIES = {
    "keno": ("Кено", "🎲", "keno2"),
    "top3": ("Топ-3", "🎲", "top3"),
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

# ================== ПАРСИНГ И ЛОГИКА ==================
def clean_nums(raw) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        out = []
        for x in raw:
            if isinstance(x, dict):
                for k in ("number", "ball", "value", "digit"):
                    if k in x and str(x[k]).isdigit():
                        out.append(str(int(x[k])))
                        break
            else:
                s = str(x).strip()
                if s.isdigit():
                    out.append(str(int(s)))
        return out
    if isinstance(raw, str):
        return [str(int(x)) for x in re.findall(r"\d+", raw)]
    return []

def extract_all_draws(obj) -> List[Tuple[int, str, List[str]]]:
    """Находит все тиражи в JSON и возвращает список (номер_int, номер_str, числа)."""
    found = []

    def walk(x):
        if isinstance(x, dict):
            did = None
            for k in ("number", "drawNumber", "drawNo", "edition", "drawId"):
                if k in x and str(x[k]).isdigit():
                    did = str(int(x[k]))
                    break
            nums_raw = None
            for k in ("winningCombination", "winningNumbers", "numbers", "balls", "combination"):
                if k in x and isinstance(x[k], list) and len(x[k]) >= 3:
                    nums_raw = x[k]
                    break
            if did and nums_raw:
                nums = clean_nums(nums_raw)
                if len(nums) >= 3:
                    found.append((int(did), did, nums))
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for item in x:
                walk(item)

    walk(obj)
    return found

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
        text = f"{emoji} <b>{name}</b>\nТираж: <b>{did}</b>\n{combo}"
    else:
        # Кено: последние 20 чисел — основной столбец
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        row1 = " ".join(main20[:10])
        row2 = " ".join(main20[10:20])
        label = calc_keno_label(main20)
        text = (
            f"{emoji} <b>{name}</b>\n"
            f"Тираж: <b>{did}</b>\n"
            f"{label}\n"
            f"{row1}\n"
            f"{row2}"
        )

    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    return sig, text

# ================== ЗАПРОСЫ К СТОЛОТО ==================
async def fetch_json(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[dict], Optional[str]]:
    try:
        sep = "&" if "?" in url else "?"
        url_nc = f"{url}{sep}_={int(time.time() * 1000)}_{random.randint(1, 9999)}"
        async with session.get(url_nc, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 200:
                return await r.json(), None
            return None, f"HTTP {r.status}"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"

def parse_stoloto_html(html: str, gid: str) -> Optional[Tuple[int, str, List[str]]]:
    """Резервный парсинг HTML-страницы архива Столото."""
    soup = BeautifulSoup(html, "html.parser")

    # 1) Ищем встроенный JSON в скриптах
    for sc in soup.find_all("script"):
        if sc.string and len(sc.string) > 200 and ("winning" in sc.string.lower() or "draw" in sc.string.lower()):
            try:
                payload = json.loads(sc.string)
                draws = extract_all_draws(payload)
                if draws:
                    return max(draws, key=lambda x: x[0])
            except Exception:
                pass

    # 2) Ищем по тексту (Тур 1 / числа)
    text = soup.get_text(" ", strip=True)
    draw_id = None
    m_draw = re.search(r"Тираж\s*№?\s*(\d{4,7})", text, re.IGNORECASE)
    if m_draw:
        draw_id = m_draw.group(1)

    nums: List[str] = []
    if gid == "top3":
        m = re.search(r"Тур\s*1[:\s]*([\d\s]+)", text, re.IGNORECASE)
        if m:
            nums = [str(int(x)) for x in re.findall(r"\d", m.group(1))[:3]]
    else:
        # Ищем две строки по 10 чисел (или Тур 1 + 20 чисел)
        m_all = re.findall(r"\b\d{1,2}\b", text)
        if len(m_all) >= 20:
            nums = [str(int(x)) for x in m_all[-20:]]

    if draw_id and nums:
        return int(draw_id), draw_id, nums
    return None

async def get_stoloto_result(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    name, emoji, gid = LOTTERIES[key]
    last_known = get_last_draw(key)

    candidates: List[Tuple[int, str, List[str]]] = []
    errors = []

    async with aiohttp.ClientSession() as session:
        # Пробуем API с разными count и версиями
        for ver in ("v34", "v35"):
            for count in (5, 1, 10):
                url = f"https://www.stoloto.ru/p/api/mobile/api/{ver}/service/draws/archive?count={count}&game={gid}"
                data, err = await fetch_json(session, url)
                if not data:
                    if err:
                        errors.append(err)
                    continue
                draws = extract_all_draws(data)
                if draws:
                    candidates.extend(draws)
                await asyncio.sleep(0.3)

        # Резерв: HTML-страница архива
        if not candidates or (last_known is not None and max(c[0] for c in candidates) < last_known):
            html_url = f"https://www.stoloto.ru/{gid}/archive/"
            try:
                sep = "?" if "?" not in html_url else "&"
                async with session.get(
                    f"{html_url}{sep}_={int(time.time() * 1000)}",
                    headers=HEADERS,
                    timeout=aiohttp.ClientTimeout(total=15),
                ) as r:
                    if r.status == 200:
                        html = await r.text()
                        parsed = parse_stoloto_html(html, gid)
                        if parsed:
                            candidates.append(parsed)
            except Exception as e:
                errors.append(str(e))

    if not candidates:
        return None, None, errors[-1] if errors else "Нет данных"

    # Берём тираж с максимальным номером
    best = max(candidates, key=lambda x: x[0])
    draw_num, draw_id_str, nums = best

    # Если максимальный всё равно старый — не откатываемся назад
    if last_known is not None and draw_num < last_known:
        return None, None, f"Кэш вернул старый тираж {draw_id_str}"

    set_last_draw(key, draw_id_str)
    sig, text = build_result(key, draw_id_str, nums)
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
    kwargs = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if thread_id:
        kwargs["message_thread_id"] = thread_id
    await bot.send_message(**kwargs)

@dp.message(CommandStart())
async def cmd_start(message: Message):
    await message.answer(
        "👋 <b>Бот результатов Топ-3 и Кено</b>\n\n"
        "В нужной ветке отправьте:\n"
        "<code>!топ</code> или <code>!топ3</code> — привязать Топ-3\n"
        "<code>!кено</code> — привязать Кено\n\n"
        "Ручная проверка: <code>!итог</code>\n"
        "Статус: <code>!статус</code>\n"
        "Отвязать: <code>!отвязать</code>",
        parse_mode="HTML",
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
            await message.reply(f"✅ Ветка привязана к <b>{name}</b>.", parse_mode="HTML")
            sig, res_text, err = await get_stoloto_result(key)
            if res_text:
                await send_res(chat_id, thread_id, res_text)
                if sig:
                    set_sig(key, sig)
            else:
                await send_res(chat_id, thread_id, f"⚠️ Ошибка: <code>{err}</code>")
            return

    if text_low == "!итог":
        key = get_bind(chat_id, thread_id)
        if not key:
            await message.reply("⚠️ Сначала привяжите: <code>!кено</code> или <code>!топ</code>", parse_mode="HTML")
            return
        msg = await message.reply("⏳ Загружаю...")
        sig, res_text, err = await get_stoloto_result(key)
        if not res_text:
            await msg.edit_text(f"❌ Ошибка: <code>{err}</code>", parse_mode="HTML")
            return
        await msg.edit_text(res_text, parse_mode="HTML")
        if sig:
            set_sig(key, sig)
        return

    if text_low == "!статус":
        key = get_bind(chat_id, thread_id)
        if key:
            await message.reply(f"📌 Привязано: <b>{LOTTERIES[key][0]}</b>", parse_mode="HTML")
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
                sig, res_text, err = await get_stoloto_result(key)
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
