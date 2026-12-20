import asyncio, hashlib, json, logging, os, random, re, time
from typing import Optional
import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart
from aiogram.types import Message
from bs4 import BeautifulSoup

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
INTERVAL = int(os.getenv("CHECK_INTERVAL", "15"))
DATA_DIR = os.getenv("DATA_DIR", "/app/data")
os.makedirs(DATA_DIR, exist_ok=True)
DATA_FILE = os.path.join(DATA_DIR, "data.json")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 13) Chrome/124.0 Mobile Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Referer": "https://www.stoloto.ru/",
    "Gosloto-Partner": "bXMjXFRXZ3coWXh6R3s1NTdUX3dnWlBMLUxmdg",
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}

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
    "!кено": "keno", "!топ": "top3", "!топ3": "top3", "!рапидо": "rapido",
    "!фортуна": "fortune", "!трилогия": "trilogy", "!большая8": "big8", "!б8": "big8",
    "!супер8": "super8", "!с8": "super8", "!турнир": "turnir",
    "!цветные": "colored", "!шары": "colored",
}

def load_data():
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

def save_data(d):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, DATA_FILE)

def pkey(cid, tid):
    return f"{cid}:{tid or 0}"

def set_bind(cid, tid, key):
    d = load_data(); d["bindings"][pkey(cid, tid)] = key; save_data(d)

def get_bind(cid, tid):
    return load_data()["bindings"].get(pkey(cid, tid))

def get_places(key):
    res = []
    for pk, lk in load_data()["bindings"].items():
        if lk == key:
            try:
                c, t = pk.split(":"); res.append((int(c), int(t)))
            except Exception:
                pass
    return res

def get_sig(key):
    return load_data()["last_sig"].get(key)

def set_sig(key, sig):
    d = load_data(); d["last_sig"][key] = sig; save_data(d)

def get_last_draw(key):
    v = load_data()["last_draw"].get(key)
    return int(v) if str(v).isdigit() else None

def set_last_draw(key, draw_num):
    if str(draw_num).isdigit():
        d = load_data(); d["last_draw"][key] = str(int(draw_num)); save_data(d)

def clean_nums(raw):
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

def find_in_json(obj):
    best_id, best_nums = None, []
    def walk(x):
        nonlocal best_id, best_nums
        if isinstance(x, dict):
            did = None
            for k in ("drawNumber", "number", "drawId", "id"):
                if k in x and str(x[k]).isdigit():
                    did = str(x[k]); break
            for k in ("winningCombination", "winningNumbers", "numbers", "balls"):
                if k in x and isinstance(x[k], list) and len(x[k]) >= 3:
                    nums = clean_nums(x[k])
                    if len(nums) >= len(best_nums):
                        best_id, best_nums = did, nums
                    break
            for v in x.values(): walk(v)
        elif isinstance(x, list):
            for i in x: walk(i)
    walk(obj)
    return best_id, best_nums

async def fetch_json(session, url, headers):
    try:
        sep = "&" if "?" in url else "?"
        url_nc = f"{url}{sep}_={int(time.time() * 1000)}"
        async with session.get(url_nc, headers=headers, timeout=15) as r:
            if r.status == 200:
                return await r.json(), None
            return None, f"HTTP {r.status}"
    except Exception as e:
        return None, str(e)

def calc_keno(main20):
    ints = [int(x) for x in main20 if str(x).isdigit()]
    odd = sum(1 for x in ints if x % 2 == 1)
    even = len(ints) - odd
    parity = "Больше нечётных" if odd > even else ("Больше чётных" if even > odd else "Поровну")
    counts = {i: 0 for i in range(1, 11)}
    for x in ints:
        c = x % 10
        if c == 0: c = 10
        counts[c] += 1
    mx = max(counts.values())
    best = max(k for k, v in counts.items() if v == mx)
    return f"{parity} · Столбец {best}"

def build(key, draw_id, nums):
    name, emoji, prov, gid, _ = LOTTERIES[key]
    did = f"№{draw_id}" if draw_id else "—"
    if gid == "top3":
        body = " - ".join(nums[:3])
    elif gid == "keno2":
        main20 = nums[-20:] if len(nums) >= 20 else nums[:20]
        body = calc_keno(main20)
    else:
        body = " ".join(nums[:10])
    sig = hashlib.sha256(f"{key}:{draw_id}:{','.join(nums)}".encode()).hexdigest()[:16]
    text = f"{emoji} <b>{name}</b>\nТираж: <b>{did}</b>\n{body}"
    return sig, text

async def get_result(key, force_refresh=False):
    name, emoji, prov, gid, url_arch = LOTTERIES[key]
    async with aiohttp.ClientSession() as session:
        if prov == "stoloto":
            for attempt in range(3):
                url = f"https://www.stoloto.ru/p/api/mobile/api/v34/service/draws/archive?count=1&game={gid}"
                data, err = await fetch_json(session, url, HEADERS)
                if not data:
                    await asyncio.sleep(1)
                    continue
                draws = data.get("draws") or []
                if not draws:
                    await asyncio.sleep(1)
                    continue
                d0 = draws[0]
                did = str(d0.get("drawNumber") or d0.get("number") or "")
                nums = clean_nums(d0.get("winningCombination") or d0.get("winningNumbers") or [])
                if not nums:
                    await asyncio.sleep(1)
                    continue

                # Защита от старого кэша
                last = get_last_draw(key)
                if last is not None and did.isdigit() and int(did) < last:
                    logging.warning(f"{key}: получен старый тираж {did} < {last}, пробую снова")
                    await asyncio.sleep(1)
                    continue

                if did.isdigit():
                    set_last_draw(key, did)
                sig, text = build(key, did, nums)
                return sig, text, None
            return None, None, "API вернул только устаревшие данные"
        else:
            if url_arch:
                try:
                    async with session.get(url_arch, headers=HEADERS, timeout=15) as r:
                        if r.status == 200:
                            html = await r.text()
                            soup = BeautifulSoup(html, "html.parser")
                            nd = soup.find("script", id="__NEXT_DATA__")
                            if nd and nd.string:
                                did, nums = find_in_json(json.loads(nd.string))
                                if nums:
                                    if did and did.isdigit():
                                        set_last_draw(key, did)
                                    sig, text = build(key, did, nums)
                                    return sig, text, None
                except Exception:
                    pass
            return None, None, "Нет данных"

logging.basicConfig(level=logging.INFO)
if not BOT_TOKEN:
    raise RuntimeError("Нет BOT_TOKEN")

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

def tid(msg):
    return msg.message_thread_id if msg.is_topic_message else None

async def send_res(cid, t, text):
    kw = {"chat_id": cid, "text": text, "parse_mode": "HTML"}
    if t:
        kw["message_thread_id"] = t
    await bot.send_message(**kw)

@dp.message(CommandStart())
async def start(m: Message):
    await m.answer("Бот лотерей запущен. Привяжите ветки: !кено, !топ и т.д.")

@dp.message(F.text)
async def on_msg(m: Message):
    t = m.text.strip().lower()
    cid, th = m.chat.id, tid(m)
    for cmd, key in COMMANDS.items():
        if t == cmd or t.startswith(cmd + " "):
            set_bind(cid, th, key)
            await m.reply(f"✅ Привязано: <b>{LOTTERIES[key][0]}</b>", parse_mode="HTML")
            sig, txt, err = await get_result(key, force_refresh=True)
            if txt:
                await send_res(cid, th, txt)
                if sig: set_sig(key, sig)
            else:
                await send_res(cid, th, f"⚠️ {err}")
            return
    if t == "!итог":
        key = get_bind(cid, th)
        if not key:
            await m.reply("Сначала привяжите: !кено или !топ")
            return
        msg = await m.reply("⏳...")
        sig, txt, err = await get_result(key, force_refresh=True)
        if not txt:
            await msg.edit_text(f"❌ {err}")
            return
        await msg.edit_text(txt, parse_mode="HTML")
        if sig: set_sig(key, sig)

async def loop():
    await asyncio.sleep(5)
    while True:
        try:
            active = set(load_data()["bindings"].values())
            for key in active:
                sig, txt, err = await get_result(key)
                if sig and txt and get_sig(key) != sig:
                    set_sig(key, sig)
                    for c, th in get_places(key):
                        try: await send_res(c, th or None, txt)
                        except Exception: pass
                await asyncio.sleep(2)
        except Exception as e:
            logging.error(e)
        await asyncio.sleep(INTERVAL)

async def main():
    asyncio.create_task(loop())
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
