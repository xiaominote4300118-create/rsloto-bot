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
    """Извлекает все тиражи (номер_int, номер_str, числа) из JSON."""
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
        text = f"{emoji} {name}\nТираж: {did}\n{combo}"
    else:
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        row1 = " ".join(main20[:10])
        row2 = " ".join(main20[10:20])
        label = calc_keno_label(main20)
        text = f"{emoji} {name}\nТираж: {did}\n{label}\n{row1}\n{row2}"

    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    return sig, text

# ================== ЗАПРОСЫ ==================
async def fetch_json(session: aiohttp.ClientSession, url: str) -> Optional[dict]:
    try:
        sep = "&" if "?" in url else "?"
        url_nc = f"{url}{sep}_={int(time.time() * 1000)}_{random.randint(1, 9999)}"
        async with session.get(url_nc, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 200:
                return await r.json()
    except Exception as e:
        logging.warning(f"JSON fetch error {url}: {e}")
    return None

async def fetch_text(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    try:
        sep = "&" if "?" in url else "?"
        url_nc = f"{url}{sep}_={int(time.time() * 1000)}_{random.randint(1, 9999)}"
        async with session.get(url_nc, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status == 200:
                return await r.text()
    except Exception as e:
        logging.warning(f"TEXT fetch error {url}: {e}")
    return None

def parse_html_json_draws(html: str) -> List[Tuple[int, str, List[str]]]:
    """Ищет встроенный JSON с тиражами в HTML-странице архива."""
    found = []
    soup = BeautifulSoup(html, "html.parser")

    # 1) Пробуем распарсить script-теги как JSON
    for sc in soup.find_all("script"):
        if not sc.string or len(sc.string) < 100:
            continue
        txt = sc.string.strip()
        if txt.startswith("{") or txt.startswith("["):
            try:
                obj = json.loads(txt)
                found.extend(extract_all_draws(obj))
            except Exception:
                pass

    # 2) Regex-поиск пар "number" + "winningCombination" в скриптах
    if not found:
        all_txt = html
        for m in re.finditer(r'"(?:number|drawNumber)"\s*:\s*"?(\d{5,7})"?', all_txt):
            did = m.group(1)
            window = all_txt[m.start(): m.start() + 2000]
            cm = re.search(r'"winningCombination"\s*:\s*\[([^\]]+)\]', window)
            if cm:
                nums = clean_nums(cm.group(1))
                if len(nums) >= 3:
                    found.append((int(did), did, nums))
    return found

async def get_stoloto_result(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    name, emoji, gid = LOTTERIES[key]
    last_known = get_last_draw(key)
    candidates: List[Tuple[int, str, List[str]]] = []

    async with aiohttp.ClientSession() as session:
        # 1) API v34 и v35, count=10 и count=1
        for ver in ("v34", "v35"):
            for count in (10, 5, 1):
                url = f"https://www.stoloto.ru/p/api/mobile/api/{ver}/service/draws/archive?count={count}&game={gid}"
                data = await fetch_json(session, url)
                if data:
                    candidates.extend(extract_all_draws(data))
                await asyncio.sleep(0.2)

        # 2) Резерв: HTML-страница архива + встроенный JSON
        html_url = f"https://www.stoloto.ru/{gid}/archive"
        html = await fetch_text(session, html_url)
        if html:
            candidates.extend(parse_html_json_draws(html))

    if not candidates:
        return None, None, "Нет данных от Столото"

    # Выбираем тираж с максимальным номером
    best = max(candidates, key=lambda x: x[0])
    draw_num, draw_id_str, nums = best

    # Защита от отката на старый кэш
    if last_known is not None and draw_num < last_known:
        return None, None, f"Кэш вернул старый тираж {draw_id_str} (ожидался >= {last_known})"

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
        "Ручная проверка: !итог\n"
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
            sig, res_text, err = await get_stoloto_result(key)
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
        sig, res_text, err = await get_stoloto_result(key)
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
