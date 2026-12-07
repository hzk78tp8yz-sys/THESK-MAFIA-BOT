import asyncio
import html
import logging
import os
import random
import sqlite3
import time
from collections import Counter

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import Message, CallbackQuery, InlineKeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder

TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH = os.getenv("DB_PATH", "mafia.db")
MIN_PLAYERS = 4
MAX_PLAYERS = 30
MAX_ROUNDS = 30
GROUP = {"group", "supergroup"}

ROLES = {
    "mafia": ("🕴 Mafiya", "Har kecha bitta odamni o'ldirasiz. Jamoangiz bilan kelishing."),
    "don": ("🎩 Don", "Mafiya boshlig'i. Ovozingiz kuchliroq. Komissar sizni tinch aholi deb ko'radi."),
    "lawyer": ("⚖️ Advokat", "Har kecha bitta mafiyachini komissar tekshiruvidan himoya qilasiz. Siz ham o'ldirishda ovoz berasiz."),
    "doctor": ("👨‍⚕️ Doktor", "Har kecha bitta odamni qutqarasiz (o'zingizni ham). Ketma-ket bir odamni ikki marta emas."),
    "commissar": ("🕵️ Komissar", "Har kecha bitta odamni tekshirasiz: mafiyami yoki yo'q."),
    "maniac": ("🔪 Manyak", "Yolg'iz o'ynaysiz. Har kecha bitta odamni o'ldirasiz. Oxirgi qolsangiz yutasiz."),
    "guard": ("💂 Qarovul", "Har kecha bitta odamni qo'riqlaysiz. U hujumga uchrasa, uning o'rniga siz o'lasiz va u omon qoladi."),
    "king": ("👑 Podshoh", "Kunduzgi ovoz berishda ovozingiz 2 ta hisoblanadi."),
    "civil": ("👨‍🌾 Tinch aholi", "Kunduzi muhokama qiling va mafiyani ovoz berib toping."),
}
MAFIA_TEAM = {"mafia", "don", "lawyer"}


def team_of(role: str) -> str:
    return "mafia" if role in MAFIA_TEAM else ("maniac" if role == "maniac" else "civil")


# ---------------- Baza ----------------

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, name TEXT,
    coins INTEGER DEFAULT 100, diamonds INTEGER DEFAULT 1,
    games INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
    last_bonus INTEGER DEFAULT 0, pending_role TEXT,
    shield INTEGER DEFAULT 0, fake INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS chats(
    id INTEGER PRIMARY KEY,
    reg INTEGER DEFAULT 60, night INTEGER DEFAULT 40, day INTEGER DEFAULT 45,
    maniac INTEGER DEFAULT 1, lawyer INTEGER DEFAULT 1, don INTEGER DEFAULT 1);
""")
db.commit()


def user(uid: int, name: str | None = None):
    row = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if not row:
        db.execute("INSERT INTO users(id,name) VALUES(?,?)", (uid, name or str(uid)))
        db.commit()
        return db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    if name and row["name"] != name:
        db.execute("UPDATE users SET name=? WHERE id=?", (name, uid))
        db.commit()
    return row
    def add(uid: int, kw):
    sets = ", ".join(f"{k}={k}+?" for k in kw)
    db.execute(f"UPDATE users SET {sets} WHERE id=?", (*kw.values(), uid))
    db.commit()


def upd(uid: int, **kw):
    sets = ", ".join(f"{k}=?" for k in kw)
    db.execute(f"UPDATE users SET {sets} WHERE id=?", (*kw.values(), uid))
    db.commit()


def cfg(chat_id: int):
    db.execute("INSERT OR IGNORE INTO chats(id) VALUES(?)", (chat_id,))
    db.commit()
    return db.execute("SELECT * FROM chats WHERE id=?", (chat_id,)).fetchone()


# ---------------- O'yin ----------------

bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML")) if TOKEN else None
dp = Dispatcher()
games: dict[int, "Game"] = {}


class Game:
    def __init__(self, chat_id: int, owner: int):
        self.chat_id = chat_id
        self.owner = owner
        self.cfg = dict(cfg(chat_id))
        self.players: dict[int, dict] = {}
        self.state = "reg"
        self.start_event = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.round = 0
        self.last_heal = None
        self.votes: dict[int, int] = {}
        self.reg_msg = None
        self.join_kb = None
        self.unpinned = False
        self.new_night()

    def new_night(self):
        self.mafia_votes: dict[int, int] = {}
        self.heal = None
        self.protect = None
        self.maniac_target = None
        self.check = None
        self.guard = None

    def alive(self, role: str | None = None):
        return [u for u, p in self.players.items()
                if p["alive"] and (role is None or p["role"] == role)]

    def alive_mafia(self):
        return [u for u in self.alive() if self.players[u]["role"] in MAFIA_TEAM]

    def name(self, uid: int) -> str:
        return f'<a href="tg://user?id={uid}">{html.escape(self.players[uid]["name"])}</a>'

    def num(self, uid: int) -> int:
        return list(self.players).index(uid) + 1

    def roster(self) -> str:
        return "\n".join(f"{self.num(u)}. {self.name(u)}" for u in self.alive())


async def safe_send(uid, text, **kw):
    try:
        return await bot.send_message(uid, text, **kw)
    except Exception as e:
        logging.warning("Yuborib bo'lmadi %s: %s", uid, e)


async def safe_edit(msg, text, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb)
    except Exception:
        pass


def kb_for(g: Game, prefix: str, ids, skip: bool = False):
    kb = InlineKeyboardBuilder()
    for u in ids:
        kb.row(InlineKeyboardButton(
            text=g.players[u]["name"][:30], callback_data=f"{prefix}:{g.chat_id}:{u}"))
    if skip:
        kb.row(InlineKeyboardButton(
            text="⏭️ O'tkazib yuborish", callback_data=f"{prefix}:{g.chat_id}:0"))
    return kb.as_markup()


def winner(g: Game):
    al = g.alive()
    if not al:
        return "draw"
    m = len(g.alive_mafia())
    k = len(g.alive("maniac"))
    c = len(al) - m - k
    if m == 0 and k == 0:
        return "civil"
    if m == 0 and k > 0 and c <= 1:
        return "maniac"
    if k == 0 and m >= c:
        return "mafia"
    return None


def composition(g: Game) -> str:
    cnt = Counter(p["role"] for p in g.players.values())
    n = len(g.players)
    m = sum(cnt[r] for r in MAFIA_TEAM)
    k = cnt["maniac"]
    mp = ", ".join(f"{ROLES[r][0]} - {cnt[r]}" for r in ("mafia", "don", "lawyer") if cnt[r])
    cp = ", ".join(f"{ROLES[r][0]} - {cnt[r]}"
                   for r in ("civil", "doctor", "commissar", "guard", "king") if cnt[r])
    text = f"🕴 <b>Mafiya - {m}</b>\n{mp}\n\n🏡 <b>Tinch aholilar - {n - m - k}</b>\n{cp}"
    if k:
        text += f"\n\n🔪 <b>Manyak - {k}</b>"
    return text


async def assign_roles(g: Game):
    c = g.cfg
    ids = list(g.players)
    random.shuffle(ids)
    n = len(ids)
    mn = 1 if n < 7 else n // 3
    slots = ["mafia"] * mn
    if c["don"] and mn >= 2:
        slots[0] = "don"
    if c["lawyer"] and mn >= 3:
        slots[1] = "lawyer"
    roles = slots + ["doctor"]
    if n >= 5:
        roles.append("commissar")
    if n >= 7:
        roles.append("guard")
    if n >= 8:
    
