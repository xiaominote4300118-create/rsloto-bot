import asyncio
import hashlib
import json
import logging
import os
import random
import re
from collections import Counter
from typing import Any, List, Optional, Tuple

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

KENO_PAGES = (
    "https://www.stoloto.ru/keno/archive",
    "https://www.stoloto.ru/keno2/archive",
)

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

# ================== ОФИЦИАЛЬНЫЕ ПАРАМЕТРЫ КЕНО ==================
def normalize_parity(val: Any) -> Optional[str]:
    if val is None or isinstance(val, bool):
        return None
    s = str(val).strip().lower()
    if not s:
        return None
    if "нечёт" in s or "нечет" in s or "odd" in s:
        return "Больше нечётных"
    if "чёт" in s or "чет" in s or "even" in s:
        return "Больше чётных"
    if "поровну" in s or "equal" in s:
        return "Поровну"
    return None

def parse_column(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if 1 <= val <= 10 else None
    s = str(val).strip()
    if s.isdigit():
        iv = int(s)
        return iv if 1 <= iv <= 10 else None
    m = re.search(r"Столбец\s*:?\s*(\d{1,2})", s, re.IGNORECASE)
    if m:
        iv = int(m.group(1))
        return iv if 1 <= iv <= 10 else None
    return None

def extract_col_par_from_obj(obj: Any) -> Tuple[Optional[int], Optional[str]]:
    col: Optional[int] = None
    parity: Optional[str] = None

    def walk(x: Any) -> None:
        nonlocal col, parity
        if col is not None and parity is not None:
            return
        if isinstance(x, dict):
            for k, v in x.items():
                kl = str(k).lower()
                if col is None:
                    if any(w in kl for w in ("column", "col", "stolb", "stolbec", "bar", "line")):
                        c = parse_column(v)
                        if c:
                            col = c
                if parity is None:
                    if any(w in kl for w in ("parity", "even", "odd", "chet", "чёт", "чет")):
                        p = normalize_parity(v)
                        if p:
                            parity = p
                if isinstance(v, str):
                    if col is None:
                        c = parse_column(v)
                        if c:
                            col = c
                    if parity is None:
                        p = normalize_parity(v)
                        if p:
                            parity = p
                walk(v)
        elif isinstance(x, list):
            for it in x:
                walk(it)

    walk(obj)
    return col, parity

def find_draw_dict_in_json(obj: Any, draw_id: str) -> Optional[dict]:
    found = None

    def walk(x: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if isinstance(x, dict):
            for k in ("number", "drawNumber", "drawId", "id"):
                if k in x and str(x[k]) == str(draw_id):
                    found = x
                    return
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for it in x:
                walk(it)

    walk(obj)
    return found

def extract_from_raw_window(raw: str, draw_id: str) -> Tuple[Optional[int], Optional[str]]:
    idx = raw.find(str(draw_id))
    if idx < 0:
        return None, None
    window = raw[max(0, idx - 1500): idx + 3500]
    col = None
    parity = None

    for pat in (
        r'"[^"]*(?:column|col|stolb|stolbec)[^"]*"\s*:\s*"?(\d{1,2})"?',
        r'Столбец\s*:?\s*(\d{1,2})',
    ):
        m = re.search(pat, window, re.IGNORECASE)
        if m:
            iv = int(m.group(1))
            if 1 <= iv <= 10:
                col = iv
                break

    for pat in (
        r'"[^"]*(?:parity|even|odd|chet)[^"]*"\s*:\s*"([^"]+)"',
        r'Больше\s+неч[её]тных',
        r'Больше\s+ч[её]тных',
    ):
        m = re.search(pat, window, re.IGNORECASE)
        if m:
            if m.lastindex:
                parity = normalize_parity(m.group(1))
            else:
                parity = normalize_parity(m.group(0))
            if parity:
                break

    return col, parity

def extract_from_scripts(html: str, draw_id: str) -> Tuple[Optional[int], Optional[str]]:
    soup = BeautifulSoup(html, "html.parser")
    for sc in soup.find_all("script"):
        txt = sc.string
        if not txt or len(txt) < 30:
            continue
        txt_strip = txt.strip()
        if txt_strip.startswith("{") or txt_strip.startswith("["):
            try:
                obj = json.loads(txt_strip)
                d = find_draw_dict_in_json(obj, draw_id)
                if d:
                    c, p = extract_col_par_from_obj(d)
                    if c or p:
                        return c, p
                c, p = extract_col_par_from_obj(obj)
                if c or p:
                    return c, p
            except Exception:
                pass
        c, p = extract_from_raw_window(txt, draw_id)
        if c or p:
            return c, p
    return None, None

async def fetch_official_keno_params(
    session: aiohttp.ClientSession,
    draw_id: str,
    draw_obj: Optional[dict] = None,
) -> Tuple[Optional[int], Optional[str]]:
    col, parity = (None, None)
    if draw_obj:
        col, parity = extract_col_par_from_obj(draw_obj)
    if col is not None and parity is not None:
        return col, parity

    for url in KENO_PAGES:
        try:
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status != 200:
                    continue
                html = await r.text()
                c2, p2 = extract_from_scripts(html, draw_id)
                if col is None and c2 is not None:
                    col = c2
                if parity is None and p2 is not None:
                    parity = p2
                if col is None or parity is None:
                    c3, p3 = extract_from_raw_window(html, draw_id)
                    if col is None and c3 is not None:
                        col = c3
                    if parity is None and p3 is not None:
                        parity = p3
                if col is not None and parity is not None:
                    return col, parity
        except Exception as e:
            logging.warning(f"Keno archive fetch error {url}: {e}")
    return col, parity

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

def build_result(
    key: str,
    draw_id: str,
    nums: List[str],
    col: Optional[int] = None,
    parity: Optional[str] = None,
) -> Tuple[str, str]:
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

        if parity and col:
            label = f"{parity} · Столбец {col}"
        elif col:
            label = f"Столбец {col}"
        elif parity:
            label = parity
        else:
            label = "Столбец: —"

        text = f"{emoji} {name}\nТираж: {did}\n{label}\n{row1}\n{row2}"

    sig = hashlib.sha256(
        f"{key}:{draw_id}:{','.join(nums)}:{col}:{parity or ''}".encode()
    ).hexdigest()[:16]
    return sig, text

# ================== ЗАПРОС ОДНОГО ТИРАЖА ==================
async def fetch_draw(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    name, emoji, gid = LOTTERIES[key]
    url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={gid}"

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status != 200:
                    return None, None, f"HTTP {r.status}"
                data = await r.json()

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

            col = None
            parity = None
            if key == "keno":
                col, parity = await fetch_official_keno_params(session, draw_id, draw)

            set_last_draw(key, draw_id)
            sig, text = build_result(key, draw_id, nums, col, parity)
            return sig, text, None
    except Exception as e:
        return None, None, f"{type(e).__name__}: {e}"

# ================== АРХИВ ==================
async def fetch_archive(key: str, count: int = 20) -> List[Tuple[str, List[str]]]:
    name, emoji, gid = LOTTERIES[key]
    count = max(1, min(count, 50))
    url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count={count}&game={gid}"
    result: List[Tuple[str, List[str]]] = []

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=20)) as r:
                if r.status != 200:
                    logging.warning(f"Archive HTTP {r.status} for {key}")
                    return result
                data = await r.json()
    except Exception as e:
        logging.warning(f"Archive fetch error {key}: {e}")
        return result

    draws = data.get("draws") if isinstance(data, dict) else None
    if not draws or not isinstance(draws, list):
        return result

    for draw in draws:
        if not isinstance(draw, dict):
            continue
        draw_id = str(draw.get("drawNumber") or draw.get("number") or draw.get("id") or "")
        nums = clean_nums(
            draw.get("winningCombination")
            or draw.get("winningNumbers")
            or draw.get("numbers")
            or []
        )
        if draw_id.isdigit() and nums:
            result.append((draw_id, nums))
    return result

def format_archive(key: str, draws: List[Tuple[str, List[str]]]) -> str:
    name, emoji, gid = LOTTERIES[key]
    lines = [f"{emoji} {name} — архив ({len(draws)} тиражей):"]
    for draw_id, nums in draws:
        if gid == "top3":
            combo = " - ".join(nums[:3])
            lines.append(f"№{draw_id}: {combo}")
        else:
            main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
            main20_sorted = sorted(main20, key=lambda x: int(x))
            main20_fmt = [f"{int(x):02d}" for x in main20_sorted]
            lines.append(f"№{draw_id}: " + " ".join(main20_fmt))
    return "\n".join(lines)

# ================== УМНАЯ ГЕНЕРАЦИЯ КОМБИНАЦИЙ ==================
def _keno_stats(draws: List[Tuple[str, List[str]]], need: int = 50):
    """
    Считает частоту, давность и столбцы по архиву Кено.
    Возвращает (freq, last_seen_age, col_counts, total_draws).
    """
    freq = {i: 0 for i in range(1, 81)}
    last_seen = {i: 9999 for i in range(1, 81)}
    col_freq = {c: Counter() for c in range(1, 11)}

    checked = 0
    for draw_idx, (_, nums) in enumerate(draws[:need]):
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        ints = [int(x) for x in main20 if str(x).isdigit() and 1 <= int(x) <= 80]
        checked += 1
        for n in ints:
            freq[n] += 1
            if last_seen[n] == 9999:
                last_seen[n] = draw_idx  # чем меньше, тем свежее
            c = n % 10
            if c == 0:
                c = 10
            col_freq[c][n] += 1
    return freq, last_seen, col_freq, checked

def generate_smart_keno_combos(draws: List[Tuple[str, List[str]]]) -> str:
    """
    Строит 3 комбинации Кено (по 10 чисел) на основе анализа архива:
      1) Горячая сбалансированная
      2) Холодный возврат
      3) По столбцам (1..10)
    """
    if not draws:
        return "⚠️ Архив Кено пуст, не могу проанализировать."

    freq, last_seen, col_freq, checked = _keno_stats(draws, need=50)
    name, emoji, _ = LOTTERIES["keno"]

    def pick_balanced(pool: List[int], need_count: int = 10) -> List[int]:
        """Выбирает из пула с балансом чёт/нечет и по десяткам, не больше 2 из десятка."""
        chosen: List[int] = []
        even_needed = need_count // 2
        odd_needed = need_count - even_needed
        decade_counts = Counter()

        # Сначала добираем по полу
        for n in pool:
            if len(chosen) >= need_count:
                break
            decade = (n - 1) // 10
            if decade_counts[decade] >= 2:
                continue
            is_odd = n % 2 == 1
            if is_odd and odd_needed > 0:
                chosen.append(n)
                odd_needed -= 1
                decade_counts[decade] += 1
            elif not is_odd and even_needed > 0:
                chosen.append(n)
                even_needed -= 1
                decade_counts[decade] += 1
        # Добираем остальное из пула
        for n in pool:
            if len(chosen) >= need_count:
                break
            if n not in chosen:
                chosen.append(n)
        return sorted(chosen)

    # 1) Горячая: по частоте (топ), с небольшим бонусом за недавние
    hot_pool = sorted(
        range(1, 81),
        key=lambda n: (freq[n], -last_seen[n]),
        reverse=True
    )
    combo_hot = pick_balanced(hot_pool[:35], 10)

    # 2) Холодная/возврат: давно не выпадали и средняя частота
    cold_pool = sorted(
        range(1, 81),
        key=lambda n: (last_seen[n], -freq[n]),
        reverse=True
    )
    combo_cold = pick_balanced(cold_pool[:35], 10)

    # 3) По столбцам: берём по одному самому частому числу из каждого столбца 1..10
    combo_cols: List[int] = []
    for c in range(1, 11):
        candidates = list(col_freq[c].items())
        if candidates:
            best_n = max(candidates, key=lambda kv: (kv[1], -last_seen[kv[0]]))[0]
            combo_cols.append(best_n)
    if len(combo_cols) < 10:
        # добираем из hot_pool
        for n in hot_pool:
            if n not in combo_cols:
                combo_cols.append(n)
            if len(combo_cols) >= 10:
                break
    combo_cols = sorted(combo_cols[:10])

    def fmt(combo: List[int]) -> str:
        return " ".join(f"{int(x):02d}" for x in sorted(combo))

    lines = [
        f"{emoji} {name} — 3 комбинации по анализу {checked} тиражей:",
        f"1) Горячая: {fmt(combo_hot)}",
        f"2) Возврат: {fmt(combo_cold)}",
        f"3) Столбцы: {fmt(combo_cols)}",
    ]
    return "\n".join(lines)

def generate_smart_top3_combos(draws: List[Tuple[str, List[str]]]) -> str:
    """
    Строит 3 комбинации Топ-3 на основе позиционной частоты и давности.
    """
    if not draws:
        return "⚠️ Архив Топ-3 пуст, не могу проанализировать."

    pos_freq = [Counter() for _ in range(3)]
    pos_last = [{d: 9999 for d in range(10)} for _ in range(3)]

    checked = 0
    for draw_idx, (_, nums) in enumerate(draws[:50]):
        digits = [int(x) for x in nums[:3] if str(x).isdigit() and 0 <= int(x) <= 9]
        if len(digits) < 3:
            continue
        checked += 1
        for p in range(3):
            d = digits[p]
            pos_freq[p][d] += 1
            if pos_last[p][d] == 9999:
                pos_last[p][d] = draw_idx

    name, emoji, _ = LOTTERIES["top3"]

    hot_combo = []
    cold_combo = []
    for p in range(3):
        # горячая цифра на позиции
        hot_d = max(range(10), key=lambda d: (pos_freq[p][d], -pos_last[p][d]))
        # холодная цифра (давно не была / редко)
        cold_d = max(range(10), key=lambda d: (pos_last[p][d], -pos_freq[p][d]))
        hot_combo.append(hot_d)
        cold_combo.append(cold_d)

    # Балансная комбинация: сумма близка к 13-14, чередование чёт/нечет, берём из топ-3 частых на позицию
    best_balanced = None
    best_score = -10**9
    top_candidates_per_pos = []
    for p in range(3):
        cands = sorted(range(10), key=lambda d: pos_freq[p][d], reverse=True)[:5]
        top_candidates_per_pos.append(cands)

    for d1 in top_candidates_per_pos[0]:
        for d2 in top_candidates_per_pos[1]:
            for d3 in top_candidates_per_pos[2]:
                s = d1 + d2 + d3
                score = 0
                score -= abs(s - 13.5)  # сумма ближе к 13-14
                # баланс чёт/нечет: 1-2 нечётных
                odd_cnt = sum(1 for x in (d1, d2, d3) if x % 2 == 1)
                if odd_cnt in (1, 2):
                    score += 2
                # уникальность цифр приветствуется
                if len({d1, d2, d3}) == 3:
                    score += 1
                # добавляем частотный вес
                score += (pos_freq[0][d1] + pos_freq[1][d2] + pos_freq[2][d3]) * 0.1
                if score > best_score:
                    best_score = score
                    best_balanced = [d1, d2, d3]

    if best_balanced is None:
        best_balanced = hot_combo

    def fmt(c):
        return " - ".join(map(str, c))

    lines = [
        f"{emoji} {name} — 3 комбинации по анализу {checked} тиражей:",
        f"1) Горячая: {fmt(hot_combo)}",
        f"2) Возврат: {fmt(cold_combo)}",
        f"3) Баланс: {fmt(best_balanced)}",
    ]
    return "\n".join(lines)

async def generate_smart_combos(key: str) -> str:
    draws = await fetch_archive(key, 50)
    if key == "keno":
        return generate_smart_keno_combos(draws)
    else:
        return generate_smart_top3_combos(draws)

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

async def send_long(chat_id: int, thread_id: Optional[int], text: str) -> None:
    parts = []
    while len(text) > 3900:
        cut = text.rfind("\n", 0, 3900)
        if cut == -1:
            cut = 3900
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    parts.append(text)
    for p in parts:
        await send_res(chat_id, thread_id, p)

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
        "По веткам:\n"
        "!кено — ветка Кено\n"
        "!топ или !топ3 — ветка Топ-3\n"
        "!все или !свсе (или !лотто) — привязать обе лотереи в одну ветку/чат\n"
        "!всеитоги — показать оба итога сейчас\n\n"
        "Архив и умные комбинации (по анализу 50 тиражей):\n"
        "!архивК (или !архивК 50) — архив Кено\n"
        "!архивТ (или !архивТ 50) — архив Топ-3\n"
        "!архив — архив для привязанной лотереи\n"
        "!комбаК — 3 умные комбинации Кено\n"
        "!комбаТ — 3 умные комбинации Топ-3\n"
        "!комба — для привязанной лотереи\n\n"
        "Ещё:\n"
        "!итог — итог привязанной лотереи\n"
        "!статус — что привязано\n"
        "!отвязать — убрать привязку"
    )

@dp.message(F.text)
async def on_msg(message: Message):
    text_low = message.text.strip().lower()
    chat_id = message.chat.id
    thread_id = tid(message)

    # --- ВСЕ ЛОТЕРЕИ В ОДНУ ВЕТКУ / ЧАТ ---
    if text_low in ("!все", "!свсе", "!лотто", "!обе"):
        set_bind(chat_id, thread_id, "all")
        await message.reply("✅ Ветка/чат привязаны ко всем лотереям: Кено и Топ-3.")
        for key in ALL_KEYS:
            await send_by_key(key, chat_id, thread_id)
        return

    # --- ВСЕ ИТОГИ СРАЗУ ---
    if text_low in ("!всеитоги", "!все_итоги"):
        msg = await message.reply("⏳ Загружаю итоги Кено и Топ-3...")
        await msg.delete()
        for key in ALL_KEYS:
            await send_by_key(key, chat_id, thread_id)
        return

    # --- АРХИВ КЕНО ---
    if text_low.startswith("!архивк") or text_low.startswith("!архивкено"):
        parts = text_low.split()
        cnt = 20
        if len(parts) > 1 and parts[1].isdigit():
            cnt = int(parts[1])
        draws = await fetch_archive("keno", cnt)
        if not draws:
            await message.reply("⚠️ Не удалось получить архив Кено.")
            return
        await send_long(chat_id, thread_id, format_archive("keno", draws))
        return

    # --- АРХИВ ТОП-3 ---
    if text_low.startswith("!архивт") or text_low.startswith("!архивтоп"):
        parts = text_low.split()
        cnt = 20
        if len(parts) > 1 and parts[1].isdigit():
            cnt = int(parts[1])
        draws = await fetch_archive("top3", cnt)
        if not draws:
            await message.reply("⚠️ Не удалось получить архив Топ-3.")
            return
        await send_long(chat_id, thread_id, format_archive("top3", draws))
        return

    # --- АРХИВ ДЛЯ ПРИВЯЗАННОЙ ---
    if text_low == "!архив" or text_low.startswith("!архив "):
        val = get_bind(chat_id, thread_id)
        if not val:
            await message.reply("⚠️ Сначала привяжите: !кено, !топ или !все")
            return
        keys = ALL_KEYS if val == "all" else (val,)
        for key in keys:
            draws = await fetch_archive(key, 20)
            if not draws:
                await send_res(chat_id, thread_id, f"⚠️ Не удалось получить архив {LOTTERIES[key][0]}.")
                continue
            await send_long(chat_id, thread_id, format_archive(key, draws))
        return

    # --- УМНЫЕ КОМБИНАЦИИ КЕНО ---
    if text_low.startswith("!комбак") or text_low.startswith("!комбакено"):
        msg = await message.reply("🧠 Анализирую архив Кено и строю комбинации...")
        res = await generate_smart_combos("keno")
        await msg.edit_text(res)
        return

    # --- УМНЫЕ КОМБИНАЦИИ ТОП-3 ---
    if text_low.startswith("!комбат") or text_low.startswith("!комбатоп"):
        msg = await message.reply("🧠 Анализирую архив Топ-3 и строю комбинации...")
        res = await generate_smart_combos("top3")
        await msg.edit_text(res)
        return

    # --- УМНЫЕ КОМБИНАЦИИ ДЛЯ ПРИВЯЗАННОЙ ---
    if text_low == "!комба" or text_low.startswith("!комба "):
        val = get_bind(chat_id, thread_id)
        if not val:
            await message.reply("⚠️ Сначала привяжите: !кено, !топ или !все")
            return
        keys = ALL_KEYS if val == "all" else (val,)
        msg = await message.reply("🧠 Анализирую архив и строю комбинации...")
        parts = []
        for key in keys:
            parts.append(await generate_smart_combos(key))
        await msg.edit_text("\n\n".join(parts))
        return

    # --- ПРИВЯЗКА ОТДЕЛЬНОЙ ЛОТЕРЕИ ---
    for cmd, key in COMMANDS.items():
        if text_low == cmd or text_low.startswith(cmd + " "):
            set_bind(chat_id, thread_id, key)
            name = LOTTERIES[key][0]
            await message.reply(f"✅ Ветка привязана к {name}.")
            await send_by_key(key, chat_id, thread_id)
            return

    # --- РУЧНОЙ ИТОГ ---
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
