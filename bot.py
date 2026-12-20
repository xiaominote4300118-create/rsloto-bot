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

# ================== ЛОТЕРЕИ ==================
LOTTERIES = {
    "keno": ("Кено", "🎲", "stoloto", "keno2", ""),
    "top3": ("Топ-3", "🎲", "stoloto", "top3", ""),
    "rapido": ("Рапидо", "⚡", "stoloto", "rapido", ""),
    "fortune": ("Фортуна", "🍀", "nloto", "104011", "https://nloto.ru/lottery/fortune/history"),
    "trilogy": ("Трилогия", "🔺", "nloto", "104012", "https://nloto.ru/lottery/digital-trilogy/history"),
    "big8": ("Большая 8", "8️⃣", "nloto", "104013", "https://nloto.ru/lottery/digital-8x20-big8/history"),
    "super8": ("Супер 8", "🎱", "nloto", "104014", "https://nloto.ru/lottery/digital-8x20-super8-vgl2/history"),
    "turnir": ("Турнир", "🏆", "nloto", "104015", "https://nloto.ru/lottery/turnir/history"),
    "colored": ("Цветные шары", "🎨", "nloto", "104016", "https://nloto.ru/lottery/keno-colored_balls/history"),
}

COMMANDS = {
    "!кено": "keno",
    "!топ": "top3",
    "!топ3": "top3",
    "!рапидо": "rapido",
    "!фортуна": "fortune",
    "!трилогия": "trilogy",
    "!большая8": "big8",
    "!б8": "big8",
    "!супер8": "super8",
    "!с8": "super8",
    "!турнир": "turnir",
    "!цветные": "colored",
    "!шары": "colored",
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

# ================== ПАРСИНГ ==================
def clean_nums(raw) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        out = []
        for x in raw:
            if isinstance(x, dict):
                for k in ("number", "ball", "value", "digit"):
                    if k in x:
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

def find_in_json(obj) -> Tuple[Optional[str], List[str]]:
    best_id, best_nums = None, []

    def walk(x):
        nonlocal best_id, best_nums
        if isinstance(x, dict):
            did = None
            for k in ("drawNumber", "drawNo", "number", "edition", "drawId", "id"):
                if k in x and str(x[k]).isdigit():
                    did = str(x[k])
                    break
            for k in ("winningCombination", "winningNumbers", "numbers", "balls", "combination"):
                if k in x and isinstance(x[k], list) and len(x[k]) >= 3:
                    nums = clean_nums(x[k])
                    if len(nums) >= len(best_nums):
                        best_id, best_nums = did, nums
                    break
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for item in x:
                walk(item)

    walk(obj)
    return best_id, best_nums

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

def build_result(key: str, draw_id: Optional[str], nums: List[str]) -> Tuple[str, str]:
    name, emoji, prov, gid, _ = LOTTERIES[key]
    did = f"№{draw_id}" if draw_id else "—"

    if gid == "top3":
        combo = " - ".join(nums[:3])
        text = (
            f"{emoji} <b>{name}</b>\n"
            f"Тираж: <b>{did}</b>\n"
            f"<code>{combo}</code>"
        )

    elif gid == "keno2":
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        row1 = " ".join(main20[:10])
        row2 = " ".join(main20[10:20])
        label = calc_keno_label(main20)
        text = (
            f"{emoji} <b>{name}</b>\n"
            f"Тираж: <b>{did}</b>\n"
            f"{label}\n"
            f"<code>{row1}</code>\n"
            f"<code>{row2}</code>"
        )

    else:
        if len(nums) <= 3:
            combo = " - ".join(nums)
        else:
            combo = " ".join(nums[:20])
        text = (
            f"{emoji} <b>{name}</b>\n"
            f"Тираж: <b>{did}</b>\n"
            f"<code>{combo}</code>"
        )

    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    return sig, text

# ================== ЗАПРОСЫ ==================
async def fetch_json(session: aiohttp.ClientSession, url: str) -> Tuple[Optional[dict], Optional[str]]:
    try:
        sep = "&" if "?" in url else "?"
        url_nc = f"{url}{sep}_={int(time.time() * 1000)}"
        async with session.get(url_nc, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 200:
                return await r.json(), None
            body = await r.text()
            return None, f"HTTP {r.status}: {body[:120]}"
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"

def parse_stoloto_html_for_top3(html: str) -> Tuple[Optional[str], List[str]]:
    """Парсит HTML-страницу архива Топ-3, извлекая последний тираж."""
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)

    # Ищем номер тиража
    draw_id = None
    m_draw = re.search(r"Тираж\s*№?\s*(\d{5,7})", text, re.IGNORECASE)
    if m_draw:
        draw_id = m_draw.group(1)

    # Ищем комбинацию чисел (Тур 1: ...)
    nums: List[str] = []
    m_combo = re.search(r"Тур\s*1[:\s]*([\d\s]+)", text, re.IGNORECASE)
    if m_combo:
        raw_nums = re.findall(r"\d", m_combo.group(1))
        nums = [str(int(x)) for x in raw_nums[:3]]  # Берём первые 3 цифры

    return draw_id, nums

async def get_stoloto_html_result(session: aiohttp.ClientSession, gid: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    url = f"https://www.stoloto.ru/{gid}/archive/"
    try:
        async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 200:
                html = await r.text()
                draw_id, nums = parse_stoloto_html_for_top3(html)
                if nums:
                    sig, text = build_result("top3", draw_id, nums)
                    return sig, text, None
    except Exception as e:
        return None, None, str(e)
    return None, None, "Не удалось распарсить HTML"

async def get_result(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    name, emoji, prov, gid, archive_url = LOTTERIES[key]

    async with aiohttp.ClientSession() as session:
        if prov == "stoloto":
            last_err = None
            for _attempt in range(3):
                for ver in ("v34", "v35"):
                    url = f"https://www.stoloto.ru/p/api/mobile/api/{ver}/service/draws/archive?count=1&game={gid}"
                    data, err = await fetch_json(session, url)
                    if err or not data:
                        last_err = err
                        continue
                    draws = data.get("draws")
                    if not draws:
                        last_err = "Пустой список тиражей"
                        continue

                    d0 = draws[0]
                    draw_id = str(d0.get("drawNumber") or d0.get("number") or d0.get("id") or "")
                    nums = clean_nums(
                        d0.get("winningCombination")
                        or d0.get("winningNumbers")
                        or d0.get("numbers")
                        or []
                    )
                    if not nums:
                        last_err = f"Нет чисел в ответе: {str(d0)[:120]}"
                        continue

                    # Защита от кэша со старым тиражом (откат назад)
                    prev = get_last_draw(key)
                    if prev is not None and draw_id.isdigit() and int(draw_id) < prev:
                        logging.warning(f"{key}: API вернул старый тираж {draw_id} < {prev}. Пробую HTML-парсинг.")
                        # Если это Топ-3, пробуем HTML-парсинг
                        if gid == "top3":
                            sig_h, text_h, err_h = await get_stoloto_html_result(session, "top3")
                            if text_h:
                                set_last_draw(key, draw_id)  # Обновляем последний тираж
                                return sig_h, text_h, None
                        last_err = f"Кэш вернул старый тираж {draw_id}"
                        continue

                    if draw_id.isdigit():
                        set_last_draw(key, draw_id)

                    sig, text = build_result(key, draw_id, nums)
                    return sig, text, None

                await asyncio.sleep(1)

            return None, None, last_err or "Не удалось получить данные"

        # Национальная лотерея (через страницу архива и __NEXT_DATA__)
        if archive_url:
            hdrs = dict(HEADERS)
            hdrs["Referer"] = "https://nloto.ru/"
            hdrs["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            try:
                async with session.get(archive_url, headers=hdrs, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status == 200:
                        html = await r.text()
                        soup = BeautifulSoup(html, "html.parser")
                        nd = soup.find("script", id="__NEXT_DATA__")
                        if nd and nd.string:
                            did, nums = find_in_json(json.loads(nd.string))
                            if nums:
                                sig, text = build_result(key, did, nums)
                                return sig, text, None
            except Exception as e:
                return None, None, str(e)

        return None, None, f"Нет данных для {name}"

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
        "👋 <b>Бот результатов лотерей</b>\n\n"
        "Отправьте в нужной ветке команду:\n"
        "<code>!кено</code>, <code>!топ</code>, <code>!рапидо</code>, "
        "<code>!фортуна</code>, <code>!трилогия</code>, <code>!большая8</code>, "
        "<code>!супер8</code>, <code>!турнир</code>, <code>!цветные</code>\n\n"
        "Проверка вручную: <code>!итог</code>",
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
            sig, res_text, err = await get_result(key)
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
            await message.reply("⚠️ Сначала привяжите лотерею, например <code>!кено</code>", parse_mode="HTML")
            return
        msg = await message.reply("⏳ Загружаю...")
        sig, res_text, err = await get_result(key)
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
                sig, res_text, err = await get_result(key)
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
