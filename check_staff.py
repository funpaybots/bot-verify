# -*- coding: utf-8 -*-
"""Проверка стафф-логики верифай-бота без Discord (временная папка data)."""

import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="staff_check_")
sys.path.insert(0, r"C:\Users\tomoe\Downloads\bot-verify")

import storage
storage.DATA_DIR = os.path.join(TMP, "data")

from cogs import staff_core as sc

fails = []


def check(name, cond, extra=""):
    print(("OK   " if cond else "FAIL ") + name + (f"  {extra}" if extra else ""))
    if not cond:
        fails.append(name)


class FakeRole:
    def __init__(self, rid):
        self.id = rid


class FakePerms:
    def __init__(self, admin=False):
        self.administrator = admin
        self.mute_members = admin
        self.move_members = admin
        self.view_channel = admin
        self.connect = admin


class FakeMember:
    def __init__(self, roles=(), admin=False):
        self.roles = [FakeRole(r) for r in roles]
        self.guild_permissions = FakePerms(admin)


class FakeChannel:
    def __init__(self, name):
        self.name = name


# Стафф-роли
check("staff by role", sc.is_staff(FakeMember([sc.STAFF_ROLE_IDS[0]])))
check("staff by admin", sc.is_staff(FakeMember([], admin=True)))
check("guest not staff", not sc.is_staff(FakeMember([123])))

# Проходка по имени
check("passage name", sc.is_passage(FakeChannel("🍑 · Проходка")))
check("passage number", sc.is_passage(FakeChannel("Проходка 2")))
check("not passage", not sc.is_passage(FakeChannel("общий-войс")))

# Настройка монеты
sc.set_settings(777, verify_coin=2, staff_currency="🐾")
check("coin from settings", sc.coin_per_verify(777) == 2)
check("currency from settings", sc.staff_currency(777) == "🐾")
check("coin default", sc.coin_per_verify(999) == sc.DEFAULT_COIN)

# Верификации и лапки
coins, total = sc.add_verify(777, 1)
check("first verify coins", coins == 2 and total == 2)
coins, total = sc.add_verify(777, 1)
check("second verify coins", total == 4)
e = sc.get_entry(777, 1)
check("counters", e["verified_total"] == 2 and e["verified_today"] == 2)

# Сброс дневных счётчиков
e["day"] = "2000-01-01"
e = sc.get_entry(777, 1)
check("daily reset", e["verified_today"] == 0 and e["verified_total"] == 2)

# Время в проходке
sc.voice_start(777, 2)
sc._voice_since[(777, 2)] -= 125  # сделали вид, что сидит 125 секунд
check("live time", 120 <= sc.voice_live(777, 2) <= 130, str(sc.voice_live(777, 2)))
added = sc.voice_stop(777, 2)
e2 = sc.get_entry(777, 2)
check("stop adds time", 120 <= added <= 130 and e2["voice_total"] >= 120, str(added))
check("live after stop", sc.voice_live(777, 2) == 0)
check("double stop safe", sc.voice_stop(777, 2) == 0)

# Статистика за сегодня и за неделю
import datetime as _dt

e2 = sc.get_entry(777, 2)
yesterday = (_dt.date.today() - _dt.timedelta(days=1)).isoformat()
e2["daily"][yesterday] = {"verified": 2, "voice": 300}

v_today, s_today = sc.day_stat(777, 2, 1)
v_week, s_week = sc.day_stat(777, 2, 7)
check("day_stat today", v_today == 0 and 120 <= s_today <= 130, f"{v_today}/{s_today}")
check("week sums yesterday", v_week == 2 and 420 <= s_week <= 440, f"{v_week}/{s_week}")

old_day = (_dt.date.today() - _dt.timedelta(days=90)).isoformat()
e2["daily"][old_day] = {"verified": 50, "voice": 5000}
sc._bump_day(777, 2, "verified")
check("old history pruned", old_day not in e2["daily"])
check("week ignores old", sc.day_stat(777, 2, 7)[0] == 3, str(sc.day_stat(777, 2, 7)[0]))

# Миграция записи старой схемы (без daily)
sc._data().setdefault("888", {})["5"] = {"verified_today": 3, "voice_today": 60}
sc.get_entry(888, 5)
check("legacy migrated", sc.day_stat(888, 5, 1) == (3, 60), str(sc.day_stat(888, 5, 1)))

# Повторный вход не сбрасывает таймер
sc.voice_start(777, 2)
started = sc._voice_since[(777, 2)]
sc.voice_start(777, 2)
check("start idempotent", sc._voice_since[(777, 2)] == started)
sc.voice_stop(777, 2)

# Топ и место
sc.add_verify(777, 3)
sc.add_verify(777, 3)
sc.add_verify(777, 3)
rows = sc.top(777, 10)
ids = [uid for uid, _ in rows]
check("top order", ids[0] == 3 and 1 in ids, str(ids))
check("place of leader", sc.place(777, 3) == 1)
check("place of laggard", sc.place(777, 1) == 2, str(sc.place(777, 1)))

# Выдача/снятие
sc.give(777, 4, 10)
check("give", sc.get_entry(777, 4)["coins"] == 10)
sc.give(777, 4, -100)
check("take floors at zero", sc.get_entry(777, 4)["coins"] == 0)

# ── Магазин ───────────────────────────────────────────────────────────────────
check("role price default", sc.role_price(999) == sc.DEFAULT_ROLE_PRICE)
check("dayoff price default", sc.dayoff_price(999) == sc.DEFAULT_DAYOFF_PRICE)
check("dayoff days default", sc.dayoff_days(999) == sc.DEFAULT_DAYOFF_DAYS)

sc.set_settings(777, staff_role_price=150, staff_dayoff_price=700, staff_dayoff_days=3)
check("role price setting", sc.role_price(777) == 150)
check("dayoff price setting", sc.dayoff_price(777) == 700)
check("dayoff days setting", sc.dayoff_days(777) == 3)

# Списание
sc.give(777, 4, 500)
check("spend ok", sc.spend(777, 4, 200) and sc.get_entry(777, 4)["coins"] == 300)
check("spend too much", not sc.spend(777, 4, 999) and sc.get_entry(777, 4)["coins"] == 300)

# Отгул
check("not on dayoff", not sc.on_dayoff(777, 4))
sc.set_dayoff(777, 4, _dt.datetime.now().timestamp() + 3600)
check("on dayoff", sc.on_dayoff(777, 4))
check("dayoff text", "в" in sc.dayoff_until_str(777, 4), sc.dayoff_until_str(777, 4))

sc.give(777, 5, 10)
sc.set_dayoff(777, 5, _dt.datetime.now().timestamp() - 10)
expired = [uid for uid, _ in sc.expired_dayoffs(777)]
check("expired detected", 5 in expired and 4 not in expired, str(expired))
sc.clear_dayoff(777, 5)
check("clear dayoff", not sc.on_dayoff(777, 5))
check("expired empty after clear", sc.expired_dayoffs(777) == [], str(sc.expired_dayoffs(777)))
sc.clear_dayoff(777, 4)

# voice_drop не пишет время
sc.voice_start(777, 6)
sc._voice_since[(777, 6)] -= 30
sc.voice_drop(777, 6)
check("voice drop no time", sc.voice_live(777, 6) == 0 and sc.get_entry(777, 6)["voice_total"] == 0)

# Сохранение на диск
sc.save_data(force=True)
sc._cache = None
check("persisted coins", sc.get_entry(777, 3)["coins"] == 6, str(sc.get_entry(777, 3)["coins"]))
check("persisted voice", sc.get_entry(777, 2)["voice_total"] >= 120)

# Коги
import cogs.staff as staff_cog
import cogs.verify as verify_cog
import discord

names = {c.name for c in staff_cog.Staff.__cog_app_commands__}
check(
    "staff commands",
    {"staff_stats", "staff_top", "staff_config", "staff_give", "staff_take", "staff_shop"} <= names,
    str(sorted(names)),
)
check("staff setup", callable(staff_cog.setup))
check("verify setup", callable(verify_cog.setup))
check("verify credit imported", verify_cog.add_verify_credit is sc.add_verify)
check("dayoff block helper", callable(verify_cog._dayoff_block))
check("stats guarded", "is_staff" in staff_cog.Staff.staff_stats.callback.__code__.co_names)
check("top guarded", "is_staff" in staff_cog.Staff.staff_top.callback.__code__.co_names)

# Вьюхи магазина собираются
shop_view = staff_cog.ShopView()
check("shop view buttons", len(shop_view.children) == 2, str(len(shop_view.children)))
check("role color view", len(staff_cog.RoleColorView(100).children) == 1)

# Проверка блокировки в отгуле без Discord: подсовываем фейковый interaction
class _FakeUser:
    id = 4
class _FakeGuild:
    id = 777
class _FakeInteraction:
    guild = _FakeGuild()
    user = _FakeUser()

sc.set_dayoff(777, 4, _dt.datetime.now().timestamp() + 3600)
block_msg = verify_cog._dayoff_block(_FakeInteraction())
check("dayoff blocks verify", "отгуле" in block_msg, block_msg[:40])
sc.clear_dayoff(777, 4)
check("no block without dayoff", verify_cog._dayoff_block(_FakeInteraction()) == "")

verify_names = {c.name for c in verify_cog.Verify.__cog_app_commands__}
check("verify commands intact", {"verify", "unverify", "verify_stats", "setup_verify", "post_map", "unmute", "unmute_all", "voice_diag", "mute"} <= verify_names)


# ── Роль новичка и мут в проходке ─────────────────────────────────────────────

class _UVRole:
    def __init__(self, rid, name):
        self.id = rid
        self.name = name


class _UVOverwrite:
    def __init__(self, speak=None):
        self.speak = speak

    def is_empty(self):
        return self.speak is None


class _UVChannel:
    def __init__(self, cid, name):
        self.id = cid
        self.name = name
        self.overwrites = {}
        self.calls = 0

    def overwrites_for(self, target):
        return self.overwrites.setdefault(target, _UVOverwrite())

    async def set_permissions(self, target, overwrite=None, reason=None):
        if overwrite is None:
            self.overwrites.pop(target, None)
        else:
            self.overwrites[target] = overwrite
        self.calls += 1


class _UVGuild:
    def __init__(self, roles, voice_channels=None):
        self.id = 777
        self.roles = roles
        self.voice_channels = voice_channels or []
        self.voice_states = {}


class _UVMember:
    def __init__(self, uid, guild, roles, admin=False):
        self.id = uid
        self.guild = guild
        self.roles = roles
        self.bot = False
        self.guild_permissions = FakePerms(admin)
        self.kw = {}
        self.voice = None

    async def edit(self, **kw):
        self.kw = kw


class _UVVoice:
    def __init__(self, mute=False):
        self.mute = mute


class _UVState:
    def __init__(self, member, mute=False):
        self.member = member
        self.mute = mute


uv_role = _UVRole(900, "🔒 Не верифицирован")
male_role = _UVRole(sc.STAFF_ROLE_IDS[0], "♂")
passage_one = _UVChannel(1001, "🍑 · Проходка")
passage_two = _UVChannel(1002, "🍑 · Проходка 2")
lounge = _UVChannel(1003, "общий-войс")
guild_uv = _UVGuild([uv_role, male_role], [passage_one, passage_two, lounge])

novice = _UVMember(101, guild_uv, [uv_role])
verified = _UVMember(102, guild_uv, [male_role])
admin = _UVMember(104, guild_uv, [uv_role], admin=True)

import asyncio

check("unverified role found", verify_cog._find_unverified_role(guild_uv) is uv_role)

# Мут вешается на роль, а не на человека
done = asyncio.run(verify_cog._sync_passage_overwrites(guild_uv))
check("role overwrite set in passages", done == 2, str(done))
check(
    "role cannot speak in passage",
    passage_one.overwrites.get(uv_role) is not None and passage_one.overwrites[uv_role].speak is False,
)
check("role cannot speak in passage 2", passage_two.overwrites[uv_role].speak is False)
check("role untouched in normal voice", uv_role not in lounge.overwrites)
check("no personal mutes created", novice not in passage_one.overwrites and verified not in passage_one.overwrites)
check("no server mute set", novice.kw == {} and verified.kw == {}, str(novice.kw))

asyncio.run(verify_cog._sync_passage_overwrites(guild_uv))
check("second sync is a no-op", passage_one.calls == 1, str(passage_one.calls))

# Личные запреты от прошлой версии снимаются, ролевой остаётся
passage_one.overwrites[novice] = _UVOverwrite(speak=False)
passage_two.overwrites[novice] = _UVOverwrite(speak=False)
passage_one.overwrites[uv_role] = _UVOverwrite(speak=False)
cleared = asyncio.run(verify_cog._clear_member_overwrites(guild_uv))
check(
    "personal mutes cleared",
    novice not in passage_one.overwrites and novice not in passage_two.overwrites,
    str(cleared),
)
check("role mute survives cleanup", passage_one.overwrites[uv_role].speak is False)

# Серверный мьют снимается
novice.voice = _UVVoice(mute=True)
ok = asyncio.run(verify_cog._unmute_guest(novice))
check("unmute clears server mute", novice.kw.get("mute") is False and ok, str(novice.kw))

# Разовая чистка серверных мьютов: стафф и ботов не трогаем
muted_user = _UVMember(201, guild_uv, [])
muted_user.voice = _UVVoice(mute=True)
muted_admin = _UVMember(202, guild_uv, [uv_role], admin=True)
muted_admin.voice = _UVVoice(mute=True)
bot_member = _UVMember(203, guild_uv, [])
bot_member.bot = True
bot_member.voice = _UVVoice(mute=True)
quiet = _UVMember(204, guild_uv, [male_role])
quiet.voice = _UVVoice(mute=False)
guild_uv.voice_states = {
    m.id: _UVState(m, m.voice.mute) for m in (muted_user, muted_admin, bot_member, quiet)
}
count = asyncio.run(verify_cog._clear_server_mutes(guild_uv))
check(
    "cleanup unmutes regular members and staff",
    count == 2 and muted_user.kw.get("mute") is False and muted_admin.kw.get("mute") is False,
    str(count),
)
check("cleanup skips bots", bot_member.kw == {}, str(bot_member.kw))
check("cleanup skips non-muted", quiet.kw == {}, str(quiet.kw))

# Окно чистки: открывается само и закрывается по сроку
storage.save("settings.json", {})
check("legacy window gone", not hasattr(verify_cog, "_legacy_mute_window_left"))

# ── Ответ на нажатие, когда интеракция протухла (10062) ───────────────────────

class _RespFake:
    def __init__(self, done=False, notfound=False):
        self._done = done
        self.notfound = notfound
        self.edited = None

    def is_done(self):
        return self._done

    async def edit_message(self, **kw):
        if self.notfound:
            raise discord.NotFound.__new__(discord.NotFound)
        self.edited = kw


class _FollowupFake:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = None

    async def send(self, **kw):
        if self.fail:
            raise discord.HTTPException.__new__(discord.HTTPException)
        self.sent = kw


class _MsgFake:
    def __init__(self):
        self.edited = None

    async def edit(self, **kw):
        self.edited = kw


class _InterFake:
    def __init__(self, resp, followup, message=None):
        self.response = resp
        self.followup = followup
        self.message = message


resp = _RespFake()
asyncio.run(verify_cog._safe_respond(_InterFake(resp, _FollowupFake()), content="ok"))
check("respond edits message", resp.edited is not None and resp.edited.get("content") == "ok")

resp = _RespFake(notfound=True)
fu = _FollowupFake()
asyncio.run(verify_cog._safe_respond(_InterFake(resp, fu), content="ok"))
check("respond falls back to followup on 10062", fu.sent is not None, str(fu.sent))

msg = _MsgFake()
asyncio.run(
    verify_cog._safe_respond(
        _InterFake(_RespFake(notfound=True), _FollowupFake(fail=True), msg), content="ok"
    )
)
check("respond falls back to message edit", msg.edited is not None, str(msg.edited))

check(
    "respond never raises",
    asyncio.run(
        verify_cog._safe_respond(
            _InterFake(_RespFake(notfound=True), _FollowupFake(fail=True)), content="x"
        )
    )
    is False,
)

# ── /unmute_all вызывается без падений ────────────────────────────────────────

class _RespCmd:
    def __init__(self):
        self.done = False
        self.msg = None

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kw):
        self.msg = content
        self.done = True

    async def defer(self, **kw):
        self.done = True


class _FollowCmd:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, **kw):
        self.sent.append((content, kw))


class _InterCmd:
    def __init__(self, guild, user, resp, followup):
        self.guild = guild
        self.user = user
        self.response = resp
        self.followup = followup


muted_a = _UVMember(301, guild_uv, [])
muted_a.voice = _UVVoice(mute=True)
guild_uv.voice_states = {muted_a.id: _UVState(muted_a, True)}
staff_user = _UVMember(302, guild_uv, [uv_role], admin=True)
resp_cmd, follow_cmd = _RespCmd(), _FollowCmd()
inter_cmd = _InterCmd(guild_uv, staff_user, resp_cmd, follow_cmd)
cog = verify_cog.Verify(bot=None)
crashed = ""
try:
    asyncio.run(verify_cog.Verify.unmute_all.callback(cog, inter_cmd))
except Exception as exc:  # ловим ровно то, что падало в бою
    crashed = f"{type(exc).__name__}: {exc}"
check("unmute_all runs", crashed == "", crashed)
check("unmute_all unmutes", muted_a.kw.get("mute") is False, str(muted_a.kw))
check(
    "unmute_all reports",
    bool(follow_cmd.sent) and "Снято" in (follow_cmd.sent[0][0] or ""),
    str(follow_cmd.sent),
)

# ── /mute: стафф глушит вручную, авто-чистка это уважает ──────────────────────

class _MuteMember:
    def __init__(self, uid, guild):
        self.id = uid
        self.guild = guild
        self.roles = []
        self.bot = False
        self.guild_permissions = FakePerms(False)
        self.kw = {}
        self.voice = _UVVoice(mute=False)
        self.mention = f"<@{uid}>"
        self.top_role = _TopRole(1)

    async def edit(self, **kw):
        self.kw = kw


class _TopRole:
    def __init__(self, pos):
        self.position = pos
        self.mention = f"<@&{pos}>"

    def __ge__(self, other):
        return self.position >= other.position

    def __lt__(self, other):
        return self.position < other.position


class _MuteGuild:
    def __init__(self):
        self.id = 555
        self.roles = []
        self.voice_channels = []
        self.voice_states = {}
        self.owner_id = 999999
        self.me = type("Me", (), {"guild_permissions": FakePerms(True), "top_role": _TopRole(100)})()


mute_guild = _MuteGuild()
victim = _MuteMember(401, mute_guild)
mute_guild.voice_states = {401: _UVState(victim, True)}

resp_m, follow_m = _RespCmd(), _FollowCmd()
inter_m = _InterCmd(mute_guild, staff_user, resp_m, follow_m)
cog_m = verify_cog.Verify(bot=None)
crashed = ""
try:
    asyncio.run(verify_cog.Verify.mute.callback(cog_m, inter_m, victim, 0, "спам"))
except Exception as exc:
    crashed = f"{type(exc).__name__}: {exc}"
check("mute command runs", crashed == "", crashed)
check("mute sets server mute", victim.kw.get("mute") is True, str(victim.kw))
check("mute remembered", verify_cog._staff_mute_entry(555, 401) is not None)
check("mute reply", bool(resp_m.msg) and "заглушен" in (resp_m.msg or ""), str(resp_m.msg))

# Авто-чистка не снимает мут, поставленный стаффом
asyncio.run(verify_cog._clear_server_mutes(mute_guild))
check("cleanup respects staff mute", victim.kw.get("mute") is True, str(victim.kw))

# Истёкший мут считается снятым
verify_cog._save_staff_mute(555, 401, {"until": 1, "by": 1, "reason": "старый"})
check("expired staff mute ignored", verify_cog._staff_mute_entry(555, 401) is None)
asyncio.run(verify_cog._clear_server_mutes(mute_guild))
check("cleanup clears expired mute", victim.kw.get("mute") is False, str(victim.kw))

# ── После верификации: кидаем к людям ────────────────────────────────────────

class _FriendChannel:
    def __init__(
        self,
        cid,
        name,
        members=None,
        limit=0,
        category=None,
        everyone_can_connect=True,
        everyone_can_view=True,
        denied_ids=(),
    ):
        self.id = cid
        self.name = name
        self.members = members or []
        self.user_limit = limit
        self.category = category
        self.everyone_can_connect = everyone_can_connect
        self.everyone_can_view = everyone_can_view
        self.denied_ids = set(denied_ids)

    def permissions_for(self, target):
        perms = FakePerms(True)
        perms.connect = self.everyone_can_connect
        perms.view_channel = self.everyone_can_view
        if getattr(target, "id", None) in self.denied_ids:
            perms.connect = False
            perms.view_channel = False
        return perms


class _FriendCategory:
    def __init__(self, name):
        self.name = name


class _FriendPerson:
    def __init__(self, uid, bot=False):
        self.id = uid
        self.bot = bot


class _FriendVoice:
    def __init__(self, channel):
        self.channel = channel


class _FriendMember:
    def __init__(self, uid, channel=None, guild=None):
        self.id = uid
        self.bot = False
        self.guild = guild
        self.voice = _FriendVoice(channel) if channel is not None else None
        self.moved_to = None

    async def move_to(self, channel, reason=None):
        self.moved_to = channel


class _FriendGuild:
    def __init__(self, channels):
        self.voice_channels = channels
        self.default_role = FakeRole(0)
        self.me = type("Me", (), {"guild_permissions": FakePerms(True)})()


class _FriendInter:
    def __init__(self, guild):
        self.guild = guild


passage = _FriendChannel(7001, "🍑 · Проходка", [_FriendPerson(1)])
afk = _FriendChannel(7002, "AFK", [_FriendPerson(2)])
empty = _FriendChannel(7003, "пустой-войс", [])
full = _FriendChannel(7004, "полный", [_FriendPerson(3), _FriendPerson(4)], limit=2)
only_bots = _FriendChannel(7005, "боты", [_FriendPerson(5, bot=True)])
fun = _FriendChannel(7006, "🎉 · посиделки", [_FriendPerson(6), _FriendPerson(7)])

fguild = _FriendGuild([passage, afk, empty, full, only_bots, fun])
picked = verify_cog._random_friend_voice(fguild)
check("picks room with people", picked is fun, str(getattr(picked, "name", None)))
check("never picks passage", verify_cog._random_friend_voice(_FriendGuild([passage])) is None)
check("falls back to empty room", verify_cog._random_friend_voice(_FriendGuild([empty])) is empty)
check("prefers people over empty", verify_cog._random_friend_voice(_FriendGuild([empty, fun])) is fun)
check("skips full rooms", verify_cog._random_friend_voice(_FriendGuild([full])) is None)
check("skips bot-only rooms", verify_cog._random_friend_voice(_FriendGuild([only_bots])) is None)
check(
    "excludes current channel",
    verify_cog._random_friend_voice(_FriendGuild([fun]), exclude=fun) is None,
)

# Личные уголки и парные «гнёздышки» bot-rooms — не подселяем
personal = _FriendChannel(7007, "🛋 Вася", [_FriendPerson(8)])
couple = _FriendChannel(7008, "💗 Аня & Петя", [_FriendPerson(9)])
room_category = _FriendCategory("🏠˚ Свой уголок")
in_category = _FriendChannel(7009, "тихая комнатка", [_FriendPerson(10)], category=room_category)
hidden = _FriendChannel(7010, "закрытая", [_FriendPerson(11)], everyone_can_connect=False)
closed_view = _FriendChannel(7011, "спрятанная", [_FriendPerson(12)], everyone_can_view=False)
closed_for_guest = _FriendChannel(
    7012, "🎉 · своя компания", [_FriendPerson(13)], denied_ids=(14,)
)

check(
    "skips personal room by emoji",
    verify_cog._random_friend_voice(_FriendGuild([personal])) is None,
)
check(
    "skips couple room by emoji",
    verify_cog._random_friend_voice(_FriendGuild([couple])) is None,
)
check(
    "skips room in personal category",
    verify_cog._random_friend_voice(_FriendGuild([in_category])) is None,
)
check(
    "skips room closed to everyone",
    verify_cog._random_friend_voice(_FriendGuild([hidden])) is None,
)
check(
    "skips room hidden from everyone",
    verify_cog._random_friend_voice(_FriendGuild([closed_view])) is None,
)
check(
    "skips room closed to this member",
    verify_cog._random_friend_voice(
        _FriendGuild([closed_for_guest]),
        member=_FriendMember(14, passage, fguild),
    )
    is None,
)
check(
    "member check does not block public room",
    verify_cog._random_friend_voice(
        _FriendGuild([fun]),
        member=_FriendMember(15, passage, fguild),
    )
    is fun,
)
check(
    "personal room does not win over public",
    verify_cog._random_friend_voice(_FriendGuild([personal, fun])) is fun,
)

# Публичные войсы, закрытые от @everyone, но открытые роли после верификации
class _RoleRef:
    def __init__(self, rid):
        self.id = rid


class _VerifiedOnlyVoice(_FriendChannel):
    def __init__(self, cid, name, members=None, role_id=0):
        super().__init__(
            cid,
            name,
            members,
            everyone_can_connect=False,
            everyone_can_view=False,
        )
        self.role_id = role_id

    def permissions_for(self, target):
        perms = FakePerms(True)
        ids = {getattr(r, "id", None) for r in getattr(target, "roles", []) or []}
        if getattr(target, "id", None) != self.role_id and self.role_id not in ids:
            perms.view_channel = False
            perms.connect = False
        return perms


verified_id = 7788
verified_room = _VerifiedOnlyVoice(
    7020, "🔊 · посиделки", [_FriendPerson(30)], role_id=verified_id
)
v_guild = _FriendGuild([passage, verified_room])
v_member = _FriendMember(31, passage, v_guild)
v_member.roles = [_RoleRef(verified_id)]
check(
    "verified-only room picked for verified member",
    verify_cog._random_friend_voice(v_guild, member=v_member) is verified_room,
)
asyncio.run(
    verify_cog.VerifyView._send_to_friends_unsafe(None, _FriendInter(v_guild), v_member)
)
check(
    "moves verified into verified-only room",
    v_member.moved_to is verified_room,
    str(v_member.moved_to),
)

uv_member = _FriendMember(32, passage, v_guild)
uv_member.roles = [_RoleRef(3)]
check(
    "verified-only room skipped without role",
    verify_cog._random_friend_voice(v_guild, member=uv_member) is None,
)

# Кэш ролей после выдачи роли мог отставать — _fresh_member ждёт обновления
class _FreshMember:
    def __init__(self):
        self.id = 42
        self.roles = []


class _FreshGuild:
    def __init__(self, member):
        self.member = member
        self.calls = 0

    def get_member(self, uid):
        self.calls += 1
        if self.calls >= 3:
            self.member.roles = [_RoleRef(900)]
        return self.member


fm = _FreshMember()
fg = _FreshGuild(fm)
fres = asyncio.run(
    verify_cog._fresh_member(fg, fm, role=_RoleRef(900), timeout=1.0)
)
check(
    "fresh member waits for role cache",
    fres is fm and any(r.id == 900 for r in fm.roles) and fg.calls >= 3,
    str(fg.calls),
)

# Из проходки вытаскиваем к людям
fresh = _FriendMember(801, passage, fguild)
asyncio.run(verify_cog.VerifyView._send_to_friends_unsafe(None, _FriendInter(fguild), fresh))
check("moves verified out of passage", fresh.moved_to is fun, str(fresh.moved_to))

# Людей нет нигде — кидаем в пустой войс
lonely_guild = _FriendGuild([passage, empty])
lonely = _FriendMember(805, passage, lonely_guild)
asyncio.run(verify_cog.VerifyView._send_to_friends_unsafe(None, _FriendInter(lonely_guild), lonely))
check("moves verified into empty room", lonely.moved_to is empty, str(lonely.moved_to))

# Уже сидит с людьми в обычном войсе — не дёргаем
settled = _FriendMember(802, fun, fguild)
asyncio.run(verify_cog.VerifyView._send_to_friends_unsafe(None, _FriendInter(fguild), settled))
check("keeps member who already has company", settled.moved_to is None, str(settled.moved_to))

# Не в войсе — переносить некуда
offline = _FriendMember(803, None, fguild)
asyncio.run(verify_cog.VerifyView._send_to_friends_unsafe(None, _FriendInter(fguild), offline))
check("does nothing when not in voice", offline.moved_to is None)

# Нет права «Перемещать участников» — молчим
noperm_guild = _FriendGuild([passage, fun])
noperm_guild.me = type("Me", (), {"guild_permissions": FakePerms(False)})()
noperm = _FriendMember(804, passage, noperm_guild)
asyncio.run(verify_cog.VerifyView._send_to_friends_unsafe(None, _FriendInter(noperm_guild), noperm))
check("needs move permission", noperm.moved_to is None)

# Обёртка не должна бросать: перенос — бонус, а не критичный шаг верификации
class _FriendsProbe:
    _send_to_friends = verify_cog.VerifyView._send_to_friends
    _send_to_friends_unsafe = verify_cog.VerifyView._send_to_friends_unsafe


class _ExplodingMember:
    @property
    def voice(self):
        raise RuntimeError("boom")


crashed = ""
try:
    asyncio.run(_FriendsProbe()._send_to_friends(_FriendInter(fguild), _ExplodingMember()))
except Exception as exc:  # noqa: BLE001
    crashed = f"{type(exc).__name__}: {exc}"
check("move never raises", crashed == "", crashed)

# Поиск каналов для карты сервера
class _FakeCh:
    def __init__(self, cid, name):
        self.id = cid
        self.name = name


class _FakeGuildMap:
    def __init__(self, names):
        self.text_channels = [_FakeCh(1000 + i, n) for i, n in enumerate(names)]
        self.voice_channels = []


gm = _FakeGuildMap([
    "📖--котекст", "🏡--нет-грустна", "🎀 | мои-роли", "🧸--наша-команда",
    "💬--общение", "😹--смешинки", "🤳--селфи", "👥--ищу-компанию",
    "💞--знакомства", "🐾--питомцы", "🏞--прогулки", "🎨--рисунки",
    "🥇--достижения", "📅--собираемся", "🎧--плеер", "🧺--корзина",
    "➕ · Создать уголок", "🔴 · Войти", "🌿--незнакомство",
    "🎁--спонсорские-пакеты",
])

taken = set()
found = {}
for _title, entries in verify_cog.MAP_SECTIONS:
    for pattern, _e, _d in entries:
        found[pattern] = verify_cog._find_channel(gm, pattern, taken)
        if found[pattern]:
            taken.add(found[pattern].id)

missed = [p for p, ch in found.items() if ch is None]
check("map resolves all", not missed, "missed: " + ", ".join(missed))
check("map korzina", found["корзина"].name == "🧺--корзина")
check("map unique", len(taken) == len(found))

# Кириллица
if "стафф" not in verify_cog.Verify.__cog_app_commands__[0].description.lower() and False:
    pass
check("cyrillic ok", "Статистика стаффа" in staff_cog.Staff.staff_stats.description)

# ── Подсказка хелперу при верификации ────────────────────────────────────────

class _FakeAvatar:
    def __init__(self, default):
        self._default = default
        self.url = "https://example.com/avatar.png"

    def is_default(self):
        return self._default


class _FakeHintMember:
    def __init__(self, days_old, name="котик", default_avatar=False):
        self.id = 555
        self.mention = "<@555>"
        self.display_name = name
        self.name = name
        self.global_name = None
        self.created_at = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(days=days_old)
        self.display_avatar = _FakeAvatar(default_avatar)


now = _dt.datetime.now(_dt.timezone.utc)

verdict, reasons = verify_cog._risk_hint(_FakeHintMember(400, "мурзик"))
check("hint ok for old clean account", verdict == verify_cog.HINT_OK, verdict)

verdict, _ = verify_cog._risk_hint(_FakeHintMember(10, "мурзик"))
check("hint ok for 10-day account alone", verdict == verify_cog.HINT_OK, verdict)

verdict, _ = verify_cog._risk_hint(_FakeHintMember(10, "мурзик", default_avatar=True))
check("hint warns for 10-day + no avatar", verdict == verify_cog.HINT_WARN, verdict)

verdict, reasons = verify_cog._risk_hint(
    _FakeHintMember(1, "12345678", default_avatar=True)
)
check("hint risk for fresh no-avatar digits", verdict == verify_cog.HINT_RISK, verdict)
check("hint lists reasons", len(reasons) >= 3, str(reasons))

verdict, reasons = verify_cog._risk_hint(_FakeHintMember(400, "discord_support"))
check("hint catches suspicious nick", verdict == verify_cog.HINT_WARN, verdict)
check("hint names the word", any("discord" in r for r in reasons), str(reasons))

# Правила Discord: impersonation, скам-слова, ссылки
verdict, reasons = verify_cog._risk_hint(_FakeHintMember(400, "free_nitro"))
check("hint catches scam words", verdict == verify_cog.HINT_WARN, verdict)
check("hint names scam", any("nitro" in r for r in reasons), str(reasons))

verdict, reasons = verify_cog._risk_hint(_FakeHintMember(400, "discord.gift/abc"))
check("hint risk for link in nick", verdict == verify_cog.HINT_RISK, verdict)
check("hint names link", any("ссылк" in r for r in reasons), str(reasons))

verdict, _ = verify_cog._risk_hint(_FakeHintMember(400, "steam_gamer"))
check("normal gamer nick stays ok", verdict == verify_cog.HINT_OK, verdict)

check("checklist mentions 13+", "13+" in verify_cog.HINT_CHECKLIST)
check("checklist mentions impersonation", "стафф" in verify_cog.HINT_CHECKLIST)

check("age str minutes", verify_cog._age_str(_dt.timedelta(minutes=12)) == "12 мин.")
check("age str hours", verify_cog._age_str(_dt.timedelta(hours=5)) == "5 ч.")
check("age str days", verify_cog._age_str(_dt.timedelta(days=5)) == "5 дн.")
check("age str months", verify_cog._age_str(_dt.timedelta(days=65)) == "2 мес.")
check("age str years", verify_cog._age_str(_dt.timedelta(days=800)) == "2 г. 2 мес.")
check("age str whole years", verify_cog._age_str(_dt.timedelta(days=730)) == "2 г.")

# В карточке верификации подсказка реально появляется
embed = verify_cog._make_embed(_FakeHintMember(1, "12345678", default_avatar=True), "🔇 · не в войсе")
field_names = [f.name for f in embed.fields]
check("hint field in card", "🧭 Подсказка по правилам Discord" in field_names, str(field_names))
check("account age field in card", "🗓 Аккаунт" in field_names, str(field_names))
check("build in card footer", "сборка" in (embed.footer.text or ""), str(embed.footer.text))

# ── Временный недопуск ───────────────────────────────────────────────────────

check("deny human minutes", verify_cog._deny_human(300) == "5 минут", verify_cog._deny_human(300))
check("deny human one minute", verify_cog._deny_human(60) == "1 минута", verify_cog._deny_human(60))
check("deny human hour", verify_cog._deny_human(3600) == "1 час", verify_cog._deny_human(3600))
check("deny human hours", verify_cog._deny_human(7200) == "2 часа", verify_cog._deny_human(7200))
check("deny human five hours", verify_cog._deny_human(5 * 3600) == "5 часов", verify_cog._deny_human(5 * 3600))
check("deny human day", verify_cog._deny_human(86400) == "1 день", verify_cog._deny_human(86400))
check("deny human days", verify_cog._deny_human(3 * 86400) == "3 дня", verify_cog._deny_human(3 * 86400))
check("deny human week", verify_cog._deny_human(7 * 86400) == "7 дней", verify_cog._deny_human(7 * 86400))
check("deny human year", verify_cog._deny_human(365 * 86400) == "1 год", verify_cog._deny_human(365 * 86400))
check("deny human two years", verify_cog._deny_human(2 * 365 * 86400) == "2 года", verify_cog._deny_human(2 * 365 * 86400))
check("deny human five years", verify_cog._deny_human(5 * 365 * 86400) == "5 лет", verify_cog._deny_human(5 * 365 * 86400))
check(
    "deny durations list",
    list(verify_cog.DENY_DURATIONS)
    == [
        60, 120, 180, 300, 600, 900, 1200, 1800,
        3600, 7200, 10800, 21600, 43200,
        86400, 259200, 604800, 2592000,
        365 * 86400, 2 * 365 * 86400, 3 * 365 * 86400, 5 * 365 * 86400,
    ],
    str(verify_cog.DENY_DURATIONS),
)
check("deny durations unique", len(set(verify_cog.DENY_DURATIONS)) == len(verify_cog.DENY_DURATIONS))

deny_view = verify_cog.DenySelectView(
    verify_cog.VerifyView(_FriendMember(900), _FriendMember(901))
)
deny_select = deny_view.children[0]
check(
    "deny select all durations plus forever",
    len(deny_select.options) == len(verify_cog.DENY_DURATIONS) + 1,
    str(len(deny_select.options)),
)
check("deny select under discord limit", len(deny_select.options) <= 25)
check("deny select has hour", any(o.value == "3600" for o in deny_select.options))
check("deny select has week", any(o.value == "604800" for o in deny_select.options))
check("deny select has year", any(o.value == str(365 * 86400) for o in deny_select.options))
check("deny select has five years", any(o.value == str(5 * 365 * 86400) for o in deny_select.options))
check("deny select has forever", any(o.value == "0" for o in deny_select.options))
check("deny modal reason optional", verify_cog.RejectModal.reason.required is False)

import inspect

check(
    "apply accepts deny_seconds",
    "deny_seconds" in inspect.signature(verify_cog.VerifyView._apply).parameters,
)

verify_cog._save_temp_denial(999, 111, 1234567890.0, "тест")
check(
    "temp denial stored",
    verify_cog.load(verify_cog.TEMP_DENIALS_FILE, {}).get("999", {}).get("111", {}).get("until")
    == 1234567890.0,
)
verify_cog._save_temp_denial(999, 111, None)
check(
    "temp denial lifted",
    "111" not in verify_cog.load(verify_cog.TEMP_DENIALS_FILE, {}).get("999", {}),
)

# ── Лапки за тикеты ──────────────────────────────────────────────────────────

import asyncio

import discord

from cogs import staff as staff_cog

sc.set_settings(888, ticket_coin=3, staff_currency="🐾")
check("ticket coin from settings", sc.coin_per_ticket(888) == 3)
check("ticket coin default", sc.coin_per_ticket(889) == sc.DEFAULT_TICKET_COIN)

reason = "Тикет закрыт Кекс#0001 · roet-coin:555:100500"
check("parse coin reason", sc.parse_coin_reason(reason) == (555, 100500), str(sc.parse_coin_reason(reason)))
check("parse plain close", sc.parse_coin_reason("Тикет закрыт Кекс#0001") is None)
check("parse empty", sc.parse_coin_reason(None) is None)
check("parse garbage", sc.parse_coin_reason("roet-coin:abc:def") is None)
check("parse zero helper", sc.parse_coin_reason("roet-coin:0:5") is None)
check("parse missing ticket", sc.parse_coin_reason("roet-coin:5") is None)
check("parse extra colons", sc.parse_coin_reason("roet-coin:5:6:7") is None)

paid = sc.award_ticket(888, 555, 100500)
check("ticket paid once", paid == (3, 3), str(paid))
check("ticket not paid twice", sc.award_ticket(888, 555, 100500) is None)
check("ticket day counter", sc.day_tickets(888, 555, 1) == 1)
check("ticket total counter", sc.get_entry(888, 555)["tickets_total"] == 1)

sc.award_ticket(888, 555, 100501)
check("second ticket counts", sc.day_tickets(888, 555, 7) == 2)
check("coins add up", sc.get_entry(888, 555)["coins"] == 6)
check("verify counters untouched", sc.get_entry(888, 555)["verified_total"] == 0)


class _CoinEntry:
    def __init__(self, text, action=None):
        self.reason = text
        self.action = action or discord.AuditLogAction.channel_delete
        self.guild = type("G", (), {"id": 888})()


def _pay(text, action=None):
    return asyncio.run(staff_cog.Staff._pay_for_ticket(None, _CoinEntry(text, action)))


first = _pay(reason.replace("100500", "200200"))
check("listener pays", first == (3, 9), str(first))
check("listener dedup", _pay(reason.replace("100500", "200200")) is None)
check(
    "listener ignores other actions",
    _pay(reason.replace("100500", "200201"), action=discord.AuditLogAction.kick) is None,
)
check("listener ignores plain reason", _pay("Тикет закрыт Кекс#0001") is None)

print(f"\nВсего провалов: {len(fails)}")
if fails:
    print("Провалились: " + ", ".join(fails))
sys.exit(1 if fails else 0)
