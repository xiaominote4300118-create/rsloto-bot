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
    # Столото
    "keno": {"name": "Кено", "emoji": "🎲", "provider": "stoloto", "game_id": "keno2"},
    "top3": {"name": "Топ-3", "emoji": "🎲", "provider": "stoloto", "game_id": "top3"},
    "rapido": {"name": "Рапидо", "emoji": "⚡", "provider": "stoloto", "game_id": "rapido"},
    # Национальная лотерея (slug пробуем первым, числовой id — как резерв)
    "fortune": {"name": "Фортуна", "emoji": "🍀", "provider": "nloto", "slug": "fortune", "product_id": "104011"},
    "trilogy": {"name": "Трилогия", "emoji": "🔺", "provider": "nloto", "slug": "digital-trilogy", "product_id": "104012"},
    "big8": {"name": "Большая 8", "emoji": "8️⃣", "provider": "nloto", "slug": "digital-8x20-big8", "product_id": "104013"},
    "super8": {"name": "Супер 8", "emoji": "🎱", "provider": "nloto", "slug": "digital-8x20-super8-vgl2", "product_id": "104014"},
    "turnir": {"name": "Турнир", "emoji": "🏆", "provider": "nloto", "slug": "turnir", "product_id": "104015"},
    "colored": {"name": "Цветные шары", "emoji": "🎨", "provider": "nloto", "slug": "keno-colored_balls", "product_id": "104016"},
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
def normalize_numbers(raw) -> List[str]:
    """Превращает ответ API в список чисел-строк."""
    if not raw:
        return []
    if isinstance(raw, list):
        out = []
        for item in raw:
            if isinstance(item, (int, str)):
                s = str(item).strip()
                if s.isdigit():
                    out.append(s)
            elif isinstance(item, dict):
                for k in ("number", "ball", "value", "digit"):
                    if k in item:
                        out.append(str(item[k]))
        return out
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        # Если строка вида "7,7,5,7..." или "7 7 5"
        parts = re.findall(r"\d+", s)
        return parts
    return []

def extract_draw_and_nums(data: dict, provider: str) -> Tuple[Optional[str], List[str], Optional[str]]:
    """Достаёт номер тиража и список чисел из ответа API."""
    if not isinstance(data, dict):
        return None, [], f"Ответ не JSON-объект: {str(data)[:150]}"

    draws = data.get("draws") or data.get("items") or data.get("content") or data.get("data")
    if isinstance(draws, dict):
        draws = draws.get("draws") or draws.get("items") or draws.get("content")
    if not draws or not isinstance(draws, list):
        return None, [], f"Нет списка тиражей в ответе: {str(data)[:180]}"

    draw = draws[0]
    if not isinstance(draw, dict):
        return None, [], f"Элемент тиража не объект: {str(draw)[:150]}"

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
        or draw.get("result")
        or []
    )
    nums = normalize_numbers(nums_raw)
    if not nums:
        return draw_id, [], f"Тираж найден, но нет чисел: {str(draw)[:200]}"
    return str(draw_id) if draw_id is not None else None, nums, None

# ================== ПОЛУЧЕНИЕ ДАННЫХ ==================
async def fetch_json(session: aiohttp.ClientSession, url: str, headers: dict) -> Tuple[Optional[dict], Optional[str]]:
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                body = await r.text()
                return None, f"HTTP {r.status}: {body[:160]}"
            return await r.json(), None
    except Exception as e:
        return None, f"Ошибка сети: {type(e).__name__}: {e}"

async def resolve_nloto_product_id(session: aiohttp.ClientSession, info: dict) -> List[str]:
    """Возвращает список кандидатов ID/slug для nloto."""
    candidates = []
    if info.get("slug"):
        candidates.append(info["slug"])
    if info.get("product_id"):
        candidates.append(info["product_id"])

    # Пробуем получить каталог продуктов nloto и найти по slug/названию
    headers = dict(HEADERS)
    headers["Referer"] = "https://nloto.ru/"
    for cat_url in (
        "https://nloto.ru/api/v2/products?size=200",
        "https://nloto.ru/api/v2/products",
        "https://nloto.ru/api/v2/catalog/products?size=200",
    ):
        data, _ = await fetch_json(session, cat_url, headers)
        if not data:
            continue
        items = []
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            for k in ("content", "items", "products", "data", "result"):
                if isinstance(data.get(k), list):
                    items = data[k]
                    break
        for item in items:
            if not isinstance(item, dict):
                continue
            item_id = str(item.get("id") or item.get("productId") or item.get("code") or "")
            item_slug = str(item.get("slug") or item.get("url") or item.get("alias") or "")
            item_name = str(item.get("name") or item.get("title") or "").lower()
            target_slug = (info.get("slug") or "").lower()
            target_name = info["name"].lower()
            if (target_slug and (target_slug in item_slug.lower() or target_slug == item_id.lower())) or (
                target_name and target_name in item_name
            ):
                if item_id and item_id not in candidates:
                    candidates.append(item_id)
                if item_slug and item_slug not in candidates:
                    candidates.append(item_slug)
        if candidates:
            break
    return candidates

async def get_nloto_result(session: aiohttp.ClientSession, key: str, info: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    headers = dict(HEADERS)
    headers["Referer"] = "https://nloto.ru/"

    candidates = await resolve_nloto_product_id(session, info)
    last_err = None

    for cand in candidates:
        for url in (
            f"https://nloto.ru/api/v2/products/{cand}/draws/history?page=0&size=1",
            f"https://nloto.ru/api/v2/products/{cand}/draws?page=0&size=1",
        ):
            data, err = await fetch_json(session, url, headers)
            if err:
                last_err = err
                continue
            draw_id, nums, parse_err = extract_draw_and_nums(data, "nloto")
            if nums:
                return build_result(key, info, draw_id, nums)
            last_err = parse_err

    return None, None, last_err or f"Не найдено для {info['name']}"

async def get_stoloto_result(session: aiohttp.ClientSession, key: str, info: dict) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={info['game_id']}"
    headers = dict(HEADERS)
    headers["Gosloto-Partner"] = "bXMjXFRXZ3coWXh6R3s1NTdUX3dnWlBMLUxmdg"

    data, err = await fetch_json(session, url, headers)
    if err:
        return None, None, err

    draw_id, nums, parse_err = extract_draw_and_nums(data, "stoloto")
    if not nums:
        return None, None, parse_err

    # Топ-3: берём первые 3 цифры (основная комбинация)
    if info["game_id"] == "top3":
        nums = nums[:3]

    return build_result(key, info, draw_id, nums)

def build_result(key: str, info: dict, draw_id: Optional[str], nums: List[str]) -> Tuple[str, str, None]:
    draw_str = f"№{draw_id}" if draw_id else "—"

    if info.get("game_id") == "top3" and len(nums) >= 3:
        # Топ-3: три цифры через дефис
        combo = f"{nums[0]} - {nums[1]} - {nums[2]}"
    elif info.get("game_id") == "keno2":
        # Кено: столбец, по 1 числу в строке
        combo = "\n".join(nums)
    elif len(nums) <= 3:
        combo = " - ".join(nums)
    else:
        combo = ", ".join(nums)

    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    text = (
        f"{info['emoji']} <b>{info['name']}</b>\n"
        f"Тираж: <b>{draw_str}</b>\n"
        f"<code>{combo}</code>"
    )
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
