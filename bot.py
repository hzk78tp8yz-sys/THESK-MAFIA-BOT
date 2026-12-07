import asyncio
import html
import logging
import os
import random
import sqlite3
import time
from collections import Counter

from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart, CommandObject
from aiogram.types import (BotCommand, CallbackQuery, InlineKeyboardButton, LabeledPrice,
                           Message, PreCheckoutQuery)
from aiogram.utils.keyboard import InlineKeyboardBuilder

# ======================= SOZLAMALAR =======================
TOKEN = os.getenv("BOT_TOKEN", "")
DB_PATH = os.getenv("DB_PATH", "mafia.db")
# Bot egasining Telegram ID si (Railway Variables: ADMIN_IDS=123456789). Bir nechta bo'lsa vergul bilan.
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",")
             if x.lstrip("-").isdigit()}
OWNER_LINK = os.getenv("OWNER_LINK", "")   # masalan https://t.me/username
NEWS_LINK = os.getenv("NEWS_LINK", "")     # yangiliklar kanali havolasi

MIN_PLAYERS = 4
MAX_PLAYERS = 30
MAX_ROUNDS = 30
GROUP = {"group", "supergroup"}

PRO_DAYS = 30
PRO_STARS = int(os.getenv("PRO_STARS", "100"))
OLMOS_PACKS = {"o10": (10, 50), "o50": (50, 200), "o120": (120, 400)}  # olmos: Stars narxi
PREMIUM_COST = 100      # guruhni premium qilish (olmos)
PREMIUM_DAYS = 30
RESET_COST = 500        # statistikani tiklash (dollar)

ROLES = {
    "mafia": ("🕴 Mafiya", "Har kecha jamoa bilan bitta odamni o'ldirasiz."),
    "don": ("🎩 Don", "Mafiya boshlig'i. Ovozi kuchliroq. Komissar uni tinch aholi deb ko'radi."),
    "lawyer": ("⚖️ Advokat", "Har kecha bitta mafiyachini komissar tekshiruvidan yashirasiz. Siz ham o'ldirishda ovoz berasiz."),
    "maniac": ("🔪 Manyak", "Yolg'iz o'ynaysiz: har kecha bittani o'ldirasiz. Oxirgi qolsangiz yutasiz."),
    "doctor": ("👨‍⚕️ Doktor", "Har kecha bitta odamni qutqarasiz (o'zingizni ham). Ketma-ket bir odamni ikki marta emas."),
    "commissar": ("🕵️ Komissar", "Har kecha bitta odamni tekshirasiz: mafiyami yoki yo'q."),
    "guard": ("🛡 Soqchi", "Har kecha bitta odamni qo'riqlaysiz. U hujumga uchrasa, uning o'rniga siz o'lasiz."),
    "king": ("🏛 Hakam", "Kunduzgi ovoz berishda ovozingiz 2 ta hisoblanadi."),
    "watcher": ("👁 Kuzatuvchi", "Har kecha bitta odamning uyini kuzatasiz va ertalab unga kimlar kelganini bilasiz."),
    "civil": ("👨‍🌾 Tinch aholi", "Kunduzi muhokama qiling va mafiyani ovoz berib toping."),
}
MAFIA_TEAM = {"mafia", "don", "lawyer"}
CIVIL_ROLES = ("civil", "doctor", "commissar", "guard", "king", "watcher")


def team_of(role: str) -> str:
    return "mafia" if role in MAFIA_TEAM else ("maniac" if role == "maniac" else "civil")


# ======================= BAZA =======================

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript("""
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, name TEXT,
    coins INTEGER DEFAULT 100, diamonds INTEGER DEFAULT 1,
    games INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
    last_bonus INTEGER DEFAULT 0, pending_role TEXT,
    shield INTEGER DEFAULT 0, fake INTEGER DEFAULT 0,
    vote_shield INTEGER DEFAULT 0, off TEXT DEFAULT '',
    pro_until INTEGER DEFAULT 0, pro_name TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS chats(
    id INTEGER PRIMARY KEY,
    reg INTEGER DEFAULT 60, night INTEGER DEFAULT 40, day INTEGER DEFAULT 45,
    maniac INTEGER DEFAULT 1, lawyer INTEGER DEFAULT 1, don INTEGER DEFAULT 1,
    mute INTEGER DEFAULT 1, title TEXT DEFAULT '', username TEXT DEFAULT '',
    premium_until INTEGER DEFAULT 0, games INTEGER DEFAULT 0, donated INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS banned(id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS payments(
    id INTEGER PRIMARY KEY AUTOINCREMENT, uid INTEGER, payload TEXT,
    stars INTEGER, ts INTEGER, charge TEXT);
""")
# eski bazalar uchun yangi ustunlar
for _t, _c, _d in (
        ("users", "vote_shield", "INTEGER DEFAULT 0"), ("users", "off", "TEXT DEFAULT ''"),
        ("users", "pro_until", "INTEGER DEFAULT 0"), ("users", "pro_name", "TEXT DEFAULT ''"),
        ("chats", "mute", "INTEGER DEFAULT 1"), ("chats", "title", "TEXT DEFAULT ''"),
        ("chats", "username", "TEXT DEFAULT ''"), ("chats", "premium_until", "INTEGER DEFAULT 0"),
        ("chats", "games", "INTEGER DEFAULT 0"), ("chats", "donated", "INTEGER DEFAULT 0")):
    if _c not in {r[1] for r in db.execute(f"PRAGMA table_info({_t})")}:
        db.execute(f"ALTER TABLE {_t} ADD COLUMN {_c} {_d}")
db.commit()
BANNED = {r[0] for r in db.execute("SELECT id FROM banned").fetchall()}


def now() -> int:
    return int(time.time())


def meta_inc(k: str, n: int = 1):
    db.execute("INSERT INTO meta(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=v+?", (k, n, n))
    db.commit()


def meta_get(k: str) -> int:
    row = db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return row["v"] if row else 0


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


def add(uid: int, **kw):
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


def is_pro(uid: int) -> bool:
    row = db.execute("SELECT pro_until FROM users WHERE id=?", (uid,)).fetchone()
    return bool(row and row["pro_until"] > now())


def chat_premium(chat_id: int) -> bool:
    row = db.execute("SELECT premium_until FROM chats WHERE id=?", (chat_id,)).fetchone()
    return bool(row and row["premium_until"] > now())


def off_set(row) -> set:
    return set(filter(None, (row["off"] or "").split(",")))


def save_chat_info(chat):
    cfg(chat.id)
    db.execute("UPDATE chats SET title=?, username=? WHERE id=?",
               (chat.title or "", chat.username or "", chat.id))
    db.commit()


# ======================= O'YIN =======================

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
        self.started = time.time()
        self.warned = False
        self.notified: set = set()
        self.new_night()

    def new_night(self):
        self.mafia_votes: dict[int, int] = {}
        self.heal = None
        self.heal_by = None
        self.protect = None
        self.maniac_target = None
        self.maniac_by = None
        self.check = None
        self.guard = None
        self.watch = None

    def alive(self, role: str | None = None):
        return [u for u, p in self.players.items()
                if p["alive"] and (role is None or p["role"] == role)]

    def alive_mafia(self):
        return [u for u in self.alive() if self.players[u]["role"] in MAFIA_TEAM]

    def name(self, uid: int) -> str:
        p = self.players[uid]
        badge = "⭐ " if p.get("pro") else ""
        return f'{badge}<a href="tg://user?id={uid}">{html.escape(p["name"])}</a>'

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
            text="⏭ O'tkazib yuborish", callback_data=f"{prefix}:{g.chat_id}:0"))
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


def composition(g: Game, alive_only: bool = False) -> str:
    ps = [p for p in g.players.values() if p["alive"] or not alive_only]
    cnt = Counter(p["role"] for p in ps)
    m = sum(cnt[r] for r in MAFIA_TEAM)
    k = cnt["maniac"]
    mp = ", ".join(f"{ROLES[r][0]} - {cnt[r]}" for r in ("mafia", "don", "lawyer") if cnt[r])
    cp = ", ".join(f"{ROLES[r][0]} - {cnt[r]}" for r in CIVIL_ROLES if cnt[r])
    text = f"🕴 <b>Mafiya jamoasi - {m}</b>\n{mp}\n\n🏡 <b>Tinch aholilar - {len(ps) - m - k}</b>\n{cp}"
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
        roles.append("king")
    if c["maniac"] and n >= 9:
        roles.append("maniac")
    if n >= 11:
        roles.append("watcher")
    roles += ["civil"] * (n - len(roles))
    for u, r in zip(ids, roles):
        g.players[u]["role"] = r

    # sotib olingan rol kartalari
    for u in ids:
        pr = user(u)["pending_role"]
        if pr and pr in roles:
            if g.players[u]["role"] != pr:
                holder = next((h for h in ids if g.players[h]["role"] == pr
                               and not user(h)["pending_role"]), None)
                if not holder:
                    continue
                g.players[holder]["role"] = g.players[u]["role"]
                g.players[u]["role"] = pr
            upd(u, pending_role=None)

    # buyumlar (profilda OFF qilinmagan bo'lsa ishlatiladi)
    for u in ids:
        row = user(u)
        off = off_set(row)
        if row["shield"] > 0 and "shield" not in off:
            add(u, shield=-1)
            g.players[u]["shield"] = True
        if row["vote_shield"] > 0 and "vote_shield" not in off:
            add(u, vote_shield=-1)
            g.players[u]["vshield"] = True
        if row["fake"] > 0 and "fake" not in off:
            add(u, fake=-1)
            g.players[u]["fake"] = True

    g.started = time.time()
    mafia_ids = [u for u in ids if g.players[u]["role"] in MAFIA_TEAM]
    for u in ids:
        r = g.players[u]["role"]
        text = f"Sizning rolingiz: <b>{ROLES[r][0]}</b>\n{ROLES[r][1]}"
        if g.players[u].get("shield"):
            text += "\n🛡 Himoyangiz faol."
        if g.players[u].get("vshield"):
            text += "\n🗳 Ovoz himoyangiz faol."
        if g.players[u].get("fake"):
            text += "\n📄 Soxta hujjatingiz faol."
        if r in MAFIA_TEAM and len(mafia_ids) > 1:
            text += "\n\nMafiya jamoasi:\n" + "\n".join(
                f"{ROLES[g.players[x]['role']][0]} — {g.name(x)}" for x in mafia_ids)
        await safe_send(u, text)
        await asyncio.sleep(0.05)
    await bot.send_message(
        g.chat_id,
        f"🎬 <b>O'yin boshlandi!</b>\n\n<b>Tirik o'yinchilar:</b>\n{g.roster()}\n\n"
        f"{composition(g)}\n\nJami: {n}\n"
        "Rollar shaxsiy xabarda yuborildi.")


def visitors_of(g: Game, t: int) -> list:
    v = [voter for voter, tgt in g.mafia_votes.items() if tgt == t]
    if g.heal == t and g.heal_by:
        v.append(g.heal_by)
    if g.maniac_target == t and g.maniac_by:
        v.append(g.maniac_by)
    if g.check and g.check[1] == t:
        v.append(g.check[0])
    if g.guard and g.guard[1] == t:
        v.append(g.guard[0])
    out = []
    for x in v:
        if x not in out and x != t:
            out.append(x)
    return out


async def night(g: Game):
    g.new_night()
    g.state = "night"
    hints = []
    if g.alive("don"):
        hints.append("🎩 Don navbatdagi qurbonini tanlamoqda...")
    elif g.alive_mafia():
        hints.append("🕴 Mafiya navbatdagi qurbonini tanlamoqda...")
    for rr, tx in (("lawyer", "⚖️ Advokat mafiyani himoyalamoqda..."),
                   ("doctor", "👨‍⚕️ Doktor kimnidir qutqarishga shoshilmoqda..."),
                   ("commissar", "🕵️ Komissar tekshiruv o'tkazmoqda..."),
                   ("guard", "🛡 Soqchi kimnidir qo'riqlamoqda..."),
                   ("watcher", "👁 Kuzatuvchi derazadan qarab turibdi..."),
                   ("maniac", "🔪 Kimdir qorong'ida sayr qilmoqda...")):
        if g.alive(rr):
            hints.append(tx)
    await bot.send_message(
        g.chat_id,
        f"🌙 <b>{g.round}-kecha.</b> Shahar uxlaydi.\n\n" + "\n".join(hints))
    al = g.alive()
    mteam = set(g.alive_mafia())
    sends = []
    for u in al:
        r = g.players[u]["role"]
        others = [x for x in al if x != u]
        if r in MAFIA_TEAM:
            sends.append(safe_send(u, "🕴 Kimni o'ldiramiz?",
                                   reply_markup=kb_for(g, "n", [x for x in al if x not in mteam])))
        if r == "lawyer":
            sends.append(safe_send(u, "⚖️ Kimni himoya qilasiz?",
                                   reply_markup=kb_for(g, "p", list(mteam))))
        elif r == "doctor":
            sends.append(safe_send(u, "👨‍⚕️ Kimni qutqarasiz?",
                                   reply_markup=kb_for(g, "n", [x for x in al if x != g.last_heal])))
        elif r == "maniac":
            sends.append(safe_send(u, "🔪 Kimni o'ldirasiz?", reply_markup=kb_for(g, "n", others)))
        elif r == "commissar":
            sends.append(safe_send(u, "🕵️ Kimni tekshirasiz?", reply_markup=kb_for(g, "n", others)))
        elif r == "guard":
            sends.append(safe_send(u, "🛡 Kimni qo'riqlaysiz?", reply_markup=kb_for(g, "n", others)))
        elif r == "watcher":
            sends.append(safe_send(u, "👁 Kimning uyini kuzatasiz?", reply_markup=kb_for(g, "n", others)))
    await asyncio.gather(*sends)

    for _ in range(g.cfg["night"]):
        await asyncio.sleep(1)
        done = (
            len(g.mafia_votes) >= len(mteam)
            and (g.heal is not None or not g.alive("doctor"))
            and (g.maniac_target is not None or not g.alive("maniac"))
            and (g.check is not None or not g.alive("commissar"))
            and (g.protect is not None or not g.alive("lawyer"))
            and (g.guard is not None or not g.alive("guard"))
            and (g.watch is not None or not g.alive("watcher"))
        )
        if done:
            break
    g.state = "resolve"

    # mafiya nishoni
    mt = None
    if g.mafia_votes:
        w: Counter = Counter()
        for voter, tgt in g.mafia_votes.items():
            w[tgt] += 1.5 if g.players[voter]["role"] == "don" else 1
        best = max(w.values())
        mt = random.choice([t for t, v in w.items() if v == best])

    lines = []
    dead = []
    for t in {x for x in (mt, g.maniac_target) if x}:
        if t == g.heal:
            lines.append("💉 Doktor kimnidir o'limdan qutqarib qoldi!")
        elif g.players[t].get("shield"):
            g.players[t]["shield"] = False
            lines.append("🛡 Kimdir himoya vositasi tufayli omon qoldi!")
        else:
            gd = g.guard
            if gd and gd[1] == t and gd[0] != t and g.players[gd[0]]["alive"]:
                g.players[gd[0]]["alive"] = False
                dead.append(gd[0])
                lines.append("🛡 Soqchi o'z jonini fido qilib, kimnidir qutqardi!")
            elif g.players[t]["alive"]:
                g.players[t]["alive"] = False
                dead.append(t)
    g.last_heal = g.heal

    text = f"☀️ <b>{g.round}-tong otdi.</b>\n"
    if dead:
        for t in dead:
            text += f"💀 Bu kecha {g.name(t)} o'ldirildi. U — {ROLES[g.players[t]['role']][0]} edi.\n"
    elif not lines:
        text += "Bu kecha hech kim o'lmadi.\n"
    text += "\n".join(lines)
    await bot.send_message(g.chat_id, text)

    # komissar natijasi
    if g.check:
        cu, tgt = g.check
        p = g.players[tgt]
        is_mafia = (p["role"] in ("mafia", "lawyer") and tgt != g.protect
                    and not p.get("fake"))
        res = "🕴 MAFIYA" if is_mafia else "✅ Mafiya emas"
        await safe_send(cu, f"🕵️ Tekshiruv natijasi: {html.escape(p['name'])} — {res}")

    # kuzatuvchi natijasi
    if g.watch:
        wu, tgt = g.watch
        if g.players[wu]["alive"]:
            vs = visitors_of(g, tgt)
            tname = html.escape(g.players[tgt]["name"])
            if vs:
                who = ", ".join(html.escape(g.players[x]["name"]) for x in vs)
                await safe_send(wu, f"👁 {tname} uyiga kechasi kelganlar: {who}")
            else:
                await safe_send(wu, f"👁 {tname} uyiga kechasi hech kim kelmadi.")


async def day(g: Game):
    g.votes = {}
    g.state = "day"
    al = g.alive()
    await bot.send_message(
        g.chat_id,
        f"🗣 Muhokama va ovoz berish ({g.cfg['day']} soniya). Kimni osamiz?\n"
        f"\n<b>Tirik o'yinchilar:</b>\n{g.roster()}\n\n{composition(g, True)}\n\nJami: {len(al)}",
        reply_markup=kb_for(g, "v", al, skip=True))
    for _ in range(g.cfg["day"]):
        await asyncio.sleep(1)
        if len(g.votes) >= len(g.alive()):
            break
    g.state = "resolve"
    real: Counter = Counter()
    skips = 0
    for voter, t in g.votes.items():
        w = 2 if g.players[voter]["role"] == "king" else 1
        if t:
            real[t] += w
        else:
            skips += w
    if not real:
        return await bot.send_message(g.chat_id, "Hech kim ovoz bermadi. Hech kim osilmadi.")
    tally = "\n".join(f"• {g.name(t)} — {n}" for t, n in real.most_common())
    top = real.most_common()
    if (len(top) > 1 and top[0][1] == top[1][1]) or skips >= top[0][1]:
        return await bot.send_message(
            g.chat_id, f"📊 Ovozlar:\n{tally}\n\nOvozlar teng yoki o'tkazildi. Hech kim osilmadi.")
    victim = top[0][0]
    if g.players[victim].get("vshield"):
        g.players[victim]["vshield"] = False
        return await bot.send_message(
            g.chat_id,
            f"📊 Ovozlar:\n{tally}\n\n🗳 {g.name(victim)} ovoz himoyasi tufayli osilmadi!")
    g.players[victim]["alive"] = False
    await bot.send_message(
        g.chat_id,
        f"📊 Ovozlar:\n{tally}\n\n⚖️ {g.name(victim)} osildi. "
        f"U — {ROLES[g.players[victim]['role']][0]} edi.")


async def finish(g: Game, win: str):
    meta_inc("games")
    db.execute("UPDATE chats SET games=games+1 WHERE id=?", (g.chat_id,))
    db.commit()
    premium = chat_premium(g.chat_id)
    titles = {
        "civil": "👨‍🌾 Tinch aholi g'alaba qildi!",
        "mafia": "🕴 Mafiya g'alaba qildi!",
        "maniac": "🔪 Manyak g'alaba qildi!",
        "draw": "🤝 Durang!",
    }
    win_lines, other_lines = [], []
    for u, p in g.players.items():
        won = win != "draw" and team_of(p["role"]) == win
        coins = (40 if won else 10) + (10 if p["alive"] else 0)
        if p.get("pro"):
            coins = int(coins * 1.5)
        if premium:
            coins = int(coins * 1.5)
        add(u, games=1, wins=1 if won else 0, coins=coins)
        line = (f"{g.num(u)}. {g.name(u)} — {ROLES[p['role']][0]}"
                f"{'' if p['alive'] else ' 💀'} (+{coins}💵)")
        (win_lines if won else other_lines).append(line)
    mins = max(1, int((time.time() - g.started) / 60))
    text = f"🏁 <b>O'yin tugadi!</b>\n<b>{titles[win]}</b>\n"
    if win_lines:
        text += "\n🏆 <b>G'oliblar:</b>\n" + "\n".join(win_lines) + "\n"
    if other_lines:
        text += "\n<b>Qolgan o'yinchilar:</b>\n" + "\n".join(other_lines) + "\n"
    text += f"\nO'yin: {mins} minut davom etdi"
    if premium:
        text += "\n🌟 Premium guruh: mukofot +50%"
    await bot.send_message(g.chat_id, text)


def reg_text(g: Game) -> str:
    names = ", ".join(g.name(u) for u in g.players) or "—"
    return ("🎲 <b>Ro'yxatga olish davom etmoqda</b>\nRo'yxatdan o'tgan o'yinchilar:\n\n"
            f"{names}\n\nJami: {len(g.players)}\n\n"
            f"⏱ {g.cfg['reg']} soniya. Kamida {MIN_PLAYERS} o'yinchi kerak. Erta boshlash: /startgame")


async def update_reg(g: Game):
    if not g.reg_msg:
        return
    try:
        await bot.edit_message_text(
            reg_text(g), chat_id=g.chat_id, message_id=g.reg_msg, reply_markup=g.join_kb)
    except Exception:
        pass


async def unpin_reg(g: Game):
    if g.reg_msg and not g.unpinned:
        g.unpinned = True
        try:
            await bot.unpin_chat_message(g.chat_id, g.reg_msg)
        except Exception:
            pass


async def run_game(g: Game):
    try:
        try:
            await asyncio.wait_for(g.start_event.wait(), g.cfg["reg"])
        except asyncio.TimeoutError:
            pass
        await unpin_reg(g)
        if len(g.players) < MIN_PLAYERS:
            await bot.send_message(
                g.chat_id, f"😕 O'yinchilar yetarli emas (kamida {MIN_PLAYERS}). Bekor qilindi.")
            return
        g.state = "play"
        await assign_roles(g)
        while True:
            g.round += 1
            await night(g)
            w = winner(g)
            if not w:
                await day(g)
                w = winner(g)
            if not w and g.round >= MAX_ROUNDS:
                w = "draw"
            if w:
                await finish(g, w)
                break
    except asyncio.CancelledError:
        pass
    except Exception:
        logging.exception("O'yin xatosi")
        try:
            await bot.send_message(
                g.chat_id, "⚠️ Xatolik yuz berdi, o'yin to'xtatildi. /game bilan qayta boshlang.")
        except Exception:
            pass
    finally:
        await unpin_reg(g)
        if games.get(g.chat_id) is g:
            games.pop(g.chat_id, None)


# ======================= BUYRUQLAR =======================

HELP = (
    "🎭 <b>Mafia bot</b>\n\n"
    "<b>Guruhda:</b>\n/game — o'yin boshlash\n/startgame — erta boshlash\n"
    "/leave — ro'yxatdan chiqish\n/stop — o'yinni to'xtatish\n/settings — sozlamalar (admin)\n"
    "/giveaway 100 — sovg'a o'yini\n/donate 5 — guruhga olmos sovg'a qilish\n"
    "/premium — guruhni premium qilish (admin)\n\n"
    "<b>Hamma joyda:</b>\n/profile — profil\n/top — reyting\n/top_groups — top guruhlar\n"
    "/group — premium guruhlar\n/dokon — do'kon\n/pro — Pro obuna\n/name — Pro nom\n"
    "/bonus — kunlik bonus\n/send 50 — dollar yuborish (xabarga javob qilib)\n"
    "/give 2 — olmos sovg'a qilish (xabarga javob qilib)\n/roles — rollar\n/id — ID ingiz"
)


@dp.message(Command("game"), F.chat.type.in_(GROUP))
async def cmd_game(m: Message):
    if not m.from_user:
        return
    if m.chat.id in games:
        return await m.reply("Bu guruhda o'yin allaqachon boshlangan.")
    user(m.from_user.id, m.from_user.full_name)
    save_chat_info(m.chat)
    g = Game(m.chat.id, m.from_user.id)
    games[m.chat.id] = g
    me = await bot.get_me()
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(
        text="🎮 O'yinga qo'shilish", url=f"https://t.me/{me.username}?start=j{m.chat.id}"))
    g.join_kb = kb.as_markup()
    msg = await m.answer(reg_text(g), reply_markup=g.join_kb)
    g.reg_msg = msg.message_id
    try:
        await bot.pin_chat_message(m.chat.id, msg.message_id, disable_notification=True)
    except Exception:
        pass
    try:
        await m.delete()
    except Exception:
        pass
    g.task = asyncio.create_task(run_game(g))


@dp.message(CommandStart(), F.chat.type == "private")
async def cmd_start(m: Message, command: CommandObject):
    u = m.from_user
    row = user(u.id, u.full_name)
    arg = command.args or ""
    if not arg.startswith("j"):
        return await m.answer(HELP)
    try:
        chat_id = int(arg[1:])
    except ValueError:
        return
    g = games.get(chat_id)
    if not g or g.state != "reg":
        return await m.answer("Ro'yxat yopilgan yoki o'yin yo'q.")
    if u.id in g.players:
        return await m.answer("Siz allaqachon ro'yxatdasiz ✅")
    if len(g.players) >= MAX_PLAYERS:
        return await m.answer("O'yin to'lgan.")
    pro = row["pro_until"] > now()
    shown = row["pro_name"] if pro and row["pro_name"] else u.full_name
    g.players[u.id] = {"name": shown, "role": None, "alive": True, "pro": pro}
    await m.answer("Ro'yxatga qo'shildingiz ✅ Guruhga qayting.")
    await update_reg(g)


@dp.message(Command("help"))
async def cmd_help(m: Message):
    await m.answer(HELP)


@dp.message(Command("lang"))
async def cmd_lang(m: Message):
    await m.answer("🌐 Hozircha faqat o'zbek tili mavjud. Rus tili keyingi yangilanishda qo'shiladi.")


@dp.message(Command("roles"))
async def cmd_roles(m: Message):
    text = "📋 <b>Rollar</b>\n\n" + "\n\n".join(
        f"<b>{v[0]}</b>\n{v[1]}" for v in ROLES.values())
    await m.answer(text)


@dp.message(Command("startgame"), F.chat.type.in_(GROUP))
async def cmd_startgame(m: Message):
    g = games.get(m.chat.id)
    if g and g.state == "reg":
        g.start_event.set()


@dp.message(Command("leave"), F.chat.type.in_(GROUP))
async def cmd_leave(m: Message):
    g = games.get(m.chat.id)
    if g and g.state == "reg" and m.from_user and g.players.pop(m.from_user.id, None):
        await m.reply(f"Ro'yxatdan chiqdingiz. Qoldi: {len(g.players)}")
        await update_reg(g)


@dp.message(Command("stop"), F.chat.type.in_(GROUP))
async def cmd_stop(m: Message):
    g = games.get(m.chat.id)
    if not g or not m.from_user:
        return
    if m.from_user.id != g.owner and not await is_admin(m.chat.id, m.from_user.id):
        return await m.reply("O'yinni faqat boshlagan odam yoki admin to'xtata oladi.")
    if g.task:
        g.task.cancel()
    games.pop(m.chat.id, None)
    await m.answer("🛑 O'yin to'xtatildi.")


# ---------------- Profil ----------------

ITEM_ICON = {"shield": "🛡", "vote_shield": "🗳", "fake": "📄"}


def profile_text(u, full_name: str) -> str:
    off = off_set(u)
    pro = u["pro_until"] > now()
    pro_line = f"⭐ Pro: {(u['pro_until'] - now()) // 86400 + 1} kun qoldi" if pro else "⭐ Pro: yo'q"
    st = lambda k: "ON" if k not in off else "OFF"
    role = ROLES[u["pending_role"]][0] if u["pending_role"] else "—"
    return (
        f"👤 <b>Profil</b>\n\n🆔 ID: <code>{u['id']}</code>\n"
        f"Ism: <b>{html.escape(full_name)}</b>\n{pro_line}\n\n"
        f"💵 Dollar: {u['coins']}\n💎 Olmos: {u['diamonds']}\n\n"
        f"🛡 Himoya: {u['shield']} ta ({st('shield')})\n"
        f"🗳 Ovoz himoyasi: {u['vote_shield']} ta ({st('vote_shield')})\n"
        f"📄 Soxta hujjat: {u['fake']} ta ({st('fake')})\n\n"
        f"🎴 Keyingi o'yindagi rol: {role}\n\n"
        f"🎮 Jami o'yinlar: {u['games']}\n🏆 G'alabalar: {u['wins']}")


def profile_kb(u):
    off = off_set(u)
    kb = InlineKeyboardBuilder()
    kb.row(*[InlineKeyboardButton(
        text=f"{ITEM_ICON[k]} - {'🟢 ON' if k not in off else '🔴 OFF'}",
        callback_data=f"t:{k}") for k in ITEM_ICON])
    kb.row(InlineKeyboardButton(text="⭐ Pro obuna", callback_data="m:pro"),
           InlineKeyboardButton(text="🌟 Premium guruhlar", callback_data="m:pg"))
    kb.row(InlineKeyboardButton(text="🛒 Do'kon", callback_data="m:shop"),
           InlineKeyboardButton(text="💎 Olmos sotib olish", callback_data="m:olmos"))
    kb.row(InlineKeyboardButton(text="🏆 Top guruhlar", callback_data="m:tg"))
    links = []
    if OWNER_LINK:
        links.append(InlineKeyboardButton(text="👤 Bot egasi", url=OWNER_LINK))
    if NEWS_LINK:
        links.append(InlineKeyboardButton(text="📰 Yangiliklar", url=NEWS_LINK))
    if links:
        kb.row(*links)
    return kb.as_markup()


@dp.message(Command("profile"))
async def cmd_profile(m: Message):
    if not m.from_user:
        return
    u = user(m.from_user.id, m.from_user.full_name)
    await m.answer(profile_text(u, m.from_user.full_name), reply_markup=profile_kb(u))


@dp.callback_query(F.data.startswith("t:"))
async def cb_toggle(c: CallbackQuery):
    key = c.data[2:]
    if key not in ITEM_ICON:
        return await c.answer()
    u = user(c.from_user.id, c.from_user.full_name)
    off = off_set(u)
    off.symmetric_difference_update({key})
    upd(c.from_user.id, off=",".join(sorted(off)))
    u = user(c.from_user.id)
    await safe_edit(c.message, profile_text(u, c.from_user.full_name), profile_kb(u))
    await c.answer()


@dp.message(Command("top"))
async def cmd_top(m: Message):
    rows = db.execute(
        "SELECT name, wins, games FROM users ORDER BY wins DESC, games ASC LIMIT 10").fetchall()
    if not rows or rows[0]["games"] == 0:
        return await m.answer("Hali reyting yo'q.")
    medals = ["🥇", "🥈", "🥉"]
    text = "🏆 <b>Top 10</b>\n\n" + "\n".join(
        f"{medals[i] if i < 3 else str(i + 1) + '.'} {html.escape(r['name'] or '?')} — "
        f"{r['wins']} g'alaba / {r['games']} o'yin" for i, r in enumerate(rows))
    await m.answer(text)


@dp.message(Command("bonus"))
async def cmd_bonus(m: Message):
    if not m.from_user:
        return
    u = user(m.from_user.id, m.from_user.full_name)
    t = now()
    left = u["last_bonus"] + 86400 - t
    if left > 0:
        return await m.answer(f"⏳ Keyingi bonus: {left // 3600} soat {left % 3600 // 60} daqiqadan keyin.")
    k = 2 if u["pro_until"] > t else 1
    add(m.from_user.id, coins=50 * k, diamonds=k)
    upd(m.from_user.id, last_bonus=t)
    await m.answer(f"🎁 Kunlik bonus: +{50 * k} 💵 va +{k} 💎" + (" (Pro ×2)" if k == 2 else ""))


@dp.message(Command("id"))
async def cmd_id(m: Message):
    if m.from_user:
        await m.reply(f"Sizning ID: <code>{m.from_user.id}</code>\nChat ID: <code>{m.chat.id}</code>")


# ---------------- Pul o'tkazish va sovg'alar ----------------

async def transfer(m: Message, command: CommandObject, col: str, sym: str):
    rp = m.reply_to_message
    if not m.from_user or not rp or not rp.from_user:
        return await m.reply("Odam xabariga javob qilib yozing, masalan: /send 50")
    to = rp.from_user
    if to.id == m.from_user.id or to.is_bot:
        return await m.reply("Bu odamga yuborib bo'lmaydi.")
    parts = (command.args or "").split()
    if not parts or not parts[0].isdigit() or int(parts[0]) < 1:
        return await m.reply("Miqdorni yozing, masalan: /send 50")
    amount = int(parts[0])
    if len(parts) > 1 and parts[1].lower() in ("olmos", "almaz"):
        col, sym = "diamonds", "💎"
    me = user(m.from_user.id, m.from_user.full_name)
    if me[col] < amount:
        return await m.reply("Mablag' yetarli emas.")
    user(to.id, to.full_name)
    add(m.from_user.id, **{col: -amount})
    add(to.id, **{col: amount})
    await m.reply(f"✅ {html.escape(to.full_name)} ga {amount}{sym} yuborildi.")


@dp.message(Command("send"))
async def cmd_send(m: Message, command: CommandObject):
    await transfer(m, command, "coins", "💵")


@dp.message(Command("give", "giveto"))
async def cmd_give(m: Message, command: CommandObject):
    await transfer(m, command, "diamonds", "💎")


GIVEAWAYS: dict[int, dict] = {}


async def finish_giveaway(chat_id: int):
    await asyncio.sleep(60)
    gw = GIVEAWAYS.pop(chat_id, None)
    if not gw:
        return
    if not gw["players"]:
        add(gw["owner"], coins=gw["amount"])
        text = "🎁 Sovg'a o'yini tugadi: hech kim qatnashmadi, sovrin egasiga qaytarildi."
    else:
        win = random.choice(list(gw["players"]))
        user(win)
        add(win, coins=gw["amount"])
        text = (f'🎁 Sovg\'a o\'yini tugadi!\nG\'olib: <a href="tg://user?id={win}">'
                f'{html.escape(gw["players"][win])}</a> — {gw["amount"]}💵')
    await safe_send(chat_id, text)


@dp.message(Command("giveaway"), F.chat.type.in_(GROUP))
async def cmd_giveaway(m: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if not m.from_user or not arg.isdigit() or int(arg) < 10:
        return await m.reply("Foydalanish: /giveaway 100 (kamida 10 dollar)")
    amount = int(arg)
    if m.chat.id in GIVEAWAYS:
        return await m.reply("Bu guruhda sovg'a o'yini allaqachon ketyapti.")
    me = user(m.from_user.id, m.from_user.full_name)
    if me["coins"] < amount:
        return await m.reply("Mablag' yetarli emas.")
    add(m.from_user.id, coins=-amount)
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="🎁 Qatnashish", callback_data=f"gw:{m.chat.id}"))
    GIVEAWAYS[m.chat.id] = {"owner": m.from_user.id, "amount": amount, "players": {}}
    await m.answer(
        f"🎁 <b>Sovg'a o'yini!</b>\nSovrin: {amount}💵\n60 soniya ichida tugmani bosing.",
        reply_markup=kb.as_markup())
    asyncio.create_task(finish_giveaway(m.chat.id))


@dp.callback_query(F.data.startswith("gw:"))
async def cb_giveaway(c: CallbackQuery):
    gw = GIVEAWAYS.get(int(c.data[3:]))
    if not gw:
        return await c.answer("Sovg'a o'yini tugagan.", show_alert=True)
    if c.from_user.id == gw["owner"]:
        return await c.answer("Siz tashkilotchisiz.", show_alert=True)
    user(c.from_user.id, c.from_user.full_name)
    gw["players"][c.from_user.id] = c.from_user.full_name
    await c.answer(f"Qatnashyapsiz ✅ ({len(gw['players'])} kishi)")


@dp.message(Command("donate"), F.chat.type.in_(GROUP))
async def cmd_donate(m: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if not m.from_user or not arg.isdigit() or int(arg) < 1:
        return await m.reply("Foydalanish: /donate 5 (guruh reytingiga olmos sovg'a qilish)")
    amount = int(arg)
    me = user(m.from_user.id, m.from_user.full_name)
    if me["diamonds"] < amount:
        return await m.reply("Olmos yetarli emas.")
    save_chat_info(m.chat)
    add(m.from_user.id, diamonds=-amount)
    db.execute("UPDATE chats SET donated=donated+? WHERE id=?", (amount, m.chat.id))
    db.commit()
    await m.reply(f"💎 {html.escape(m.from_user.full_name)} guruhga {amount} olmos sovg'a qildi. "
                  "Guruh reytingi oshdi!")


# ---------------- Guruhlar: premium va reyting ----------------

async def show_top_groups(msg):
    rows = db.execute(
        "SELECT title, games, donated FROM chats WHERE title != '' "
        "ORDER BY games + donated * 5 DESC LIMIT 10").fetchall()
    if not rows:
        return await msg.answer("Hali guruhlar reytingi yo'q.")
    medals = ["🥇", "🥈", "🥉"]
    text = "🏆 <b>Top guruhlar</b>\n\n" + "\n".join(
        f"{medals[i] if i < 3 else str(i + 1) + '.'} {html.escape(r['title'])} — "
        f"{r['games']} o'yin, {r['donated']}💎" for i, r in enumerate(rows))
    await msg.answer(text)


async def show_premium_groups(msg):
    rows = db.execute(
        "SELECT title, username, games FROM chats WHERE premium_until>? "
        "ORDER BY games DESC LIMIT 10", (now(),)).fetchall()
    if not rows:
        return await msg.answer(
            f"🌟 Hozircha premium guruh yo'q.\nGuruhingizni premium qilish: guruhda /premium "
            f"({PREMIUM_COST}💎 / {PREMIUM_DAYS} kun). Premium guruhda mukofotlar +50%.")
    kb = InlineKeyboardBuilder()
    for r in rows:
        if r["username"]:
            kb.row(InlineKeyboardButton(
                text=f"🌟 {r['title'][:40]} · {r['games']} o'yin", url=f"https://t.me/{r['username']}"))
    text = "🌟 <b>Premium guruhlar</b>\n\n" + "\n".join(
        f"• {html.escape(r['title'] or '?')} — {r['games']} o'yin" for r in rows)
    await msg.answer(text, reply_markup=kb.as_markup())


@dp.message(Command("top_groups"))
async def cmd_top_groups(m: Message):
    await show_top_groups(m)


@dp.message(Command("group"))
async def cmd_group(m: Message):
    await show_premium_groups(m)


@dp.message(Command("premium"), F.chat.type.in_(GROUP))
async def cmd_premium(m: Message):
    if not m.from_user or not await is_admin(m.chat.id, m.from_user.id):
        return await m.reply("Faqat guruh adminlari.")
    me = user(m.from_user.id, m.from_user.full_name)
    if me["diamonds"] < PREMIUM_COST:
        return await m.reply(f"Premium uchun {PREMIUM_COST}💎 kerak. Sizda {me['diamonds']}💎.")
    save_chat_info(m.chat)
    add(m.from_user.id, diamonds=-PREMIUM_COST)
    row = cfg(m.chat.id)
    until = max(row["premium_until"], now()) + PREMIUM_DAYS * 86400
    db.execute("UPDATE chats SET premium_until=? WHERE id=?", (until, m.chat.id))
    db.commit()
    await m.reply(f"🌟 Guruh {PREMIUM_DAYS} kunga premium bo'ldi! O'yin mukofotlari +50%.")


# ---------------- Pro obuna va to'lovlar (Telegram Stars) ----------------

async def show_pro(msg, tu):
    u = user(tu.id, tu.full_name)
    pro = u["pro_until"] > now()
    status = (f"✅ Faol, {(u['pro_until'] - now()) // 86400 + 1} kun qoldi" if pro else "❌ Faol emas")
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=f"⭐ Pro olish — {PRO_STARS} ⭐ / {PRO_DAYS} kun",
                                callback_data="pb:pro"))
    await msg.answer(
        f"⭐ <b>Pro obuna</b>\nHolat: {status}\n\n"
        "Imkoniyatlar:\n• ⭐ belgi ismingiz yonida\n• /name — o'z nomingiz o'yinda\n"
        "• O'yin mukofotlari +50%\n• Kunlik bonus ×2\n"
        "• O'yinda qatnashmasangiz ham guruhda yoza olasiz", reply_markup=kb.as_markup())


async def show_olmos(msg):
    kb = InlineKeyboardBuilder()
    for k, (n, stars) in OLMOS_PACKS.items():
        kb.row(InlineKeyboardButton(text=f"💎 {n} olmos — {stars} ⭐", callback_data=f"pb:{k}"))
    await msg.answer("💎 <b>Olmos sotib olish</b>\nTelegram Stars (⭐) bilan to'lanadi.",
                     reply_markup=kb.as_markup())


@dp.message(Command("pro"))
async def cmd_pro(m: Message):
    if m.from_user:
        await show_pro(m, m.from_user)


@dp.message(Command("name"))
async def cmd_name(m: Message, command: CommandObject):
    if not m.from_user:
        return
    u = user(m.from_user.id, m.from_user.full_name)
    if u["pro_until"] <= now():
        return await m.reply("Bu faqat Pro uchun. /pro")
    txt = (command.args or "").strip()[:24]
    if not txt:
        return await m.reply("Foydalanish: /name Yangi nom")
    upd(m.from_user.id, pro_name=txt)
    await m.reply(f"✅ O'yinda nomingiz: {html.escape(txt)}")


@dp.callback_query(F.data.startswith("pb:"))
async def cb_pay(c: CallbackQuery):
    key = c.data[3:]
    if key == "pro":
        title, desc, stars = "Pro obuna", f"{PRO_DAYS} kunlik Pro obuna", PRO_STARS
    elif key in OLMOS_PACKS:
        n, stars = OLMOS_PACKS[key]
        title, desc = f"{n} olmos", f"{n} dona olmos"
    else:
        return await c.answer()
    try:
        await bot.send_invoice(
            chat_id=c.from_user.id, title=title, description=desc, payload=key,
            currency="XTR", prices=[LabeledPrice(label=title, amount=stars)], provider_token="")
    except Exception:
        logging.exception("Invoice yuborib bo'lmadi")
        return await c.answer("Avval botga shaxsiy chatda /start bosing.", show_alert=True)
    await c.answer()


@dp.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@dp.message(F.successful_payment)
async def on_paid(m: Message):
    sp = m.successful_payment
    uid = m.from_user.id
    user(uid, m.from_user.full_name)
    payload = sp.invoice_payload
    db.execute("INSERT INTO payments(uid, payload, stars, ts, charge) VALUES(?,?,?,?,?)",
               (uid, payload, sp.total_amount, now(), sp.telegram_payment_charge_id))
    db.commit()
    if payload == "pro":
        row = user(uid)
        until = max(row["pro_until"], now()) + PRO_DAYS * 86400
        upd(uid, pro_until=until)
        await m.answer(f"⭐ Pro faollashtirildi! {PRO_DAYS} kunga. Rahmat!")
    elif payload in OLMOS_PACKS:
        n = OLMOS_PACKS[payload][0]
        add(uid, diamonds=n)
        await m.answer(f"💎 {n} olmos hisobingizga qo'shildi. Rahmat!")


# ---------------- Do'kon ----------------

ITEMS = {
    "shield": ("🛡 Himoya", "coins", 150, "Tunda hujumdan bir marta saqlaydi (1 o'yin)."),
    "vote_shield": ("🗳 Ovoz himoyasi", "diamonds", 1, "Kunduzgi osishdan bir marta saqlaydi (1 o'yin)."),
    "fake": ("📄 Soxta hujjat", "coins", 200, "Komissar sizni tinch aholi deb ko'radi (1 o'yin)."),
    "r_don": ("🎴 Don kartasi", "diamonds", 5, "Keyingi o'yinda Don bo'lasiz (rol bo'lsa)."),
    "r_lawyer": ("🎴 Advokat kartasi", "diamonds", 4, "Keyingi o'yinda Advokat bo'lasiz (rol bo'lsa)."),
    "r_doctor": ("🎴 Doktor kartasi", "diamonds", 3, "Keyingi o'yinda Doktor bo'lasiz."),
    "r_commissar": ("🎴 Komissar kartasi", "diamonds", 4, "Keyingi o'yinda Komissar bo'lasiz (rol bo'lsa)."),
    "r_maniac": ("🎴 Manyak kartasi", "diamonds", 5, "Keyingi o'yinda Manyak bo'lasiz (rol bo'lsa)."),
    "reset": ("♻️ Statistikani tiklash", "coins", RESET_COST, "O'yinlar va g'alabalar sonini nolga tushiradi."),
    "ex": ("💱 Almashtirish", "coins", 300, "300 dollarni 1 olmosga almashtiradi."),
}


def shop_text(u) -> str:
    parts = [f"🛒 <b>Do'kon</b>\n💵 {u['coins']}   💎 {u['diamonds']}"]
    for title, cur, price, desc in ITEMS.values():
        parts.append(f"{title} — {price}{'💵' if cur == 'coins' else '💎'}\n<i>{desc}</i>")
    return "\n\n".join(parts)


def shop_kb():
    kb = InlineKeyboardBuilder()
    for k, (title, cur, price, _) in ITEMS.items():
        sym = "💵" if cur == "coins" else "💎"
        kb.row(InlineKeyboardButton(text=f"{title} — {price}{sym}", callback_data=f"b:{k}"))
    return kb.as_markup()


async def show_shop(msg, tu):
    u = user(tu.id, tu.full_name)
    await msg.answer(shop_text(u), reply_markup=shop_kb())


@dp.message(Command("shop", "dokon"))
async def cmd_shop(m: Message):
    if m.from_user:
        await show_shop(m, m.from_user)


@dp.callback_query(F.data.startswith("b:"))
async def cb_buy(c: CallbackQuery):
    key = c.data[2:]
    if key not in ITEMS:
        return await c.answer()
    uid = c.from_user.id
    u = user(uid, c.from_user.full_name)
    title, cur, price, _ = ITEMS[key]
    if u[cur] < price:
        return await c.answer("Mablag' yetarli emas.", show_alert=True)
    if key.startswith("r_"):
        if u["pending_role"]:
            return await c.answer("Sizda allaqachon rol kartasi bor.", show_alert=True)
        upd(uid, pending_role=key[2:])
    elif key == "ex":
        add(uid, diamonds=1)
    elif key == "reset":
        upd(uid, games=0, wins=0)
    else:
        add(uid, **{key: 1})
    add(uid, **{cur: -price})
    u = user(uid)
    await c.answer("✅ Sotib olindi!", show_alert=True)
    await safe_edit(c.message, shop_text(u), shop_kb())


@dp.callback_query(F.data.startswith("m:"))
async def cb_menu(c: CallbackQuery):
    key = c.data[2:]
    if key == "shop":
        await show_shop(c.message, c.from_user)
    elif key == "pro":
        await show_pro(c.message, c.from_user)
    elif key == "olmos":
        await show_olmos(c.message)
    elif key == "tg":
        await show_top_groups(c.message)
    elif key == "pg":
        await show_premium_groups(c.message)
    await c.answer()


# ---------------- Guruh sozlamalari ----------------

CYCLES = {"reg": [30, 60, 90, 120], "night": [30, 40, 60, 90], "day": [30, 45, 60, 90]}
TOGGLES = ("maniac", "lawyer", "don", "mute")


async def is_admin(chat_id: int, uid: int) -> bool:
    try:
        mem = await bot.get_chat_member(chat_id, uid)
        return mem.status in ("creator", "administrator")
    except Exception:
        return False


def settings_kb(chat_id: int):
    c = cfg(chat_id)
    on = lambda k: "✅" if c[k] else "❌"
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text=f"⏱ Ro'yxat: {c['reg']}s", callback_data="s:reg"))
    kb.row(InlineKeyboardButton(text=f"🌙 Tun: {c['night']}s", callback_data="s:night"))
    kb.row(InlineKeyboardButton(text=f"☀️ Kun: {c['day']}s", callback_data="s:day"))
    kb.row(InlineKeyboardButton(text=f"🔪 Manyak: {on('maniac')}", callback_data="s:maniac"))
    kb.row(InlineKeyboardButton(text=f"⚖️ Advokat: {on('lawyer')}", callback_data="s:lawyer"))
    kb.row(InlineKeyboardButton(text=f"🎩 Don: {on('don')}", callback_data="s:don"))
    kb.row(InlineKeyboardButton(text=f"🔇 Yozish cheklovi: {on('mute')}", callback_data="s:mute"))
    return kb.as_markup()


@dp.message(Command("settings"), F.chat.type.in_(GROUP))
async def cmd_settings(m: Message):
    if not m.from_user or not await is_admin(m.chat.id, m.from_user.id):
        return await m.reply("Faqat adminlar.")
    await m.answer("⚙️ <b>Sozlamalar</b> (bosib o'zgartiring)", reply_markup=settings_kb(m.chat.id))


@dp.callback_query(F.data.startswith("s:"))
async def cb_settings(c: CallbackQuery):
    chat_id = c.message.chat.id
    if not await is_admin(chat_id, c.from_user.id):
        return await c.answer("Faqat adminlar.", show_alert=True)
    key = c.data[2:]
    cur = cfg(chat_id)
    if key in CYCLES:
        opts = CYCLES[key]
        new = opts[(opts.index(cur[key]) + 1) % len(opts)] if cur[key] in opts else opts[0]
    elif key in TOGGLES:
        new = 0 if cur[key] else 1
    else:
        return await c.answer()
    db.execute(f"UPDATE chats SET {key}=? WHERE id=?", (new, chat_id))
    db.commit()
    await safe_edit(c.message, "⚙️ <b>Sozlamalar</b> (bosib o'zgartiring)", settings_kb(chat_id))
    await c.answer()


# ---------------- O'yin tugmalari ----------------

@dp.callback_query(F.data.startswith(("n:", "p:")))
async def cb_night(c: CallbackQuery):
    kind, chat_id, target = c.data.split(":")
    g = games.get(int(chat_id))
    uid, target = c.from_user.id, int(target)
    if (not g or g.state != "night" or uid not in g.players
            or not g.players[uid]["alive"] or target not in g.players
            or not g.players[target]["alive"]):
        return await c.answer("Hozir mumkin emas.", show_alert=True)
    role = g.players[uid]["role"]
    if kind == "p":
        if role != "lawyer":
            return await c.answer()
        g.protect = target
    elif role in MAFIA_TEAM:
        g.mafia_votes[uid] = target
    elif role == "doctor":
        if target == g.last_heal:
            return await c.answer("Ketma-ket bir odamni emas.", show_alert=True)
        g.heal = target
        g.heal_by = uid
    elif role == "maniac":
        g.maniac_target = target
        g.maniac_by = uid
    elif role == "guard":
        if target == uid:
            return await c.answer("O'zingizni emas.", show_alert=True)
        g.guard = (uid, target)
    elif role == "watcher":
        if target == uid:
            return await c.answer("O'zingizni emas.", show_alert=True)
        g.watch = (uid, target)
    elif role == "commissar":
        if g.check:
            return await c.answer("Bu kecha tekshirib bo'ldingiz.", show_alert=True)
        g.check = (uid, target)
    else:
        return await c.answer()
    await safe_edit(c.message, f"Tanlandi: {html.escape(g.players[target]['name'])}")
    await c.answer()


@dp.callback_query(F.data.startswith("v:"))
async def cb_vote(c: CallbackQuery):
    _, chat_id, target = c.data.split(":")
    g = games.get(int(chat_id))
    uid, target = c.from_user.id, int(target)
    if (not g or g.state != "day" or uid not in g.players
            or not g.players[uid]["alive"]):
        return await c.answer("Siz ovoz bera olmaysiz.", show_alert=True)
    if target and (target not in g.players or not g.players[target]["alive"]):
        return await c.answer()
    g.votes[uid] = target
    await c.answer("Ovoz qabul qilindi ✅")


# ======================= ADMIN PANEL =======================

ADMIN_ONLY = F.from_user.id.in_(ADMIN_IDS)

ADMIN_HELP = (
    "📖 <b>Admin buyruqlari</b>\n\n"
    "/addmoney ID 100 — dollar qo'shish (ayirish: -100)\n"
    "/addmoney ID 5 olmos — olmos qo'shish\n"
    "/giveall 50 yoki /giveall 2 olmos — hammaga ulashish\n"
    "/addpro ID 30 — Pro berish (kun)\n"
    "/setpremium CHAT_ID 30 — guruhga premium (kun)\n"
    "/user ID — foydalanuvchi ma'lumoti\n"
    "/ban ID — bloklash, /unban ID — blokdan chiqarish\n"
    "/broadcast matn — barcha foydalanuvchi va guruhlarga xabar\n"
    "(xabarga javob qilib /broadcast yozsangiz, o'sha xabar yuboriladi)\n"
    "/stopgame CHAT_ID — guruhdagi o'yinni to'xtatish\n"
    "/refund USER_ID CHARGE_ID — Stars to'lovini qaytarish\n\n"
    "ID o'rniga odam xabariga javob qilib ham yozish mumkin."
)


class BanMiddleware(BaseMiddleware):
    async def __call__(self, handler, event, data):
        u = getattr(event, "from_user", None)
        if u and u.id in BANNED and u.id not in ADMIN_IDS:
            return None
        return await handler(event, data)


dp.message.outer_middleware(BanMiddleware())
dp.callback_query.outer_middleware(BanMiddleware())


def stats_text() -> str:
    u = db.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(coins),0) c, COALESCE(SUM(diamonds),0) d FROM users"
    ).fetchone()
    ch = db.execute("SELECT COUNT(*) n FROM chats").fetchone()["n"]
    pro = db.execute("SELECT COUNT(*) n FROM users WHERE pro_until>?", (now(),)).fetchone()["n"]
    stars = db.execute("SELECT COALESCE(SUM(stars),0) s FROM payments").fetchone()["s"]
    return (f"👥 Foydalanuvchilar: {u['n']}\n💬 Guruhlar: {ch}\n⭐ Pro: {pro}\n"
            f"🎮 O'ynalgan o'yinlar: {meta_get('games')}\n▶️ Hozir ketayotgan: {len(games)}\n"
            f"💵 Jami dollar: {u['c']}\n💎 Jami olmos: {u['d']}\n"
            f"🌟 Jami Stars tushumi: {stars}\n🚫 Bloklangan: {len(BANNED)}")


def admin_kb():
    kb = InlineKeyboardBuilder()
    kb.row(InlineKeyboardButton(text="📊 Statistika", callback_data="a:stats"),
           InlineKeyboardButton(text="🏆 Boylar", callback_data="a:rich"))
    kb.row(InlineKeyboardButton(text="📖 Buyruqlar", callback_data="a:help"))
    return kb.as_markup()


def parse_target(m: Message, args: list):
    if m.reply_to_message and m.reply_to_message.from_user:
        return m.reply_to_message.from_user.id, args
    if args and args[0].lstrip("-").isdigit():
        return int(args[0]), args[1:]
    return None, args


@dp.message(Command("admin"), ADMIN_ONLY)
async def cmd_admin(m: Message):
    await m.answer("🛠 <b>Admin panel</b>\n\n" + stats_text(), reply_markup=admin_kb())


@dp.message(Command("admin"))
async def cmd_admin_denied(m: Message):
    await m.reply("Bu buyruq faqat bot egasi uchun.")


@dp.callback_query(F.data.startswith("a:"), ADMIN_ONLY)
async def cb_admin(c: CallbackQuery):
    key = c.data[2:]
    if key == "stats":
        text = "🛠 <b>Admin panel</b>\n\n" + stats_text()
    elif key == "rich":
        rows = db.execute("SELECT name, coins, diamonds FROM users ORDER BY coins DESC LIMIT 10").fetchall()
        text = "🏆 <b>Eng boylar</b>\n\n" + "\n".join(
            f"{i + 1}. {html.escape(r['name'] or '?')} — {r['coins']}💵 {r['diamonds']}💎"
            for i, r in enumerate(rows))
    else:
        text = ADMIN_HELP
    await safe_edit(c.message, text, admin_kb())
    await c.answer()


@dp.message(Command("addmoney"), ADMIN_ONLY)
async def cmd_addmoney(m: Message, command: CommandObject):
    uid, rest = parse_target(m, (command.args or "").split())
    if uid is None or not rest or not rest[0].lstrip("-").isdigit():
        return await m.reply("Foydalanish: /addmoney ID 100 yoki /addmoney ID 5 olmos")
    amount = int(rest[0])
    if len(rest) > 1 and rest[1].lower() in ("olmos", "almaz"):
        col, sym = "diamonds", "💎"
    else:
        col, sym = "coins", "💵"
    if not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
        return await m.reply("Bunday foydalanuvchi bazada yo'q (u botni ishga tushirmagan).")
    db.execute(f"UPDATE users SET {col}=MAX({col}+?, 0) WHERE id=?", (amount, uid))
    db.commit()
    await m.reply(f"✅ {uid}: {amount:+d}{sym}. Hozir: {user(uid)[col]}{sym}")


@dp.message(Command("giveall"), ADMIN_ONLY)
async def cmd_giveall(m: Message, command: CommandObject):
    parts = (command.args or "").split()
    if not parts or not parts[0].isdigit() or int(parts[0]) < 1:
        return await m.reply("Foydalanish: /giveall 50 yoki /giveall 2 olmos")
    amount = int(parts[0])
    if len(parts) > 1 and parts[1].lower() in ("olmos", "almaz"):
        col, sym = "diamonds", "💎"
    else:
        col, sym = "coins", "💵"
    db.execute(f"UPDATE users SET {col}={col}+?", (amount,))
    db.commit()
    await m.reply(f"🎁 Hammaga {amount}{sym} berildi.")


@dp.message(Command("addpro"), ADMIN_ONLY)
async def cmd_addpro(m: Message, command: CommandObject):
    uid, rest = parse_target(m, (command.args or "").split())
    if uid is None or not rest or not rest[0].isdigit():
        return await m.reply("Foydalanish: /addpro ID 30")
    if not db.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone():
        return await m.reply("Bunday foydalanuvchi bazada yo'q.")
    row = user(uid)
    upd(uid, pro_until=max(row["pro_until"], now()) + int(rest[0]) * 86400)
    await m.reply(f"⭐ {uid} ga {rest[0]} kunlik Pro berildi.")


@dp.message(Command("setpremium"), ADMIN_ONLY)
async def cmd_setpremium(m: Message, command: CommandObject):
    parts = (command.args or "").split()
    if len(parts) < 2 or not parts[0].lstrip("-").isdigit() or not parts[1].isdigit():
        return await m.reply("Foydalanish: /setpremium CHAT_ID 30")
    chat_id = int(parts[0])
    row = cfg(chat_id)
    db.execute("UPDATE chats SET premium_until=? WHERE id=?",
               (max(row["premium_until"], now()) + int(parts[1]) * 86400, chat_id))
    db.commit()
    await m.reply(f"🌟 {chat_id} guruhiga {parts[1]} kunlik premium berildi.")


@dp.message(Command("user"), ADMIN_ONLY)
async def cmd_user(m: Message, command: CommandObject):
    uid, _ = parse_target(m, (command.args or "").split())
    row = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone() if uid else None
    if not row:
        return await m.reply("Foydalanuvchi topilmadi. Foydalanish: /user ID")
    ban = "ha" if uid in BANNED else "yo'q"
    pro = "ha" if row["pro_until"] > now() else "yo'q"
    await m.reply(
        f"👤 {html.escape(row['name'] or '?')} (<code>{uid}</code>)\n"
        f"🎮 {row['games']} o'yin, 🏆 {row['wins']} g'alaba\n"
        f"💵 {row['coins']}   💎 {row['diamonds']}\n⭐ Pro: {pro}\n🚫 Bloklangan: {ban}")


@dp.message(Command("ban"), ADMIN_ONLY)
async def cmd_ban(m: Message, command: CommandObject):
    uid, _ = parse_target(m, (command.args or "").split())
    if uid is None or uid in ADMIN_IDS:
        return await m.reply("Foydalanish: /ban ID")
    db.execute("INSERT OR IGNORE INTO banned(id) VALUES(?)", (uid,))
    db.commit()
    BANNED.add(uid)
    await m.reply(f"🚫 {uid} bloklandi.")


@dp.message(Command("unban"), ADMIN_ONLY)
async def cmd_unban(m: Message, command: CommandObject):
    uid, _ = parse_target(m, (command.args or "").split())
    if uid is None:
        return await m.reply("Foydalanish: /unban ID")
    db.execute("DELETE FROM banned WHERE id=?", (uid,))
    db.commit()
    BANNED.discard(uid)
    await m.reply(f"✅ {uid} blokdan chiqarildi.")


@dp.message(Command("stopgame"), ADMIN_ONLY)
async def cmd_stopgame(m: Message, command: CommandObject):
    arg = (command.args or "").strip()
    if not arg.lstrip("-").isdigit():
        return await m.reply("Foydalanish: /stopgame CHAT_ID")
    g = games.pop(int(arg), None)
    if not g:
        return await m.reply("Bu chatda o'yin yo'q.")
    if g.task:
        g.task.cancel()
    await m.reply("🛑 O'yin to'xtatildi.")


@dp.message(Command("refund"), ADMIN_ONLY)
async def cmd_refund(m: Message, command: CommandObject):
    parts = (command.args or "").split()
    if len(parts) < 2 or not parts[0].isdigit():
        return await m.reply("Foydalanish: /refund USER_ID CHARGE_ID")
    try:
        await bot.refund_star_payment(user_id=int(parts[0]), telegram_payment_charge_id=parts[1])
        await m.reply("✅ Stars qaytarildi.")
    except Exception as e:
        await m.reply(f"Xato: {html.escape(str(e))}")


async def do_broadcast(m: Message, text, src):
    ids = [r[0] for r in db.execute("SELECT id FROM users").fetchall()]
    ids += [r[0] for r in db.execute("SELECT id FROM chats").fetchall()]
    status = await m.reply(f"📢 Yuborilmoqda: {len(ids)} ta...")
    ok = bad = 0
    for cid in ids:
        try:
            if src:
                await bot.copy_message(cid, m.chat.id, src.message_id)
            else:
                await bot.send_message(cid, text)
            ok += 1
        except Exception:
            bad += 1
        await asyncio.sleep(0.06)
    try:
        await status.edit_text(f"📢 Tugadi. Yetkazildi: {ok}, yetmadi: {bad}")
    except Exception:
        pass


@dp.message(Command("broadcast"), ADMIN_ONLY)
async def cmd_broadcast(m: Message, command: CommandObject):
    src = m.reply_to_message
    if not src and not command.args:
        return await m.reply("Foydalanish: /broadcast matn yoki xabarga javob qilib /broadcast")
    asyncio.create_task(do_broadcast(m, command.args, src))


@dp.callback_query(F.data.startswith("a:"))
async def cb_admin_denied(c: CallbackQuery):
    await c.answer("Faqat bot egasi uchun.", show_alert=True)


# ======================= GURUHDA YOZISH NAZORATI =======================
# O'yin vaqtida: o'lgan yoki qatnashmayotganlar yoza olmaydi (Pro bundan mustasno),
# tunda esa tirik o'yinchilar ham. Buning uchun botda "Xabarlarni o'chirish" huquqi kerak.

ADMIN_CACHE: dict = {}


async def is_admin_cached(chat_id: int, uid: int) -> bool:
    key, t = (chat_id, uid), time.time()
    hit = ADMIN_CACHE.get(key)
    if hit and t - hit[0] < 300:
        return hit[1]
    res = await is_admin(chat_id, uid)
    ADMIN_CACHE[key] = (t, res)
    return res


@dp.message(F.chat.type.in_(GROUP))
async def moderate(m: Message):
    g = games.get(m.chat.id)
    if (not g or g.state == "reg" or not g.cfg.get("mute")
            or not m.from_user or m.from_user.is_bot or m.sender_chat):
        return
    uid = m.from_user.id
    p = g.players.get(uid)
    alive = bool(p and p["alive"])
    if alive and g.state != "night":
        return
    if not alive and is_pro(uid):
        return
    if await is_admin_cached(m.chat.id, uid):
        return
    try:
        await m.delete()
    except Exception:
        if not g.warned:
            g.warned = True
            await safe_send(m.chat.id, "⚠️ Botda xabarlarni o'chirish huquqi yo'q. "
                                       "Adminlikda «Xabarlarni o'chirish» ruxsatini bering.")
        return
    if (m.chat.id, uid) not in g.notified:
        g.notified.add((m.chat.id, uid))
        who = "Tunda yozish mumkin emas." if alive else (
            "Siz hozir o'yinda qatnashmayapsiz, shuning uchun yozolmaysiz. Keyingi o'yinga qo'shiling. "
            "Pro bo'lsangiz yoza olasiz (/pro).")
        await safe_send(uid, f"🔇 {who}")


@dp.error()
async def on_error(event):
    logging.error("Update xatosi: %s", event.exception, exc_info=event.exception)
    return True


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not bot:
        raise SystemExit("BOT_TOKEN o'rnatilmagan.")
    try:
        await bot.set_my_commands([
            BotCommand(command="game", description="🎮 O'yin boshlash"),
            BotCommand(command="startgame", description="⏩ O'yinni erta boshlash"),
            BotCommand(command="leave", description="🚪 Ro'yxatdan chiqish"),
            BotCommand(command="stop", description="🛑 O'yinni to'xtatish"),
            BotCommand(command="settings", description="⚙️ Sozlamalar (admin)"),
            BotCommand(command="profile", description="👤 Profil"),
            BotCommand(command="top", description="🏆 Reyting"),
            BotCommand(command="top_groups", description="🏆 Top guruhlar"),
            BotCommand(command="group", description="🌟 Premium guruhlar"),
            BotCommand(command="dokon", description="🛒 Do'kon"),
            BotCommand(command="pro", description="⭐ Pro obuna"),
            BotCommand(command="name", description="🏷 Pro nom"),
            BotCommand(command="bonus", description="🎁 Kunlik bonus"),
            BotCommand(command="send", description="💵 Dollar yuborish"),
            BotCommand(command="give", description="💎 Olmos sovg'a qilish"),
            BotCommand(command="giveaway", description="🎉 Sovg'a o'yini"),
            BotCommand(command="donate", description="💎 Guruhga olmos"),
            BotCommand(command="roles", description="📋 Rollar"),
            BotCommand(command="lang", description="🌐 Til"),
            BotCommand(command="help", description="📖 Yordam"),
        ])
    except Exception:
        logging.exception("Buyruqlar ro'yxatini o'rnatib bo'lmadi")
    while True:
        try:
            await dp.start_polling(
                bot, allowed_updates=["message", "callback_query", "pre_checkout_query"])
            break
        except Exception:
            logging.exception("Polling to'xtadi, 5 soniyadan keyin qayta ishga tushadi")
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
