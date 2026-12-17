# -*- coding: utf-8 -*-
"""Проверка сторожа: бот на паузе, если хозяина (dev) нет на сервере.

Запуск: python check_guard.py
"""
import asyncio
import os
import sys
import tempfile
import types

import storage

storage.DATA_DIR = os.path.join(tempfile.mkdtemp(prefix="guard_check_"), "data")

import discord  # noqa: E402
import guard as guard_mod  # noqa: E402

failed = 0


def check(name, cond, extra=""):
    global failed
    print(f"{'OK  ' if cond else 'FAIL'} {name}" + (f"  {extra}" if extra else ""))
    if not cond:
        failed += 1


class _Role:
    def __init__(self, rid, name):
        self.id = rid
        self.name = name


class _Member:
    def __init__(self, roles):
        self.roles = roles


class _Resp:
    def __init__(self, status=404, reason="Not Found"):
        self.status = status
        self.reason = reason


class _Guild:
    def __init__(self, member=None, error=None):
        self.member = member
        self.error = error
        self.calls = 0

    async def fetch_member(self, uid):
        self.calls += 1
        if self.error is not None:
            raise self.error
        if self.member is None:
            raise discord.NotFound(_Resp(), "Unknown Member")
        return self.member


class _Bot:
    def __init__(self, guild):
        self.guild = guild

    def get_guild(self, gid):
        return self.guild


class _InterResp:
    def __init__(self):
        self.sent = []

    async def send_message(self, content=None, **kw):
        self.sent.append((content, kw))


class _Inter:
    def __init__(self, command=None):
        self.response = _InterResp()
        self.command = command


def _inter(name=None):
    return _Inter(types.SimpleNamespace(name=name) if name else None)


def _reset():
    storage.save("guard.json", {})


# ── Выключен без OWNER_ID ────────────────────────────────────────────────────
_reset()
g0 = guard_mod.Guard(_Bot(_Guild()), guild_id=1, owner_id=0)
check("guard disabled without owner", not g0.enabled)
check("guard disabled check is None", asyncio.run(g0.check_once()) is None)
check("guard disabled status", "выключен" in g0.status_line())
check("guard disabled no state file", storage.load("guard.json", {}) == {})

# ── Три промаха подряд = пауза ──────────────────────────────────────────────
_reset()
guild = _Guild(member=None)
bot = _Bot(guild)
g = guard_mod.Guard(bot, guild_id=1, owner_id=5, role_id=0, misses=3)
check("guard enabled", g.enabled)
asyncio.run(g.check_once())
check("guard one miss no pause", g.misses == 1 and not g.paused)
asyncio.run(g.check_once())
check("guard two misses no pause", g.misses == 2 and not g.paused)
asyncio.run(g.check_once())
check("guard third miss pauses", g.paused and g.misses == 3)
check("guard pause reason", "нет на сервере" in g.reason)
check("guard pause saved", storage.load("guard.json", {}).get("paused") is True)
check("guard status paused", "Пауза" in g.status_line())

# ── Пауза переживает рестарт ────────────────────────────────────────────────
g2 = guard_mod.Guard(_Bot(_Guild(member=None)), guild_id=1, owner_id=5, role_id=0)
check("guard pause survives restart", g2.paused and "нет на сервере" in g2.reason)

# ── Вернулся — оживает сам ──────────────────────────────────────────────────
guild.member = _Member([_Role(1, "everyone"), _Role(9, "dev")])
ok = asyncio.run(g.check_once())
check("guard owner back", ok is True)
check("guard unpaused", not g.paused and g.misses == 0 and g.reason == "")
check("guard unpause saved", storage.load("guard.json", {}).get("paused") is False)
check("guard status ok", "на месте" in g.status_line())

# ── На сервере, но роли dev нет ─────────────────────────────────────────────
_reset()
g3 = guard_mod.Guard(
    _Bot(_Guild(member=_Member([_Role(1, "everyone")]))),
    guild_id=1,
    owner_id=5,
    role_id=0,
    misses=2,
)
asyncio.run(g3.check_once())
check("guard no role is a miss", g3.misses == 1 and not g3.paused)
check("guard no role reason", "нет роли dev" in g3.reason)
asyncio.run(g3.check_once())
check("guard no role pauses", g3.paused)
check("guard no role status", "Пауза" in g3.status_line())

# ── Роль по ID и регистр имени ──────────────────────────────────────────────
_reset()
member = _Member([_Role(777, " Dev ")])
g4 = guard_mod.Guard(
    _Bot(_Guild(member=member)), guild_id=1, owner_id=5, role_id=0, misses=3
)
check("guard role by name case-insensitive", g4.has_role(member))
g5 = guard_mod.Guard(
    _Bot(_Guild(member=_Member([_Role(777, "супервизор")]))),
    guild_id=1,
    owner_id=5,
    role_id=777,
    misses=3,
)
check(
    "guard role by id",
    g5.has_role(_Member([_Role(777, "переименовали")])),
)
check("guard role by id negative", not g5.has_role(_Member([_Role(778, "dev")])))

# ── Сетевой сбой не считается промахом ─────────────────────────────────────
_reset()
g6 = guard_mod.Guard(
    _Bot(_Guild(error=discord.HTTPException(_Resp(500, "Server Error"), "boom"))),
    guild_id=1,
    owner_id=5,
    role_id=0,
    misses=2,
)
check("guard network error ignored", asyncio.run(g6.check_once()) is None)
check("guard network error no miss", g6.misses == 0 and not g6.paused)
g6.guild = _Guild(error=asyncio.TimeoutError())
check("guard timeout ignored", asyncio.run(g6.check_once()) is None)
check("guard timeout no miss", g6.misses == 0 and not g6.paused)

# ── Гейт команд ─────────────────────────────────────────────────────────────
g7 = guard_mod.Guard(_Bot(_Guild(member=None)), guild_id=1, owner_id=5, role_id=0, misses=1)
asyncio.run(g7.check_once())
inter = _inter("balance")
allowed = asyncio.run(g7.interaction_check(inter))
check("guard blocks command on pause", allowed is False)
check(
    "guard pause message",
    inter.response.sent and "на паузе" in inter.response.sent[0][0],
    str(inter.response.sent),
)
inter_guard = _inter("guard")
check(
    "guard command still works on pause",
    asyncio.run(g7.interaction_check(inter_guard)) is True,
)
g7.paused = False
check(
    "guard passes commands when running",
    asyncio.run(g7.interaction_check(_inter("balance"))) is True,
)

# ── ID хозяина и роли прошиты в коде ───────────────────────────────────────
_reset()
gd = guard_mod.Guard(_Bot(_Guild(member=None)), guild_id=1)
check(
    "guard default owner id",
    gd.owner_id == 677219386066599938,
    str(gd.owner_id),
)
check(
    "guard default dev role id",
    gd.role_id == 1573687750647881768,
    str(gd.role_id),
)
check("guard default enabled", gd.enabled)
check(
    "guard default role by id",
    gd.has_role(_Member([_Role(1573687750647881768, "переименовали")])),
)
os.environ["OWNER_ID"] = "42"
try:
    ge = guard_mod.Guard(_Bot(_Guild()), guild_id=1)
finally:
    os.environ.pop("OWNER_ID", None)
check("guard env overrides default owner", ge.owner_id == 42, str(ge.owner_id))

# ── Настройки из env ────────────────────────────────────────────────────────
os.environ["GUARD_MINUTES"] = "2"
os.environ["GUARD_MISSES"] = "5"
try:
    g8 = guard_mod.Guard(_Bot(_Guild()), guild_id=1, owner_id=5, role_id=0)
finally:
    os.environ.pop("GUARD_MINUTES", None)
    os.environ.pop("GUARD_MISSES", None)
check("guard env minutes", g8.check_seconds == 120)
check("guard env misses", g8.misses_to_pause == 5)

# ── /guard: команда отвечает статусом ───────────────────────────────────────
_reset()
guild9 = _Guild(member=_Member([_Role(9, "dev")]))
g9 = guard_mod.Guard(_Bot(guild9), guild_id=1, owner_id=5, role_id=0, misses=3)
cog = guard_mod.GuardCog(_Bot(guild9))
cog.guard = g9
inter9 = _inter("guard")
asyncio.run(cog.guard_status.callback(cog, inter9))
check(
    "guard status command replies",
    inter9.response.sent and "на месте" in inter9.response.sent[0][0],
    str(inter9.response.sent),
)

print()
if failed:
    print(f"FAIL: провалов {failed}")
    sys.exit(1)
print("Все проверки сторожа прошли.")
