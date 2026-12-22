import asyncio
import hashlib
import json
import logging
import os
import re
import random
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from aiogram import Bot
from aiogram.types import Message

# ================== НАСТРОЙКИ ==================
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except Exception:
    DATA_DIR = "."
NLO_DATA_FILE = os.path.join(DATA_DIR, "nlo_data.json")

API_URL = "https://nloto.ru/api/v2/products/110052/draws/history"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Referer": "https://nloto.ru/",
}

LAST_ERROR = "—"

# ================== ХРАНИЛИЩЕ ==================
def _load() -> dict:
    if not os.path.exists(NLO_DATA_FILE):
        return {"archive": {}, "last_sig": {}, "bindings": {}}
    try:
        with open(NLO_DATA_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
            d.setdefault("archive", {})
            d.setdefault("last_sig", {})
            d.setdefault("bindings", {})
            return d
    except Exception:
        return {"archive": {}, "last_sig": {}, "bindings": {}}

def _save(d: dict) -> None:
    tmp = NLO_DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, NLO_DATA_FILE)

def merge_archive(found: List[Tuple[str, int]]) -> None:
    d = _load()
    arch = d["archive"]
    for draw_id, s in found:
        arch[str(draw_id)] = int(s)
    # Храним до 300 последних тиражей
    items = sorted(arch.items(), key=lambda kv: int(kv[0]), reverse=True)[:300]
    d["archive"] = {k: v for k, v in items}
    _save(d)

def get_archive_sorted() -> List[Tuple[str, int]]:
    d = _load()
    items = sorted(d["archive"].items(), key=lambda kv: int(kv[0]), reverse=True)
    return [(k, int(v)) for k, v in items]

def _pkey(chat_id: int, thread_id: Optional[int]) -> str:
    return f"{chat_id}:{thread_id or 0}"

def set_bind(chat_id: int, thread_id: Optional[int], val: str) -> None:
    d = _load()
    d["bindings"][_pkey(chat_id, thread_id)] = val
    _save(d)

def get_bind(chat_id: int, thread_id: Optional[int]) -> Optional[str]:
    return _load()["bindings"].get(_pkey(chat_id, thread_id))

def has_bind(chat_id: int, thread_id: Optional[int]) -> bool:
    return get_bind(chat_id, thread_id) is not None

def del_bind(chat_id: int, thread_id: Optional[int]) -> bool:
    d = _load()
    k = _pkey(chat_id, thread_id)
    if k in d["bindings"]:
        del d["bindings"][k]
        _save(d)
        return True
    return False

def get_places() -> List[Tuple[int, int]]:
    res = []
    for pk, val in _load()["bindings"].items():
        if val == "fortune":
            try:
                c, t = pk.split(":")
                res.append((int(c), int(t)))
            except Exception:
                pass
    return res

def get_sig() -> Optional[str]:
    return _load()["last_sig"].get("fortune")

def set_sig(sig: str) -> None:
    d = _load()
    d["last_sig"]["fortune"] = sig
    _save(d)

# ================== ПАРСИНГ API ==================
def extract_draw_sum(draw: dict) -> Optional[int]:
    """Извлекает сумму: сначала из complexGames (GUESS_SUM), затем из combination.main."""
    cg = draw.get("complexGames")
    if isinstance(cg, list):
        for item in cg:
            if isinstance(item, dict) and item.get("type") == "GUESS_SUM":
                val = item.get("sum")
                if isinstance(val, (int, float)) and 6 <= int(val) <= 36:
                    return int(val)

    comb = draw.get("combination")
    if isinstance(comb, dict):
        main = comb.get("main")
        if isinstance(main, list) and len(main) >= 3:
            nums = [int(x) for x in main if str(x).strip().isdigit()]
            if nums:
                total = sum(nums)
                if 6 <= total <= 36:
                    return total
    return None

def parse_api_response(data: Any) -> List[Tuple[str, int]]:
    draws = []
    if isinstance(data, list):
        draws = data
    elif isinstance(data, dict):
        for key in ("content", "items", "draws", "data", "result"):
            if key in data and isinstance(data[key], list):
                draws = data[key]
                break

    result: List[Tuple[str, int]] = []
    for draw in draws:
        if not isinstance(draw, dict):
            continue

        draw_num = None
        for k in ("drawNum", "number", "drawNumber", "edition", "drawId"):
            if k in draw and str(draw[k]).strip().isdigit():
                draw_num = str(draw[k]).strip().lstrip("0") or "0"
                break

        if not draw_num:
            continue

        total = extract_draw_sum(draw)
        if total is not None:
            result.append((draw_num, total))

    return result

async def fetch_fortune_draws(limit: int = 50) -> List[Tuple[str, int]]:
    global LAST_ERROR
    size = max(1, min(200, int(limit)))
    try:
        async with aiohttp.ClientSession() as session:
            params = {"page": 0, "size": size}
            async with session.get(
                API_URL,
                headers=HEADERS,
                params=params,
                timeout=aiohttp.ClientTimeout(total=20),
            ) as r:
                if r.status != 200:
                    LAST_ERROR = f"HTTP {r.status} от API"
                    logging.warning(LAST_ERROR)
                    return []
                data = await r.json()
    except Exception as e:
        LAST_ERROR = f"{type(e).__name__}: {e}"
        logging.warning(f"NLO API error: {e}")
        return []

    draws = parse_api_response(data)
    if draws:
        merge_archive(draws)
        LAST_ERROR = "—"
    else:
        LAST_ERROR = "API вернул данные, но тиражи не распознаны"
    return draws

# ================== 3 КОМБИНАЦИИ ПО 200 ТИРАЖАМ ==================
def generate_fortune_combos(archive: List[Tuple[str, int]]) -> str:
    if not archive:
        return "⚠️ Архив «Суммы Фортуны» пуст. Попробуйте позже."

    data = archive[:200]
    sums = [s for _, s in data]
    n = len(sums)
    freq = Counter(sums)

    # Взвешенная частота: свежие тиражи чуть важнее
    weighted = Counter()
    for idx, s in enumerate(sums):
        w = 1.35 if idx < 30 else (1.15 if idx < 80 else 1.0)
        weighted[s] += w

    # 1) Горячая / наиболее вероятная по весу
    hot = weighted.most_common(1)[0][0]

    # 2) Возврат: давно не выпадавшая сумма в реалистичном диапазоне
    last_seen = {}
    for idx, s in enumerate(sums):
        if s not in last_seen:
            last_seen[s] = idx

    cold_candidates = [
        s for s in range(10, 33)
        if s != hot and (s not in last_seen or last_seen[s] >= 10)
    ]
    if not cold_candidates:
        cold_candidates = [s for s in range(8, 35) if s != hot]

    cold = max(
        cold_candidates,
        key=lambda x: (last_seen.get(x, 999), -freq.get(x, 0))
    )

    # 3) Баланс: близко к среднему и с хорошей частотой, не равно hot/cold
    mean_val = sum(sums) / n if n else 21.0
    forbidden = {hot, cold}
    bal_candidates = [s for s in range(8, 35) if s not in forbidden]
    if not bal_candidates:
        bal_candidates = list(range(8, 35))

    balance = min(
        bal_candidates,
        key=lambda x: abs(x - mean_val) - freq.get(x, 0) * 0.2
    )

    return (
        f"🍀 Сумма Фортуны — 3 комбинации (анализ {n} тиражей):\n"
        f"1) Сумма {hot}\n"
        f"2) Сумма {cold}\n"
        f"3) Сумма {balance}"
    )

# ================== ОТПРАВКА ==================
async def _send(bot: Bot, chat_id: int, thread_id: Optional[int], text: str) -> None:
    kwargs = {"chat_id": chat_id, "text": text}
    if thread_id:
        kwargs["message_thread_id"] = thread_id
    await bot.send_message(**kwargs)

async def _send_long(bot: Bot, chat_id: int, thread_id: Optional[int], text: str) -> None:
    while len(text) > 3900:
        cut = text.rfind("\n", 0, 3900)
        if cut == -1:
            cut = 3900
        await _send(bot, chat_id, thread_id, text[:cut])
        text = text[cut:].lstrip("\n")
    await _send(bot, chat_id, thread_id, text)

async def send_latest_fortune(bot: Bot, chat_id: int, thread_id: Optional[int]) -> None:
    await fetch_fortune_draws(50)
    archive = get_archive_sorted()
    if not archive:
        await _send(
            bot, chat_id, thread_id,
            f"⚠️ Не удалось получить последний тираж Фортуны.\nПричина: {LAST_ERROR}"
        )
        return
    draw_id, s = archive[0]
    await _send(
        bot, chat_id, thread_id,
        f"🍀 Сумма Фортуны\nТираж: {draw_id}\nСумма {s}"
    )

# ================== ОБРАБОТКА КОМАНД ==================
async def handle_nlo_command(message: Message, bot: Bot, text_low: str) -> bool:
    chat_id = message.chat.id
    thread_id = message.message_thread_id if message.is_topic_message else None

    # !итогФ
    if text_low in ("!итогф", "!итогф ", "/итогф"):
        await send_latest_fortune(bot, chat_id, thread_id)
        return True

    # !архивФ [кол-во]
    if text_low.startswith("!архивф") or text_low.startswith("/архивф"):
        parts = text_low.split()
        limit = 20
        if len(parts) > 1 and parts[1].isdigit():
            limit = max(1, min(50, int(parts[1])))

        await fetch_fortune_draws(max(50, limit))
        archive = get_archive_sorted()
        if not archive:
            await _send(
                bot, chat_id, thread_id,
                f"⚠️ Не удалось получить архив Фортуны.\nПричина: {LAST_ERROR}"
            )
            return True

        lines = [f"🍀 Архив «Сумма Фортуны» ({min(limit, len(archive))} тиражей):"]
        for draw_id, s in archive[:limit]:
            lines.append(f"Тираж {draw_id}: Сумма {s}")
        await _send_long(bot, chat_id, thread_id, "\n".join(lines))
        return True

    # !комбаФ
    if text_low in ("!комбаф", "/комбаф", "!комбаф ", "!комбоф"):
        msg = await message.reply("🧠 Загружаю до 200 тиражей Фортуны и анализирую...")
        await fetch_fortune_draws(200)
        archive = get_archive_sorted()
        res = generate_fortune_combos(archive)
        await msg.edit_text(res)
        return True

    # Необязательная привязка автоотправки для Фортуны: !фортуна / !привязатьф
    if text_low in ("!фортуна", "!привязатьф", "/фортуна"):
        set_bind(chat_id, thread_id, "fortune")
        await message.reply("✅ Ветка/чат привязаны к «Сумме Фортуны» (автоотправка новых тиражей).")
        await send_latest_fortune(bot, chat_id, thread_id)
        return True

    if text_low in ("!отвязатьф", "/отвязатьф"):
        if del_bind(chat_id, thread_id):
            await message.reply("🗑 Привязка Фортуны удалена.")
        else:
            await message.reply("Привязки Фортуны не было.")
        return True

    return False

# ================== ФОНОВЫЙ ОПРОС ==================
async def poll_nlo_once(bot: Bot) -> None:
    places = get_places()
    if not places:
        return

    draws = await fetch_fortune_draws(50)
    archive = get_archive_sorted()
    if not archive:
        return

    draw_id, s = archive[0]
    sig = hashlib.sha256(f"{draw_id}:{s}".encode()).hexdigest()[:16]

    if get_sig() != sig:
        set_sig(sig)
        text = f"🍀 Сумма Фортуны\nТираж: {draw_id}\nСумма {s}"
        for cid, th in places:
            try:
                await _send(bot, cid, th or None, text)
            except Exception as e:
                logging.warning(f"NLO send {cid}:{th}: {e}")
