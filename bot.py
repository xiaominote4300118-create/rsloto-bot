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
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "15"))

DATA_DIR = os.getenv("DATA_DIR", "/app/data")
os.makedirs(DATA_DIR, exist_ok=True)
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
}

# ================== ЛОТЕРЕИ ==================
LOTTERIES: Dict[str, dict] = {
    # Столото
    "keno": {"name": "Кено", "emoji": "🎲", "provider": "stoloto", "game_id": "keno2"},
    "top3": {"name": "Топ-3", "emoji": "🎲", "provider": "stoloto", "game_id": "top3"},
    "rapido": {"name": "Рапидо", "emoji": "⚡", "provider": "stoloto", "game_id": "rapido"},
    # Национальная лотерея
    "fortune": {
        "name": "Фортуна",
        "emoji": "🍀",
        "provider": "nloto",
        "product_id": "104011",
        "archive_url": "https://nloto.ru/lottery/fortune/history",
    },
    "trilogy": {
        "name": "Трилогия",
        "emoji": "🔺",
        "provider": "nloto",
        "product_id": "104012",
        "archive_url": "https://nloto.ru/lottery/digital-trilogy/history",
    },
    "big8": {
        "name": "Большая 8",
        "emoji": "8️⃣",
        "provider": "nloto",
        "product_id": "104013",
        "archive_url": "https://nloto.ru/lottery/digital-8x20-big8/history",
    },
    "
