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
from bs4 import BeautifulSoup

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
    "fortune": {
        "name": "Фортуна", "emoji": "🍀", "provider": "nloto",
        "product_id": "104011",
        "archive_url": "https://nloto.ru/lottery/fortune/history",
    },
    "trilogy": {
        "name": "Трилогия", "emoji": "🔺", "provider": "nloto",
        "product_id": "104012",
        "archive_url": "https://nloto.ru/lottery/digital-trilogy/history",
    },
    "big8": {
        "name": "Большая 8", "emoji": "8️⃣", "provider": "nloto",
        "product_id": "104013",
        "archive_url": "https://nloto.ru/lottery/digital-8x20-big8/history",
    },
    "super8": {
        "name": "Супер 8", "emoji": "🎱", "provider": "nloto",
        "product_id": "104014",
        "archive_url": "https://nloto.ru/lottery/digital-8x20-super8-vgl2/history",
    },
    "turnir": {
        "name": "Турнир", "emoji": "🏆", "provider": "nloto",
        "product_id": "104015",
        "archive_url": "https://nloto.ru/lottery/turnir/history",
    },
    "colored": {
        "name": "Цветные шары", "emoji": "🎨", "provider": "nloto",
        "product_id": "104016",
        "archive_url": "https://nloto.ru/lottery/keno-colored_balls/history",
    },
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

# ================== РАЗБОР ЧИСЕЛ ==================
def clean_num_str(s: str) -> str:
    s = str(s).strip()
    if s.isdigit():
        return str(int(s))
    return s

def normalize_numbers(raw) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        out = []
        for item in raw:
            if isinstance(item, (int, str)):
                s = str(item).strip()
                if s.isdigit():
                    out.append(clean_num_str(s))
            elif isinstance(item, dict):
                for k in ("number", "ball", "value", "digit"):
                    if k in item:
                        out.append(clean_num_str(str(item[k])))
        return out
    if isinstance(raw, str):
        return [clean_num_str(x) for x in re.findall(r"\d+", raw.strip())]
    return []

def extract_draw_and_nums_from_json(data: dict) -> Tuple[Optional[str], List[str], Optional[str], dict]:
    if not isinstance(data, dict):
        return None, [], "Ответ не JSON-объект", {}

    draws = data.get("draws") or data.get("items") or data.get("content") or data.get("data")
    if isinstance(draws, dict):
        draws = draws.get("draws") or draws.get("items") or draws.get("content")
    if not draws or not isinstance(draws, list):
        return None, [], "Нет списка тиражей в JSON", {}

    draw = draws[0]
    if not isinstance(draw, dict):
        return None, [], "Элемент тиража не объект", {}

    draw_id = (
        draw.get("drawNumber")
        or draw.get("number")
        or draw.get("drawId")
        or draw.get("id")
    )

    nums_raw = (
        draw.get("winningNumbers")
        or draw.get("winningCombination")
        or draw.get("numbers")
        or draw.get("balls")
        or draw.get("combination")
        or []
    )
    nums = normalize_numbers(nums_raw)
    if not nums:
        return draw_id, [], "Тираж найден, но нет чисел", draw
    return str(draw_id) if draw_id is not None else None, nums, None, draw

def find_draws_in_json(obj) -> Tuple[Optional[str], List[str]]:
    best_draw_id = None
    best_nums: List[str] = []

    def walk(x):
        nonlocal best_draw_id, best_nums
        if isinstance(x, dict):
            draw_id = None
            for k in ("drawNumber", "drawNo", "number", "edition", "drawId"):
                if k in x and str(x[k]).isdigit():
                    draw_id = str(x[k])
                    break
            nums_raw = None
            for k in ("winningNumbers", "winningCombination", "numbers", "balls", "combination", "resultNumbers"):
                if k in x and isinstance(x[k], list) and len(x[k]) >= 1:
                    nums_raw = x[k]
                    break
            if nums_raw:
                nums = normalize_numbers(nums_raw)
                if len(nums) >= 3:
                    if not best_nums or len(nums) >= len(best_nums):
                        best_draw_id = draw_id
                        best_nums = nums
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for item in x:
                walk(item)

    walk(obj)
    return best_draw_id, best_nums

def parse_nloto_html(html: str) -> Tuple[Optional[str], List[str]]:
    soup = BeautifulSoup(html, "html.parser")

    nd = soup.find("script", id="__NEXT_DATA__")
    if nd and nd.string:
        try:
            payload = json.loads(nd.string)
            draw_id, nums = find_draws_in_json(payload)
            if nums:
                return draw_id, nums
        except Exception as e:
            logging.warning(f"__NEXT_DATA__ parse error: {e}")

    for sc in soup.find_all("script"):
        if sc.string and len(sc.string) > 100 and ("draw" in sc.string.lower() or "winning" in sc.string.lower()):
            try:
                payload = json.loads(sc.string)
                draw_id, nums = find_draws_in_json(payload)
                if nums:
                    return draw_id, nums
            except Exception:
                pass

    text = soup.get_text(" ", strip=True)
    draw_id = None
    m_draw = re.search(r"Тираж\s*№?\s*(\d{4,7})", text, re.IGNORECASE)
    if m_draw:
        draw_id = m_draw.group(1)

    nums: List[str] = []
    m_combo = re.search(
        r"(?:Выигрышная комбинация|Выпавшие числа|Первые выпавшие числа|Числа)[:\s]*([\d\s,;]+)",
        text,
        re.IGNORECASE,
    )
    if m_combo:
        nums = [clean_num_str(x) for x in re.findall(r"\d{1,2}", m_combo.group(1))[:20]]

    return draw_id, nums

# ================== ПОЛУЧЕНИЕ ДАННЫХ ==================
async def fetch_json(session: aiohttp.ClientSession, url: str, headers: dict) -> Tuple[Optional[dict], Optional[str]]:
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                body = await r.text()
                return None, f"HTTP {r.status}: {body[:140]}"
            return await r.json(), None
    except Exception as e:
        return None, f"Ошибка сети: {type(e).__name__}: {e}"

async def get_nloto_result(session: aiohttp.ClientSession, key: str, info: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    headers = dict(HEADERS)
    headers["Referer"] = "https://nloto.ru/"
    headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"

    archive_url = info.get("archive_url")
    if archive_url:
        try:
            async with session.get(archive_url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 200:
                    html = await r.text()
                    draw_id, nums = parse_nloto_html(html)
                    if nums:
                        return build_result(key, info, draw_id, nums)
        except Exception as e:
            logging.warning(f"HTML fetch error {archive_url}: {e}")

    return None, None, f"Не удалось получить данные для {info['name']} ({archive_url})"

async def get_stoloto_result(session: aiohttp.ClientSession, key: str, info: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={info['game_id']}"
    headers = dict(HEADERS)
    headers["Gosloto-Partner"] = "bXMjXFRXZ3coWXh6R3s1NTdUX3dnWlBMLUxmdg"

    data, err = await fetch_json(session, url, headers)
    if err:
        return None, None, err

    draw_id, nums, parse_err, draw_obj = extract_draw_and_nums_from_json(data)
    if not nums:
        return None, None, parse_err

    return build_result(key, info, draw_id, nums, draw_obj)

def extract_keno_label(draw_obj: Optional[dict], main20: List[str]) -> str:
    # 1. Поиск готовой строки с "столбец" и "чёт" в ответе API
    found = []
    def walk(x):
        if isinstance(x, dict):
            for v in x.values():
                if isinstance(v, str) and "столбец" in v.lower() and ("чёт" in v.lower()):
                    found.append(v.strip())
                walk(v)
        elif isinstance(x, list):
            for item in x:
                walk(item)
    if draw_obj:
        walk(draw_obj)
    if found:
        return found[0]

    ints = [int(n) for n in main20 if str(n).isdigit()]

    # 2. Больше чётных / нечётных
    odd = sum(1 for n in ints if n % 2 == 1)
    even = len(ints) - odd
    if odd > even:
        parity = "Больше нечётных"
    elif even > odd:
        parity = "Больше чётных"
    else:
        parity = "Поровну"

    # 3. Номер столбца (1..10) по последней цифре чисел
    col_val = None
    if ints:
        counts = {i: 0 for i in range(1, 11)}
        for n in ints:
            c = n % 10
            if c == 0:
                c = 10
            counts[c] += 1
        max_hits = max(counts.values())
        best = [k for k, v in counts.items() if v == max_hits]
        col_val = 10 if 10 in best else best[0]

    if col_val:
        return f"{parity} · Столбец {col_val}"
    return parity

def build_result(
    key: str,
    info: dict,
    draw_id: Optional[str],
    nums: List[str],
    draw_obj: Optional[dict] = None
) -> Tuple[str, str, None]:
    draw_str = f"№{draw_id}" if draw_id else "—"
    game_id = info.get("game_id")

    if game_id == "top3":
        combo = " - ".join(nums[:3])
        text = (
            f"{info['emoji']} <b>{info['name']}</b>\n"
            f"Тираж: <b>{draw_str}</b>\n"
            f"<code>{combo}</code>"
        )

    elif game_id == "keno2":
        # Берём 20 основных чисел (без Тура 1)
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        row1 = " ".join(main20[:10])
        row2 = " ".join(main20[10:20])
        label = extract_keno_label(draw_obj, main20)

        text = (
            f"{info['emoji']} <b>{info['name']}</b>\n"
            f"Тираж: <b>{draw_str}</b>\n"
            f"{label}\n"
            f"<code>{row1}</code>\n"
            f"<code>{row2}</code>"
        )

    else:
        combo = " - ".join(nums) if len(nums) <= 3 else " ".join(nums)
        text = (
            f"{info['emoji']} <b>{info['name']}</b>\n"
            f"Тираж: <b>{draw_str}</b>\n"
            f"<code>{combo}</code>"
        )

    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    return sig, text, None

async def get_result(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    info = LOTTERIES[key]
    async with aiohttp.ClientSession() as session:
        if info["provider"] == "stoloto":
            return await get_stoloto_result(session, key, info)
        return await get_nloto_result(session, key, info)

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
