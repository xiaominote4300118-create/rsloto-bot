import asyncio
import hashlib
import json
import logging
import os
import random
import re
import time
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message
from bs4 import BeautifulSoup

try:
    import nlloto
except Exception as e:
    nlloto = None
    logging.warning(f"nlloto.py не подключён: {e}")

# ================== НАСТРОЙКИ ==================
BOT_TOKEN = (
    os.getenv("BOT_TOKEN")
    or os.getenv("TOKEN")
    or os.getenv("API_TOKEN")
    or os.getenv("TELEGRAM_BOT_TOKEN")
    or ""
).strip()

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

# ================== КЕНО: ОФИЦИАЛЬНЫЕ СТОЛБЕЦ / ЧЁТНОСТЬ ==================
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
    if "поровну" in s:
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
    col, parity = None, None

    def walk(x: Any) -> None:
        nonlocal col, parity
        if col is not None and parity is not None:
            return
        if isinstance(x, dict):
            for k, v in x.items():
                kl = str(k).lower()
                if col is None and any(w in kl for w in ("column", "col", "stolb", "stolbec")):
                    c = parse_column(v)
                    if c:
                        col = c
                if parity is None and any(w in kl for w in ("parity", "even", "odd", "chet")):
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
    col, parity = None, None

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
        t = txt.strip()
        if t.startswith("{") or t.startswith("["):
            try:
                obj = json.loads(t)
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
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=10)) as r:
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

# ================== ЗАПРОС ТИРАЖА ==================
async def fetch_draw(key: str) -> Tuple[Optional[str], Optional[str], Optional[str]]:
    name, emoji, gid = LOTTERIES[key]
    url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={gid}"

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=12)) as r:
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

            col, parity = None, None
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
            async with session.get(url, headers=HEADERS, timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status != 200:
                    return result
                data = await r.json()
    except Exception:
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

# ================== УМНЫЕ КОМБИНАЦИИ ==================
def generate_keno_combos(draws: List[Tuple[str, List[str]]]) -> str:
    if not draws:
        return "⚠️ Архив Кено пуст."

    sets = []
    for _, nums in draws[:50]:
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        s = {int(x) for x in main20 if str(x).isdigit() and 1 <= int(x) <= 80}
        if len(s) >= 10:
            sets.append(frozenset(s))

    if not sets:
        return "⚠️ Нет корректных данных в архиве Кено."

    freq = Counter()
    last_seen = {n: 999 for n in range(1, 81)}
    for idx, s in enumerate(sets):
        for n in s:
            freq[n] += 1
            if last_seen[n] == 999:
                last_seen[n] = idx

    total = len(sets)
    mean_sum = sum(sum(s) for s in sets) / total

    def pick_combo(mode: str, forbidden: List[set]) -> List[int]:
        scored = []
        for _ in range(30):
            scored = []
            for n in range(1, 81):
                f = freq[n] / total
                gap = min(1.0, last_seen[n] / total)
                if mode == "hot":
                    sc = 2.0 * f + 0.6 * gap
                elif mode == "cold":
                    sc = 1.0 * f + 2.0 * gap
                else:
                    sc = 1.4 * f + 1.2 * gap
                sc += random.uniform(0, 0.25)
                scored.append((n, sc))
            scored.sort(key=lambda x: x[1], reverse=True)

            chosen = [n for n, _ in scored[:10]]
            chosen_set = set(chosen)

            if any(chosen_set.issubset(s) for s in sets):
                continue
            odd = sum(1 for x in chosen if x % 2 == 1)
            if odd < 4 or odd > 6:
                continue
            if abs(sum(chosen) - mean_sum) > 90:
                continue
            if any(len(chosen_set & prev) > 3 for prev in forbidden):
                continue
            return sorted(chosen)

        return sorted(n for n, _ in scored[:10])

    c1 = pick_combo("hot", [])
    c2 = pick_combo("cold", [set(c1)])
    c3 = pick_combo("balanced", [set(c1), set(c2)])

    def fmt(c: List[int]) -> str:
        return " ".join(f"{x:02d}" for x in c)

    return (
        f"🎲 Кено — 3 комбинации (анализ {total} тиражей):\n"
        f"1) Горячая: {fmt(c1)}\n"
        f"2) Возврат: {fmt(c2)}\n"
        f"3) Баланс: {fmt(c3)}"
    )

def generate_top3_combos(draws: List[Tuple[str, List[str]]]) -> str:
    if not draws:
        return "⚠️ Архив Топ-3 пуст."

    seqs = []
    for _, nums in draws[:50]:
        ds = [int(x) for x in nums[:3] if str(x).isdigit() and 0 <= int(x) <= 9]
        if len(ds) == 3:
            seqs.append(tuple(ds))

    if not seqs:
        return "⚠️ Нет корректных данных в архиве Топ-3."

    archive_set = set(seqs)
    recent_set = set(seqs[:10])
    total = len(seqs)

    pos_freq = [Counter() for _ in range(3)]
    pos_last = [{d: 999 for d in range(10)} for _ in range(3)]
    pair12 = Counter()
    pair23 = Counter()

    for idx, (a, b, c) in enumerate(seqs):
        for p, d in enumerate((a, b, c)):
            pos_freq[p][d] += 1
            if pos_last[p][d] == 999:
                pos_last[p][d] = idx
        pair12[(a, b)] += 1
        pair23[(b, c)] += 1

    mean_sum = sum(a + b + c for a, b, c in seqs) / total
    all_combos = [(a, b, c) for a in range(10) for b in range(10) for c in range(10)]

    def score(cb: Tuple[int, int, int], mode: str) -> float:
        a, b, c = cb
        if cb in archive_set:
            return -1e9
        pen = -4.0 if cb in recent_set else 0.0
        if a == b == c:
            pen -= 3.0

        f_sum = (pos_freq[0][a] + pos_freq[1][b] + pos_freq[2][c]) / max(1, 3 * total)
        last_avg = (pos_last[0][a] + pos_last[1][b] + pos_last[2][c]) / 3.0
        gap = min(1.0, last_avg / max(1, total))
        corr = (pair12[(a, b)] + pair23[(b, c)]) / max(1, total)
        sum_pen = abs((a + b + c) - mean_sum) / 10.0
        odd = sum(1 for x in cb if x % 2 == 1)
        par_bonus = 0.25 if odd in (1, 2) else -0.25
        uniq = 0.15 if len({a, b, c}) == 3 else -0.1

        if mode == "neuro":
            return 2.2 * f_sum + 1.4 * corr + 0.9 * gap - 1.2 * sum_pen + par_bonus + uniq + pen
        if mode == "return":
            return 1.0 * f_sum + 2.0 * gap - 0.8 * sum_pen + 0.4 * corr + par_bonus + pen
        return 1.3 * f_sum + 2.3 * corr - 0.7 * sum_pen + 0.5 * gap + par_bonus + uniq + pen

    def pick_one(mode: str, used: set) -> Tuple[int, int, int]:
        scored = [(cb, score(cb, mode)) for cb in all_combos if cb not in archive_set and cb not in used]
        scored.sort(key=lambda x: x[1], reverse=True)
        top = scored[:30]
        if not top:
            return (0, 0, 0)
        weights = [max(0.01, sc - top[0][1] + 0.6) for _, sc in top]
        return random.choices([cb for cb, _ in top], weights=weights, k=1)[0]

    c1 = pick_one("neuro", set())
    c2 = pick_one("return", {c1})
    c3 = pick_one("markov", {c1, c2})

    def fmt(c):
        return f"{c[0]} - {c[1]} - {c[2]}"

    return (
        f"🎲 Топ-3 — 3 комбинации (анализ {total} тиражей):\n"
        f"1) Нейро-прогноз: {fmt(c1)}\n"
        f"2) Возврат: {fmt(c2)}\n"
        f"3) Марков-баланс: {fmt(c3)}"
    )

async def generate_smart_combos(key: str) -> str:
    draws = await fetch_archive(key, 50)
    if key == "keno":
        return generate_keno_combos(draws)
    return generate_top3_combos(draws)

# ================== БОТ ==================
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
if not BOT_TOKEN:
    raise RuntimeError("Не задан токен бота!")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def tid(msg: Message) -> Optional[int]:
    return msg.message_thread_id if msg.is_topic_message else None

def clean_cmd(text: str) -> str:
    parts = text.strip().lower().split()
    if not parts:
        return ""
    first = parts[0].split("@")[0]
    if first.startswith("/"):
        first = "!" + first[1:]
    if len(parts) > 1:
        return first + " " + " ".join(parts[1:])
    return first

async def send_res(chat_id: int, thread_id: Optional[int], text: str) -> None:
    kwargs = {"chat_id": chat_id, "text": text}
    if thread_id:
        kwargs["message_thread_id"] = thread_id
    await bot.send_message(**kwargs)

async def send_long(chat_id: int, thread_id: Optional[int], text: str) -> None:
    while len(text) > 3900:
        cut = text.rfind("\n", 0, 3900)
        if cut == -1:
            cut = 3900
        await send_res(chat_id, thread_id, text[:cut])
        text = text[cut:].lstrip("\n")
    await send_res(chat_id, thread_id, text)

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
        "👋 Бот результатов лотерей\n\n"
        "Столото:\n"
        "!кено — ветка Кено\n"
        "!топ или !топ3 — ветка Топ-3\n"
        "!все или !све — привязать обе лотереи в одну ветку/чат\n"
        "!всеитоги — итоги Кено и Топ-3\n"
        "!архивК / !архивТ [20] — архивы\n"
        "!комбаК / !комбаТ — 3 умные комбинации\n\n"
        "Национальная лотерея (Сумма Фортуны):\n"
        "!итогФ — последний тираж и сумма\n"
        "!архивФ [20] — архив Фортуны\n"
        "!комбаФ — 3 комбинации по 200 тиражам\n"
        "!фортуна — привязать автоотправку Фортуны\n"
        "!отвязатьФ — убрать привязку Фортуны"
    )

@dp.message(F.text)
async def on_msg(message: Message):
    text_low = clean_cmd(message.text or "")
    chat_id = message.chat.id
    thread_id = tid(message)

    # 1) Команды Национальной лотереи (Фортуна)
    if nlloto is not None:
        try:
            if await nlloto.handle_nlo_command(message, bot, text_low):
                return
        except Exception as e:
            logging.error(f"nlloto handler error: {e}")

    # 2) Столото
    if text_low in ("!все", "!све", "!свсе", "!лотто", "!обе"):
        set_bind(chat_id, thread_id, "all")
        await message.reply("✅ Ветка/чат привязаны ко всем лотереям Столото: Кено и Топ-3.")
        for key in ALL_KEYS:
            await send_by_key(key, chat_id, thread_id)
        return

    if text_low in ("!всеитоги", "!все_итоги"):
        await message.reply("⏳ Загружаю итоги Кено и Топ-3...")
        for key in ALL_KEYS:
            await send_by_key(key, chat_id, thread_id)
        return

    if text_low.startswith("!архивк") or text_low.startswith("!архивкено"):
        parts = text_low.split()
        cnt = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 20
        draws = await fetch_archive("keno", cnt)
        if not draws:
            await message.reply("⚠️ Не удалось получить архив Кено.")
            return
        await send_long(chat_id, thread_id, format_archive("keno", draws))
        return

    if text_low.startswith("!архивт") or text_low.startswith("!архивтоп"):
        parts = text_low.split()
        cnt = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 20
        draws = await fetch_archive("top3", cnt)
        if not draws:
            await message.reply("⚠️ Не удалось получить архив Топ-3.")
            return
        await send_long(chat_id, thread_id, format_archive("top3", draws))
        return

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

    if text_low.startswith("!комбак") or text_low.startswith("!комбакено"):
        await message.reply("🧠 Считаю комбинации Кено...")
        res = await generate_smart_combos("keno")
        await message.reply(res)
        return

    if text_low.startswith("!комбат") or text_low.startswith("!комбатоп"):
        await message.reply("🧠 Считаю комбинации Топ-3...")
        res = await generate_smart_combos("top3")
        await message.reply(res)
        return

    if text_low == "!комба" or text_low.startswith("!комба "):
        val = get_bind(chat_id, thread_id)
        if not val:
            await message.reply("⚠️ Сначала привяжите: !кено, !топ или !все")
            return
        keys = ALL_KEYS if val == "all" else (val,)
        await message.reply("🧠 Считаю комбинации...")
        parts = []
        for key in keys:
            parts.append(await generate_smart_combos(key))
        await message.reply("\n\n".join(parts))
        return

    for cmd, key in COMMANDS.items():
        if text_low == cmd or text_low.startswith(cmd + " "):
            set_bind(chat_id, thread_id, key)
            name = LOTTERIES[key][0]
            await message.reply(f"✅ Ветка привязана к {name}.")
            await send_by_key(key, chat_id, thread_id)
            return

    if text_low == "!итог":
        val = get_bind(chat_id, thread_id)
        if not val:
            await message.reply("⚠️ Сначала привяжите: !кено, !топ или !все (для Фортуны: !итогФ)")
            return
        await message.reply("⏳ Загружаю...")
        if val == "all":
            for key in ALL_KEYS:
                await send_by_key(key, chat_id, thread_id)
        elif val in LOTTERIES:
            await send_by_key(val, chat_id, thread_id)
        return

    if text_low == "!статус":
        val = get_bind(chat_id, thread_id)
        if val == "all":
            await message.reply("📌 Привязано: все лотереи Столото (Кено + Топ-3)")
        elif val in LOTTERIES:
            await message.reply(f"📌 Привязано: {LOTTERIES[val][0]}")
        else:
            await message.reply("Привязки Столото нет.")
        return

    if text_low == "!отвязать" or text_low.startswith("!отвязать "):
        removed = del_bind(chat_id, thread_id)
        removed_nlo = False
        if nlloto is not None:
            try:
                removed_nlo = nlloto.del_bind(chat_id, thread_id)
            except Exception:
                pass
        if removed or removed_nlo:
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
                await asyncio.sleep(random.uniform(1.0, 2.5))

            if nlloto is not None:
                try:
                    await nlloto.poll_nlo_once(bot)
                except Exception as e:
                    logging.error(f"NLO poll error: {e}")

        except Exception as e:
            logging.error(f"Loop error: {e}")
        await asyncio.sleep(CHECK_INTERVAL)

async def main():
    asyncio.create_task(polling_loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
