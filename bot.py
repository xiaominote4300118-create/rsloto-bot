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
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "20"))
DATA_FILE = "data.json"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Pixel 7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9",
}

# ================== ЛОТЕРЕИ ==================
LOTTERIES: Dict[str, dict] = {
    # Столото
    "keno": {
        "name": "Кено",
        "emoji": "🎲",
        "urls": [
            "https://www.stoloto.ru/keno/archive",
            "https://www.stoloto.ru/keno/",
        ],
    },
    "top3": {
        "name": "Топ-3",
        "emoji": "🎲",
        "urls": [
            "https://www.stoloto.ru/top3/archive",
            "https://www.stoloto.ru/top3/",
        ],
    },
    "rapido": {
        "name": "Рапидо",
        "emoji": "⚡",
        "urls": [
            "https://www.stoloto.ru/rapido/archive",
            "https://www.stoloto.ru/rapido/",
        ],
    },
    # Национальная лотерея
    "fortune": {
        "name": "Фортуна",
        "emoji": "🍀",
        "urls": [
            "https://nloto.ru/lottery/fortune",
        ],
    },
    "trilogy": {
        "name": "Трилогия",
        "emoji": "🔺",
        "urls": [
            "https://nloto.ru/lottery/digital-trilogy/history",
            "https://nloto.ru/lottery/digital-trilogy",
        ],
    },
    "big8": {
        "name": "Большая 8",
        "emoji": "8️⃣",
        "urls": [
            "https://nloto.ru/lottery/digital-8x20-big8/history",
            "https://nloto.ru/lottery/digital-8x20-big8",
        ],
    },
    "super8": {
        "name": "Супер 8",
        "emoji": "🎱",
        "urls": [
            "https://nloto.ru/lottery/digital-8x20-super8-vgl2/history",
            "https://nloto.ru/lottery/digital-8x20-super8-vgl2",
        ],
    },
    "turnir": {
        "name": "Турнир",
        "emoji": "🏆",
        "urls": [
            "https://nloto.ru/lottery/turnir",
        ],
    },
    "colored": {
        "name": "Цветные шары",
        "emoji": "🎨",
        "urls": [
            "https://nloto.ru/lottery/keno-colored_balls/history",
            "https://nloto.ru/lottery/keno-colored_balls",
        ],
    },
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


# ================== ПАРСЕР ==================
def extract_nums(s: str, limit: int = 20) -> List[str]:
    return re.findall(r"\b(\d{1,2})\b", s)[:limit]


def parse_json(html: str) -> Tuple[Optional[str], Optional[List[str]]]:
    soup = BeautifulSoup(html, "html.parser")
    chunks = []
    nd = soup.find("script", id="__NEXT_DATA__")
    if nd and nd.string:
        chunks.append(nd.string)
    for sc in soup.find_all("script"):
        if sc.string and len(sc.string) > 50:
            chunks.append(sc.string)

    draw_pats = [
        r'"(?:drawNumber|drawNo|drawId|edition|circulation|number)"\s*:\s*"?(\d+)"?',
        r'"draw"\s*:\s*\{[^}]*?"number"\s*:\s*"?(\d+)"?',
    ]
    num_pats = [
        r'"(?:winningNumbers|numbers|balls|combination|resultNumbers|winningCombination)"\s*:\s*\[([^\]]+)\]',
    ]

    for txt in chunks:
        draw_id = None
        nums = None
        for p in draw_pats:
            m = re.search(p, txt, re.I)
            if m:
                draw_id = m.group(1)
                break
        for p in num_pats:
            m = re.search(p, txt, re.I)
            if m:
                found = re.findall(r"\d{1,2}", m.group(1))
                if found:
                    nums = found[:20]
                    break
        if draw_id or nums:
            return draw_id, nums
    return None, None


def parse_html(html: str) -> Tuple[Optional[str], Optional[List[str]]]:
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)

    draw_id = None
    m = re.search(r"(?:Тираж|Тираж №|№)\s*(\d{3,})", text, re.I)
    if m:
        draw_id = m.group(1)

    nums = None
    m = re.search(
        r"(?:Выигрышная комбинация|Выпавшие числа|Числа|Результат)[:\s]*([\d\s,]+)",
        text,
        re.I,
    )
    if m:
        nums = extract_nums(m.group(1), 20)

    if not nums:
        table = soup.find("table")
        if table:
            for row in table.find_all("tr")[1:6]:
                cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
                if len(cells) >= 2:
                    cand = extract_nums(" ".join(cells[1:]), 20)
                    if cand:
                        nums = cand
                        if not draw_id:
                            dm = re.search(r"\d+", cells[0])
                            if dm:
                                draw_id = dm.group(0)
                        break
    return draw_id, nums


async def fetch_html(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    try:
        async with session.get(
            url,
            headers=HEADERS,
            timeout=aiohttp.ClientTimeout(total=15),
            allow_redirects=True,
        ) as r:
            if r.status == 200:
                return await r.text()
    except Exception as e:
        logging.warning(f"Fetch {url}: {e}")
    return None


async def get_result(key: str) -> Tuple[Optional[str], Optional[str]]:
    info = LOTTERIES[key]
    async with aiohttp.ClientSession() as session:
        for url in info["urls"]:
            html = await fetch_html(session, url)
            if not html:
                continue
            draw_id, nums = parse_json(html)
            if not nums:
                d2, n2 = parse_html(html)
                draw_id = draw_id or d2
                nums = nums or n2
            if not nums:
                continue

            sep = " - " if len(nums) <= 3 else ", "
            combo = sep.join(nums)
            draw_str = f"№{draw_id}" if draw_id else "—"
            sig = hashlib.sha256(
                f"{key}:{draw_id}:{','.join(nums)}".encode()
            ).hexdigest()[:16]

            text = (
                f"{info['emoji']} <b>{info['name']}</b>\n"
                f"Тираж: <b>{draw_str}</b>\n"
                f"<code>{combo}</code>"
            )
            return sig, text
    return None, None


# ================== БОТ ==================
logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
)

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
        "Отправьте в нужной ветке форума команду:\n"
        "<code>!кено</code>, <code>!топ</code>, <code>!рапидо</code>\n"
        "<code>!фортуна</code>, <code>!трилогия</code>, <code>!большая8</code>\n"
        "<code>!супер8</code>, <code>!турнир</code>, <code>!цветные</code>\n\n"
        "Дальше новые тиражи будут приходить автоматически.\n"
        "Команды: <code>!итог</code>, <code>!статус</code>, <code>!отвязать</code>",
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
                f"✅ Ветка привязана к <b>{info['name']}</b>.\n"
                f"Пришлю последний тираж, затем автоматически каждый новый.",
                parse_mode="HTML",
            )
            sig, res_text = await get_result(key)
            if res_text:
                await send_result(chat_id, thread_id, res_text)
                if sig:
                    set_last_sig(key, sig)
            else:
                await send_result(
                    chat_id,
                    thread_id,
                    "⚠️ Не удалось получить данные сейчас, попробуйте позже <code>!итог</code>.",
                )
            return

    if text_low == "!итог":
        key = get_binding(chat_id, thread_id)
        if not key:
            await message.reply(
                "⚠️ Сначала привяжите: <code>!топ</code>", parse_mode="HTML"
            )
            return
        msg = await message.reply("⏳ Загружаю...")
        sig, res_text = await get_result(key)
        if not res_text:
            await msg.edit_text("❌ Не удалось получить результат.")
            return
        await msg.edit_text(res_text, parse_mode="HTML")
        if sig:
            set_last_sig(key, sig)
        return

    if text_low == "!статус":
        key = get_binding(chat_id, thread_id)
        await message.reply(
            f"📌 Привязано: <b>{LOTTERIES[key]['name']}</b>"
            if key
            else "Привязки нет.",
            parse_mode="HTML",
        )
        return

    if text_low == "!отвязать":
        await message.reply(
            "🗑 Отвязано."
            if remove_binding(chat_id, thread_id)
            else "Привязки не было."
        )
        return


async def polling_loop():
    await asyncio.sleep(5)
    while True:
        try:
            active = set(load_data()["bindings"].values())
            for key in active:
                sig, res_text = await get_result(key)
                if sig and res_text and get_last_sig(key) != sig:
                    set_last_sig(key, sig)
                    for cid, tid in get_places_for_lottery(key):
                        try:
                            await send_result(cid, tid or None, res_text)
                        except Exception as e:
                            logging.warning(f"Send {cid}:{tid}: {e}")
                await asyncio.sleep(random.uniform(1.5, 3.0))
        except Exception as e:
            logging.error(f"Loop: {e}")
        await asyncio.sleep(CHECK_INTERVAL)


async def main():
    asyncio.create_task(polling_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
