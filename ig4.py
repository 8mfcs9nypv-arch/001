import os
import sys
import json
import random
import string
import asyncio
import logging
import urllib.request

import aiohttp
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler, ContextTypes,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ig4-hunter")

ADMIN_ID = 8859502441

IG_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/122.0.0.0 Safari/537.36"),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
SEM = asyncio.Semaphore(3)
TIMEOUT = aiohttp.ClientTimeout(total=15)

LETTERS = string.ascii_lowercase
DIGITS = string.digits
ALNUM = LETTERS + DIGITS

def looks_pretty(name: str) -> bool:
    if len(set(name)) == 1:
        return False
    if any(name[i] == name[i+1] == name[i+2] for i in range(len(name)-2)):
        return False
    if sum(c.isalpha() for c in name) < 2:
        return False
    bad = ["qwx", "zxq", "vvv", "xxx", "000", "111"]
    if any(b in name for b in bad):
        return False
    return True

def gen_candidates(n: int, charset: str = "alnum", pretty: bool = True) -> list[str]:
    pool = {
        "letters": LETTERS,
        "alnum": ALNUM,
        "mix": LETTERS + DIGITS + "_",
    }.get(charset, ALNUM)
    seen = set()
    out = []
    attempts = 0
    while len(out) < n and attempts < n * 50:
        attempts += 1
        name = "".join(random.choice(pool) for _ in range(4))
        if name in seen:
            continue
        seen.add(name)
        if pretty and not looks_pretty(name):
            continue
        out.append(name)
    return out

async def check_username(session: aiohttp.ClientSession, username: str, retries: int = 2) -> dict:
    username = username.strip().lower().lstrip("@")
    if not username or len(username) > 30:
        return {"username": username, "status": "invalid", "http": None}

    url = f"https://www.instagram.com/{username}/"
    for attempt in range(retries + 1):
        async with SEM:
            try:
                async with session.get(url, headers=IG_HEADERS, timeout=TIMEOUT,
                                       allow_redirects=False) as r:
                    code = r.status
                    if code == 200:
                        body = await r.text(errors="ignore")
                        not_found = (
                            "Page Not Found" in body
                            or ('content="Instagram"' in body
                                and '"userInteractionCount"' not in body)
                        )
                        return {"username": username,
                                "status": "free" if not_found else "taken",
                                "http": code}
                    if code == 404:
                        return {"username": username, "status": "free", "http": code}
                    if code in (429, 403) and attempt < retries:
                        await asyncio.sleep(2 ** attempt + random.random())
                        continue
                    return {"username": username, "status": "unknown", "http": code}
            except (asyncio.TimeoutError, aiohttp.ClientError) as e:
                if attempt < retries:
                    await asyncio.sleep(2 ** attempt + random.random())
                    continue
                return {"username": username, "status": "unknown",
                        "http": type(e).__name__}
    return {"username": username, "status": "unknown", "http": "retries_exhausted"}

async def scan(names: list[str], on_progress=None) -> dict:
    free, taken, unknown = [], 0, 0
    async with aiohttp.ClientSession() as session:
        for i, name in enumerate(names):
            r = await check_username(session, name)
            if r["status"] == "free":
                free.append(name)
            elif r["status"] == "taken":
                taken += 1
            else:
                unknown += 1
            if on_progress and (i + 1) % 10 == 0:
                await on_progress(i + 1, len(names), len(free))
    return {"free": free, "taken": taken, "unknown": unknown}

def chunk_lines(items: list[str], per: int = 20) -> list[str]:
    chunks = []
    for i in range(0, len(items), per):
        chunks.append("\n".join(f"`@{x}`" for x in items[i:i+per]))
    return chunks

async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = (
        "*IG 4-CH — صياد يوزرات إنستقرام*\n"
        "────────────────────\n"
        "يبحث عن يوزرات 4 خانات غير مستخدمة.\n\n"
        "*الأوامر:*\n"
        "`/gen 30` — يولد ويفحص 30 يوزر عشوائي\n"
        "`/gen 50 letters` — حروف فقط\n"
        "`/gen 50 alnum` — حروف + أرقام (افتراضي)\n"
        "`/gen 50 mix` — حروف + أرقام + `_`\n"
        "`/gen 50 alnum nopretty` — بدون فلتر الجمال\n\n"
        "⚠️ مساحة 4 خانات شبه مشبعة — النتائج قليلة وطبيعية.\n\n"
        "© 001 · جميع الحقوق محفوظة"
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("ابدأ 20", callback_data="quick20"),
        InlineKeyboardButton("ابدأ 50", callback_data="quick50"),
    ]])
    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=kb)

async def cmd_gen(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    args = ctx.args or []
    n = 20
    charset = "alnum"
    pretty = True
    for a in args:
        if a.isdigit():
            n = min(int(a), 200)
        elif a in ("letters", "alnum", "mix"):
            charset = a
        elif a == "nopretty":
            pretty = False

    msg = await update.effective_message.reply_text(
        f"⏳ توليد {n} مرشح ({charset}{'، جميل' if pretty else ''})...")

    candidates = gen_candidates(n, charset, pretty)
    if not candidates:
        await msg.edit_text("ما قدر يولّد مرشحات — جرّب `nopretty`.")
        return

    await msg.edit_text(f"🔍 فحص {len(candidates)} يوزر... (بطيء بقصد)")

    async def progress(done, total, found):
        try:
            await msg.edit_text(
                f"🔍 فحص... {done}/{total} · وُجد {found} متاح")
        except Exception:
            pass

    result = await scan(candidates, progress)

    header = (f"*النتيجة*\n"
              f"متاح: {len(result['free'])} · مأخوذ: {result['taken']} · "
              f"غير معروف: {result['unknown']}\n"
              f"────────────────────\n")
    if not result["free"]:
        await msg.edit_text(
            header + "_ما لقى ولا يوزر متاح في هذه الدفعة._\n\n"
            "جرّب `mix` أو `nopretty` أو زد العدد.",
            parse_mode="Markdown")
        return

    chunks = chunk_lines(result["free"])
    await msg.edit_text(header + chunks[0] + "\n\n© 001 · جميع الحقوق محفوظة",
                        parse_mode="Markdown")
    for c in chunks[1:]:
        await update.effective_message.reply_text(c + "\n\n© 001 · جميع الحقوق محفوظة",
                                                  parse_mode="Markdown")

async def on_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    n = 20 if q.data == "quick20" else 50
    ctx.args = [str(n)]
    await cmd_gen(update, ctx)

async def on_error(update: object, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("handler error: %s", ctx.error, exc_info=ctx.error)
    try:
        await ctx.bot.send_message(ADMIN_ID,
            f"⚠️ `{type(ctx.error).__name__}: {ctx.error}`", parse_mode="Markdown")
    except Exception:
        pass

def preflight() -> str:
    missing = []
    for mod, pkg in [("telegram", "python-telegram-bot"),
                     ("aiohttp", "aiohttp")]:
        try:
            __import__(mod)
        except ImportError:
            missing.append(pkg)
    if missing:
        print(f"[预检失败] 缺依赖: {', '.join(missing)}")
        sys.exit(1)

    token = os.environ.get("BOT_TOKEN")
    if not token or ":" not in token or len(token) < 30:
        print("[预检失败] BOT_TOKEN 未设置或格式可疑")
        sys.exit(1)

    try:
        with urllib.request.urlopen(
            f"https://api.telegram.org/bot{token}/getMe", timeout=10) as r:
            data = json.loads(r.read())
        if not data.get("ok"):
            print(f"[预检失败] token 被拒: {data}")
            sys.exit(1)
        print(f"[预检通过] @{data['result']['username']}")
    except Exception as e:
        print(f"[预检失败] {e}")
        sys.exit(1)
    return token

def main():
    token = preflight()
    app = Application.builder().token(token).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("gen", cmd_gen))
    app.add_handler(CallbackQueryHandler(on_callback, pattern="^(quick20|quick50)$"))
    app.add_error_handler(on_error)
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == "__main__":
    main()
