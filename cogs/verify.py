# -*- coding: utf-8 -*-
"""Верификация: /verify @user — хелпер видит ephemeral с кнопками Девушка/Парень/Недопуск."""

import asyncio
import datetime
import difflib
import logging
import random
import re

import discord
from discord import app_commands
from discord.ext import commands

from storage import load, save
from version import BUILD
from cogs.staff_core import (
    STAFF_ROLE_IDS,
    add_verify as add_verify_credit,
    dayoff_until_str,
    is_passage as is_passage_channel,
    on_dayoff,
    staff_currency,
    top as staff_top,
)

SETTINGS_FILE = "settings.json"
LOG_FILE = "verify_log.json"
STAFF_MUTES_FILE = "staff_mutes.json"
TEMP_DENIALS_FILE = "temp_denials.json"

# Сроки временного недопуска (секунды). 0 — навсегда.
DENY_DURATIONS = (
    60,
    2 * 60,
    3 * 60,
    5 * 60,
    10 * 60,
    15 * 60,
    20 * 60,
    30 * 60,
    3600,
    2 * 3600,
    3 * 3600,
    6 * 3600,
    12 * 3600,
    86400,
    3 * 86400,
    7 * 86400,
    30 * 86400,
    365 * 86400,
    2 * 365 * 86400,
    3 * 365 * 86400,
    5 * 365 * 86400,
)


def _plural(n: int, one: str, few: str, many: str) -> str:
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def _deny_human(seconds: int) -> str:
    """«10 минут» / «3 часа» / «7 дней» / «2 года» для текста карточки."""
    if seconds >= 365 * 86400 and seconds % (365 * 86400) == 0:
        years = seconds // (365 * 86400)
        return f"{years} {_plural(years, 'год', 'года', 'лет')}"
    if seconds >= 86400 and seconds % 86400 == 0:
        days = seconds // 86400
        return f"{days} {_plural(days, 'день', 'дня', 'дней')}"
    if seconds >= 3600 and seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} {_plural(hours, 'час', 'часа', 'часов')}"
    minutes = max(1, seconds // 60)
    return f"{minutes} {_plural(minutes, 'минута', 'минуты', 'минут')}"


def _save_temp_denial(guild_id: int, user_id: int, until: float | None, reason: str = "") -> None:
    """Запомнить временный недопуск, чтобы снять его после рестарта."""
    data = load(TEMP_DENIALS_FILE, {})
    users = data.setdefault(str(guild_id), {})
    if until is None:
        users.pop(str(user_id), None)
    else:
        users[str(user_id)] = {"until": until, "reason": reason}
    if not users:
        data.pop(str(guild_id), None)
    save(TEMP_DENIALS_FILE, data)


async def _auto_unban(guild, user_id: int, seconds: float) -> None:
    """Снять бан, когда срок недопуска истёк."""
    try:
        await asyncio.sleep(max(1.0, seconds))
    except asyncio.CancelledError:
        return
    _save_temp_denial(guild.id, user_id, None)
    try:
        await guild.unban(discord.Object(id=user_id), reason="Недопуск истёк")
    except (discord.NotFound, discord.Forbidden, discord.HTTPException):
        pass


async def _resume_temp_denials(bot) -> int:
    """После рестарта: просроченные — разбанить, будущие — досчитать."""
    data = load(TEMP_DENIALS_FILE, {})
    now = datetime.datetime.now().timestamp()
    changed = False
    resumed = 0
    for guild_id, users in list(data.items()):
        try:
            guild = bot.get_guild(int(guild_id))
        except (TypeError, ValueError):
            continue
        if guild is None:
            continue
        for user_id, info in list(users.items()):
            try:
                uid = int(user_id)
                until = float(info.get("until") or 0)
            except (TypeError, ValueError):
                users.pop(user_id, None)
                changed = True
                continue
            if until <= now:
                try:
                    await guild.unban(discord.Object(id=uid), reason="Недопуск истёк")
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
                users.pop(user_id, None)
                changed = True
            else:
                asyncio.create_task(_auto_unban(guild, uid, until - now))
                resumed += 1
    if changed:
        save(TEMP_DENIALS_FILE, data)
    return resumed

logger = logging.getLogger("verify")

DEFAULT_MALE_ID   = 1573422846485594193  # ♂
DEFAULT_FEMALE_ID = 1573422843574886453  # ♀


def _is_staff(member: discord.Member) -> bool:
    if member.guild_permissions.administrator:
        return True
    return any(r.id in STAFF_ROLE_IDS for r in member.roles)


def _already_verified(member: discord.Member, male_id: int, female_id: int) -> bool:
    return any(r.id in (male_id, female_id) for r in member.roles)


def _dayoff_block(interaction: discord.Interaction) -> str:
    """Текст отказа, если хелпер в отгуле. Пустая строка — можно работать."""
    guild = interaction.guild
    if guild is None or interaction.user is None:
        return ""
    until = dayoff_until_str(guild.id, interaction.user.id)
    if until:
        return (
            f"🌴 Ты в отгуле до **{until}** — верификации закрыты.\n"
            "Сидеть в проходке можно, но смена не капает."
        )
    return ""


def _get_ids(guild_id: int):
    cfg = load(SETTINGS_FILE, {}).get(str(guild_id), {})
    return (
        int(cfg.get("role_male",   DEFAULT_MALE_ID)),
        int(cfg.get("role_female", DEFAULT_FEMALE_ID)),
        cfg.get("log_channel_id"),
    )


# ── Неверифицированные и мут в проходке ──────────────────────────────────────

UNVERIFIED_ROLE_NAME = "🔒 Не верифицирован"
UNVERIFIED_NAME_HINTS = ("не верифицирован", "неверифицирован", "unverified", "анвереф")

# Серверных мьютов в политике бота нет: мут — это право роли в проходке.
# Всё, что висит на человеке, считаем хвостом старых сборок и снимаем.



def _unverified_role_id(guild_id: int) -> int:
    return int(load(SETTINGS_FILE, {}).get(str(guild_id), {}).get("unverified_role_id", 0) or 0)


def _find_unverified_role(guild: discord.Guild):
    role_id = _unverified_role_id(guild.id)
    if role_id:
        role = guild.get_role(role_id)
        if role is not None:
            return role
    for role in guild.roles:
        name = role.name.lower()
        if any(h in name for h in UNVERIFIED_NAME_HINTS):
            return role
    return None


async def _ensure_unverified_role(guild: discord.Guild):
    """Роль новичка. Нет — создаём и запоминаем в настройках."""
    role = _find_unverified_role(guild)
    if role is not None:
        return role
    try:
        role = await guild.create_role(
            name=UNVERIFIED_ROLE_NAME,
            colour=discord.Colour.dark_gray(),
            permissions=discord.Permissions.none(),
            hoist=False,
            mentionable=False,
            reason="Роль новичка до верификации",
        )
    except (discord.Forbidden, discord.HTTPException):
        return None
    data = load(SETTINGS_FILE, {})
    data.setdefault(str(guild.id), {})["unverified_role_id"] = role.id
    save(SETTINGS_FILE, data)
    return role


def _has_unverified(member: discord.Member) -> bool:
    role = _find_unverified_role(member.guild)
    if role is not None:
        return role in member.roles
    male_id, female_id, _ = _get_ids(member.guild.id)
    return not _already_verified(member, male_id, female_id)


def _passage_voice_channels(guild):
    """Все войсы-проходки сервера."""
    return [ch for ch in getattr(guild, "voice_channels", []) if is_passage_channel(ch)]


# Куда не кидаем после верификации: проходки, афк, стафф-каналы и кнопки-триггеры
FRIENDS_SKIP_HINTS = (
    "проходк",
    "afk",
    "афк",
    "стафф",
    "staff",
    "создать",
    "войти",
    "плеер",
    "музык",
)

# Личные уголки и парные «гнёздышки» bot-rooms: туда новичка не подселяем.
FRIENDS_SKIP_NAME_HINTS = (
    "уголок",
    "гнёздышко",
    "гнездышко",
    "приват",
)
FRIENDS_SKIP_EMOJI = ("🛋", "💗", "💬")
FRIENDS_SKIP_CATEGORY_HINTS = (
    "уголок",
    "гнёздышк",
    "гнездышк",
    "приват",
)


def _can_join(channel, target) -> bool:
    """Может ли target (роль или человек) видеть канал и заходить в него."""
    permissions_for = getattr(channel, "permissions_for", None)
    if target is None or not callable(permissions_for):
        return True
    try:
        perms = permissions_for(target)
    except Exception:  # noqa: BLE001 — приватность не должна ломать перенос
        return False
    if getattr(perms, "view_channel", True) is False:
        return False
    if getattr(perms, "connect", True) is False:
        return False
    return True


def _is_personal_voice(channel, guild, member=None) -> bool:
    """Личный уголок, парное гнёздышко или канал, куда этому человеку нельзя.

    bot-rooms создаёт уголки с именами «🛋 …» / «💗 …» в своей категории —
    их ловят подсказки имени и категории. Раньше сюда же записывали любой
    канал, закрытый от @everyone, и на серверах, где публичные войсы открыты
    ролям после верификации, бот не кидал новичков вообще никуда. Поэтому
    если известен человек — проверяем доступ именно ему, а @everyone смотрим
    только как запасной вариант (без member).
    """
    name = (getattr(channel, "name", "") or "").lower()
    if any(hint in name for hint in FRIENDS_SKIP_NAME_HINTS):
        return True
    if any(mark in name for mark in FRIENDS_SKIP_EMOJI):
        return True

    category = getattr(channel, "category", None)
    category_name = (getattr(category, "name", "") or "").lower()
    if any(hint in category_name for hint in FRIENDS_SKIP_CATEGORY_HINTS):
        return True

    target = member if member is not None else getattr(guild, "default_role", None)
    if not _can_join(channel, target):
        return True
    return False


def _random_friend_voice(guild, exclude=None, member=None):
    """Куда кинуть верифицированного: сначала к людям, а если таких нет — в пустой войс."""
    busy = []
    empty = []
    for channel in getattr(guild, "voice_channels", []):
        name = (getattr(channel, "name", "") or "").lower()
        if any(hint in name for hint in FRIENDS_SKIP_HINTS):
            continue
        if _is_personal_voice(channel, guild, member=member):
            continue
        # Закрытая от конкретного человека комната (личный запрет, роли) — мимо
        if member is not None and not _can_join(channel, member):
            continue
        if exclude is not None and channel.id == exclude.id:
            continue
        members = list(getattr(channel, "members", []) or [])
        limit = getattr(channel, "user_limit", 0) or 0
        if limit and len(members) >= limit:
            continue
        if any(not m.bot for m in members):
            busy.append(channel)
        elif not members:
            empty.append(channel)
    pool = busy or empty
    return random.choice(pool) if pool else None


async def _fresh_member(guild, member, role=None, drop_role=None, timeout: float = 2.0):
    """Дождаться, пока кэш участника увидит выданную/снятую роль.

    add_roles/remove_roles (atomic) не правят member.roles локально — ждём
    GUILD_MEMBER_UPDATE, иначе проверка прав считает новичка ещё без роли.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    add_id = getattr(role, "id", None)
    drop_id = getattr(drop_role, "id", None)
    fresh = member
    while True:
        getter = getattr(guild, "get_member", None)
        if callable(getter):
            fresh = getter(member.id) or fresh
        ids = {getattr(r, "id", 0) for r in getattr(fresh, "roles", []) or []}
        ok = (add_id is None or add_id in ids) and (drop_id is None or drop_id not in ids)
        if ok or loop.time() >= deadline:
            return fresh
        await asyncio.sleep(0.1)


async def _sync_passage_overwrites(guild, reason: str = "Проходка: мут роли новичка") -> int:
    """Вешает запрет говорить на РОЛЬ новичка в проходках.

    Так мут не «прилипает» к человеку: он живёт ровно столько, сколько у него
    роль. Верифицировали — роль сняли, и он говорит везде.
    """
    role = _find_unverified_role(guild)
    if role is None:
        return 0
    done = 0
    for channel in _passage_voice_channels(guild):
        try:
            overwrite = channel.overwrites_for(role)
            if overwrite.speak is not False:
                overwrite.speak = False
                await channel.set_permissions(role, overwrite=overwrite, reason=reason)
            done += 1
        except (discord.Forbidden, discord.HTTPException):
            continue
    return done


async def _clear_member_overwrites(guild, reason: str = "Проходка: снимаю личные запреты") -> int:
    """Убирает персональные speak-запреты, оставшиеся от прошлой версии."""
    cleared = 0
    role_ids = {r.id for r in getattr(guild, "roles", [])}
    for channel in _passage_voice_channels(guild):
        for target, overwrite in list(getattr(channel, "overwrites", {}).items()):
            if target.id in role_ids or overwrite.speak is None:
                continue
            overwrite.speak = None
            try:
                await channel.set_permissions(
                    target,
                    overwrite=None if overwrite.is_empty() else overwrite,
                    reason=reason,
                )
                cleared += 1
            except (discord.Forbidden, discord.HTTPException):
                continue
    return cleared


async def _clear_global_mute(
    member: discord.Member,
    reason: str = "Серверный мьют снят: мут только по роли в проходке",
) -> bool:
    """Снимает серверный мьют. Работает и когда человек не сидит в войсе."""
    try:
        await member.edit(mute=False, reason=reason)
        return True
    except (discord.Forbidden, discord.HTTPException):
        return False


def _speak_overwrites(channel) -> str:
    """Кто именно запрещает говорить в канале: роль/участник и значение."""
    parts = []
    for target, overwrite in list(getattr(channel, "overwrites", {}).items()):
        if overwrite.speak is None:
            continue
        kind = "роль" if isinstance(target, discord.Role) else "участник"
        name = getattr(target, "name", None) or getattr(target, "display_name", "?")
        parts.append(f"{kind} «{name}» — {'разрешено' if overwrite.speak else 'ЗАПРЕЩЕНО'}")
    return "; ".join(parts[:10]) if parts else "нет"


def _staff_mutes() -> dict:
    data = load(STAFF_MUTES_FILE, {})
    return data if isinstance(data, dict) else {}


def _staff_mute_entry(guild_id: int, user_id: int):
    """Активный мут от стаффа или None. Истёкшие считаем снятыми."""
    entry = _staff_mutes().get(str(guild_id), {}).get(str(user_id))
    if not isinstance(entry, dict):
        return None
    until = float(entry.get("until") or 0)
    if until and until < datetime.datetime.now(datetime.timezone.utc).timestamp():
        return None
    return entry


def _save_staff_mute(guild_id: int, user_id: int, entry=None) -> None:
    data = _staff_mutes()
    section = data.setdefault(str(guild_id), {})
    if entry is None:
        section.pop(str(user_id), None)
        if not section:
            data.pop(str(guild_id), None)
    else:
        section[str(user_id)] = entry
    save(STAFF_MUTES_FILE, data)


def _can_mute_members(guild) -> bool:
    """Есть ли у бота право «Заглушать участников» — без него мьют не снять."""
    perms = getattr(getattr(guild, "me", None), "guild_permissions", None)
    return bool(perms is not None and perms.mute_members)


async def _clear_server_mutes(guild, reason: str = "Чистка старых серверных мьютов") -> int:
    """Снимает серверные мьюты со всех, кто сейчас в войсах.

    Стафф и админов не пропускаем: политика бота — серверных мьютов нет вообще,
    микрофон закрывает только роль новичка и только в проходке.
    """
    cleared = 0
    for state in list(getattr(guild, "voice_states", {}).values()):
        if not getattr(state, "mute", False):
            continue
        member = getattr(state, "member", None)
        if member is None or member.bot:
            continue
        if _staff_mute_entry(guild.id, member.id) is not None:
            continue
        if await _clear_global_mute(member, reason):
            cleared += 1
    return cleared


async def _unmute_guest(member: discord.Member, reason: str = "Мут в проходке снят") -> list:
    """Снимает с человека всё, что могло закрыть ему микрофон.

    Возвращает список снятого — по нему видно, что именно было не так.
    """
    removed = []
    for channel in _passage_voice_channels(member.guild):
        try:
            overwrite = channel.overwrites_for(member)
            if overwrite.speak is not None:
                overwrite.speak = None
                await channel.set_permissions(
                    member,
                    overwrite=None if overwrite.is_empty() else overwrite,
                    reason=reason,
                )
                removed.append(f"личный запрет в #{channel.name}")
        except (discord.Forbidden, discord.HTTPException):
            continue
    if await _clear_global_mute(member, reason):
        removed.append("серверный мьют")
    elif getattr(getattr(member, "voice", None), "mute", False):
        removed.append(
            "НЕ СНЯТ серверный мьют: у бота нет права «Заглушать участников» "
            "(или его роль ниже роли человека)"
        )
    return removed


# ── Карта сервера ─────────────────────────────────────────────────────────────

MAP_SECTIONS = [
    (
        "Твой уютный маршрут",
        [
            ("котекст", "📖", "бережно друг к другу"),
            ("нет-грустна", "🏡", "знакомится"),
            ("мои-роли", "🎀", "интересы и настроение"),
            ("наша-команда", "🧸", "кто заботится о доме"),
        ],
    ),
    (
        "Поболтаем?",
        [
            ("общение", "💬", "обо всём"),
            ("смешинки", "😹", "улыбнуться"),
            ("селфи", "🤳", "твой сельфи"),
            ("ищу-компанию", "👥", "найти компанию"),
            ("знакомства", "💞", "узнать друг друга"),
            ("питомцы", "🐾", "твои питомцы"),
            ("прогулки", "🏞", "прогулки и впечатления"),
            ("рисунки", "🎨", "твои рисунки"),
            ("достижения", "🥇", "твои достижения"),
        ],
    ),
    (
        "Планы на вечер",
        [
            ("собираемся", "📅", "собираемся на игры и кино"),
            ("плеер", "🎧", "любимые треки"),
            ("корзина", "🧺", "печеньки и покупки"),
            ("Создать уголок", "➕", "свой уголок"),
            ("Войти", "🔴", "комната для пары"),
        ],
    ),
    (
        "Печеньки и маленькие радости",
        [
            ("незнакомство", "🌿", "личные роли и комнаты за печеньки"),
            ("спонсорские-пакеты", "🎁", "спонсорские пакеты"),
        ],
    ),
]

MAP_HELPER_LINE = (
    "С верификацией поможет <@&1573422779376865280>. "
    "Другие обращения — `/help` у Mod."
)


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9а-яё]", "", s.lower())


# ── Подсказка хелперу: стоит ли впускать ─────────────────────────────────────
# Совет, а не запрет: последнее слово за хелпером. Опираемся на то, что
# реально видно через API, и на правила Discord:
#   • аккаунт слишком свежий — типичный обход бана или спам-волна;
#   • ник выдаёт себя за Discord/стафф — impersonation;
#   • ник рекламирует нитро/подарки/промокоды — скам;
#   • ссылка в нике — почти всегда развод.
# Возраст 13+ и содержимое аватарки через API не проверить — это на хелпере.

HINT_OK = "✅ Красных флагов не видно — можно впускать"
HINT_WARN = "⚠️ Есть вопросы — поговори в проходке"
HINT_RISK = "🛑 Похоже на нарушение правил — проверь внимательно"

HINT_CHECKLIST = "13+, не выдаёт себя за Discord/стафф, без скам-ссылок и NSFW."

# Выдача себя за Discord/стафф — нарушение ToS (impersonation).
IMPERSONATION_WORDS = (
    "discord", "дискорд", "support", "moder", "admin", "админ", "staff",
    "official", "официальн", "верификац",
)
# Скам-реклама в нике: нитро, подарки, промокоды.
SCAM_WORDS = (
    "nitro", "нитро", "free", "бесплат", "gift", "подар", "promo",
    "промокод", "airdrop", "giveaway", "розыгрыш",
)
# Ссылки в нике — почти всегда скам.
LINK_MARKERS = ("http", "www.", "discord.gg", "discord.gift", "t.me", ".ru/", ".com/", ".net/")


def _age_str(delta: datetime.timedelta) -> str:
    """Человеческий возраст: 12 мин. / 3 ч. / 5 дн. / 2 мес. / 1 г. 3 мес."""
    seconds = max(0, int(delta.total_seconds()))
    if seconds < 3600:
        return f"{max(1, seconds // 60)} мин."
    if seconds < 86400:
        return f"{seconds // 3600} ч."
    days = seconds // 86400
    if days < 30:
        return f"{days} дн."
    months = days // 30
    if months < 12:
        return f"{months} мес."
    years, rest = divmod(months, 12)
    return f"{years} г. {rest} мес." if rest else f"{years} г."


def _risk_hint(member, now: datetime.datetime | None = None):
    """(вердикт, причины) — подсказка по правилам Discord, без Discord-зависимостей."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    reasons = []
    score = 0

    created = getattr(member, "created_at", None)
    if created:
        days = max(0, (now - created).days)
        if days < 3:
            score += 2
            reasons.append(f"аккаунт совсем новый ({days} дн.) — возможен обход бана")
        elif days < 14:
            score += 1
            reasons.append(f"аккаунт младше двух недель ({days} дн.)")

    avatar = getattr(member, "display_avatar", None)
    try:
        no_avatar = bool(avatar is not None and avatar.is_default())
    except Exception:  # noqa: BLE001 - странный объект аватара не должен ронять карточку
        no_avatar = False
    if no_avatar:
        score += 1
        reasons.append("нет аватарки")

    # Смотрим и ник на сервере, и username: скам часто прячется в одном из них.
    names = []
    for attr in ("display_name", "name", "global_name"):
        value = str(getattr(member, attr, "") or "").strip().lower()
        if value and value not in names:
            names.append(value)
    joined = " ".join(names)

    if any(n.isdigit() for n in names):
        score += 1
        reasons.append("ник из одних цифр")

    impersonation = next((w for w in IMPERSONATION_WORDS if w in joined), "")
    if impersonation:
        score += 2
        reasons.append(f"ник косит под Discord/стафф: «{impersonation}»")

    scam = next((w for w in SCAM_WORDS if w in joined), "")
    if scam:
        score += 2
        reasons.append(f"скам-слово в нике: «{scam}»")

    link = next((m for m in LINK_MARKERS if m in joined), "")
    if link:
        score += 4
        reasons.append(f"ссылка в нике: «{link}»")

    if score >= 4:
        verdict = HINT_RISK
    elif score >= 2:
        verdict = HINT_WARN
    else:
        verdict = HINT_OK
        if not reasons:
            reasons.append("красных флагов не видно")
    return verdict, reasons


def _find_channel(guild: discord.Guild, pattern: str, taken: set):
    """Найти канал по примерному имени: точное → вхождение → похожесть."""
    target = _norm_name(pattern)
    if not target:
        return None
    channels = list(guild.text_channels) + list(guild.voice_channels)

    for ch in channels:
        if ch.id not in taken and _norm_name(ch.name) == target:
            return ch
    for ch in channels:
        if ch.id not in taken and target in _norm_name(ch.name):
            return ch
    best, best_ratio = None, 0.0
    for ch in channels:
        if ch.id in taken:
            continue
        ratio = difflib.SequenceMatcher(None, target, _norm_name(ch.name)).ratio()
        if ratio > best_ratio:
            best, best_ratio = ch, ratio
    return best if best_ratio >= 0.85 else None


def _make_embed(member: discord.Member, voice_name: str) -> discord.Embed:
    embed = discord.Embed(
        title="Верификация",
        color=discord.Color.from_str("#a9c9ff"),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    embed.add_field(name="🐾 Участник", value=f"{member.mention}", inline=False)
    embed.add_field(name="ID", value=str(member.id), inline=True)
    embed.add_field(name="Проходка", value=voice_name, inline=True)

    created = getattr(member, "created_at", None)
    if created:
        embed.add_field(
            name="🗓 Аккаунт",
            value=_age_str(datetime.datetime.now(datetime.timezone.utc) - created),
            inline=True,
        )

    verdict, reasons = _risk_hint(member)
    hint = verdict + "\n" + "\n".join(f"• {r}" for r in reasons[:4])
    hint += f"\n\n_Сверить: {HINT_CHECKLIST}_"
    embed.add_field(name="🧭 Подсказка по правилам Discord", value=hint, inline=False)
    embed.set_footer(text=f"сборка {BUILD}")
    return embed


async def _safe_respond(interaction: discord.Interaction, embed=None, content=None) -> bool:
    """Ответ на нажатие даже если токен интеракции уже протух (10062)."""
    if not interaction.response.is_done():
        try:
            await interaction.response.edit_message(embed=embed, content=content, view=None)
            return True
        except discord.NotFound:
            pass
        except discord.HTTPException:
            pass
    try:
        await interaction.followup.send(embed=embed, content=content, ephemeral=True)
        return True
    except discord.HTTPException:
        pass
    message = getattr(interaction, "message", None)
    if message is not None:
        try:
            await message.edit(embed=embed, content=content, view=None)
            return True
        except discord.HTTPException:
            pass
    return False


async def _safe_followup(interaction: discord.Interaction, content: str) -> bool:
    """Тихая подсказка после уже отправленного ответа."""
    try:
        await interaction.followup.send(content=content, ephemeral=True)
        return True
    except discord.HTTPException:
        return False


class RejectModal(discord.ui.Modal, title="Причина недопуска"):
    reason = discord.ui.TextInput(
        label="Причина",
        placeholder="например: не ответил, подозрительный аккаунт...",
        min_length=0,
        max_length=200,
        required=False,
    )

    def __init__(self, view: "VerifyView", deny_seconds: int = 0):
        super().__init__()
        self.parent_view = view
        self.deny_seconds = deny_seconds

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await self.parent_view._apply(
            interaction,
            None,
            reason=(self.reason.value or "").strip(),
            deny_seconds=self.deny_seconds,
        )


class DenySelect(discord.ui.Select):
    """Срок недопуска: 5–30 минут или час. 0 — навсегда (старое поведение)."""

    def __init__(self, view: "VerifyView"):
        options = [
            discord.SelectOption(label=_deny_human(seconds), value=str(seconds))
            for seconds in DENY_DURATIONS
        ]
        options.append(
            discord.SelectOption(label="Навсегда (бан)", value="0", emoji="⛔")
        )
        super().__init__(placeholder="На сколько недопуск?", options=options)
        self.parent_view = view

    async def callback(self, interaction: discord.Interaction):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return
        seconds = int(self.values[0])
        await interaction.response.send_modal(RejectModal(self.parent_view, seconds))


class DenySelectView(discord.ui.View):
    def __init__(self, view: "VerifyView"):
        super().__init__(timeout=300)
        self.add_item(DenySelect(view))


class VerifyView(discord.ui.View):
    def __init__(self, member: discord.Member, verifier: discord.Member):
        # 15 минут — столько живёт токен интеракции; раньше кнопки умирали через 5
        super().__init__(timeout=900)
        self.member = member
        self.verifier = verifier
        self.done = False

    async def _send_to_friends(self, interaction, member):
        """Верифицировали — вытаскиваем из проходки туда, где уже есть люди.

        Никогда не бросает: перенос не должен мешать начислению лапок и ответу.
        """
        try:
            await self._send_to_friends_unsafe(interaction, member)
        except Exception:  # noqa: BLE001 — перенос это приятный бонус, не критичный шаг
            logger.exception("Не смог перенести верифицированного к людям")

    async def _send_to_friends_unsafe(self, interaction, member):
        voice = getattr(member, "voice", None)
        current = getattr(voice, "channel", None) if voice is not None else None
        if current is None:
            return

        others = [m for m in getattr(current, "members", []) if not m.bot and m.id != member.id]
        if others and not is_passage_channel(current):
            return  # уже сидит с людьми — не дёргаем

        perms = getattr(getattr(interaction.guild, "me", None), "guild_permissions", None)
        if perms is None or not perms.move_members:
            logger.warning(
                "Не переношу %s: у бота нет права «Перемещать участников»", member
            )
            return

        target = _random_friend_voice(member.guild, exclude=current, member=member)
        if target is None:
            logger.info("После верификации %s некуда перенести: нет подходящих войсов", member)
            return
        try:
            await member.move_to(target, reason="Верифицирован: иди знакомиться")
        except (discord.Forbidden, discord.HTTPException) as e:
            logger.warning("Не смог перенести %s в %s: %s", member, target.id, e)

    async def _apply(
        self,
        interaction: discord.Interaction,
        gender: str | None,  # 'male', 'female', None=reject
        reason: str = "",
        deny_seconds: int = 0,
    ):
        if self.done:
            # Кто-то уже нажал (или двойной клик) — отвечаем, чтобы у человека не висело «interaction failed»
            await _safe_respond(interaction, content="Заявка уже обработана.")
            return
        self.done = True
        self.stop()

        guild = interaction.guild
        male_id, female_id, log_ch_id = _get_ids(guild.id)

        async def edit(embed):
            await _safe_respond(interaction, embed=embed)

        if gender is None:
            # Недопуск: временный (5–60 мин) или навсегда
            duration = _deny_human(deny_seconds) if deny_seconds else ""
            until = (
                datetime.datetime.now() + datetime.timedelta(seconds=deny_seconds)
                if deny_seconds
                else None
            )
            title = f"⛔ Недопуск на {duration}" if duration else "❌ Недопуск"
            description = f"{self.member.mention} получил отказ от {interaction.user.mention}"
            if until is not None:
                if deny_seconds >= 365 * 86400:
                    when = until.strftime("%d.%m.%Y в %H:%M")
                elif deny_seconds >= 86400:
                    when = until.strftime("%d.%m в %H:%M")
                else:
                    when = until.strftime("%H:%M")
                description += (
                    f"\nВернуться можно после **{when}** — бан снимется сам."
                )
            result_embed = discord.Embed(
                title=title,
                description=description,
                color=discord.Color.red(),
                timestamp=datetime.datetime.now(),
            )
            result_embed.set_thumbnail(url=self.member.display_avatar.url)
            if reason:
                result_embed.add_field(name="Причина", value=reason, inline=False)
            result_embed.add_field(name="ID", value=str(self.member.id), inline=True)
            await edit(result_embed)

            # Бан участника: временный недопуск — это бан с автоснятием
            ban_reason = f"Недопуск: {reason}" if not duration else f"Недопуск на {duration}: {reason}"
            try:
                await guild.ban(self.member, reason=ban_reason[:500], delete_message_days=0)
            except discord.Forbidden:
                await _safe_followup(
                    interaction,
                    "⚠️ Не смог забанить: нет права «Банить участников» "
                    "или роль бота ниже роли человека.",
                )
                return

            if until is not None:
                _save_temp_denial(guild.id, self.member.id, until.timestamp(), reason)
                asyncio.create_task(_auto_unban(guild, self.member.id, deny_seconds))

            # Лог в канал
            if log_ch_id:
                log_ch = guild.get_channel(int(log_ch_id))
                if log_ch:
                    await log_ch.send(embed=result_embed)
        else:
            role_id = male_id if gender == "male" else female_id
            role = guild.get_role(role_id)
            symbol = "♂ Парень" if gender == "male" else "♀ Девушка"

            if not role:
                await _safe_respond(interaction, content=f"Роль не найдена (id={role_id}).")
                return

            try:
                await self.member.add_roles(role, reason=f"Верификация от {interaction.user}")
            except discord.Forbidden:
                await _safe_respond(
                    interaction, content="Нет прав выдавать роль — проверь позицию роли бота."
                )
                return

            # Снимаем роль новичка и мут в проходке
            uv_role = _find_unverified_role(guild)
            if uv_role is not None and uv_role in self.member.roles:
                try:
                    await self.member.remove_roles(uv_role, reason="Верифицирован")
                except (discord.Forbidden, discord.HTTPException):
                    pass
            await _unmute_guest(self.member, "Верифицирован")

            # Кэш ролей мог не успеть обновиться — иначе проверка прав
            # решит, что новичок всё ещё без роли, и не найдёт куда кинуть.
            fresh = await _fresh_member(guild, self.member, role=role, drop_role=uv_role)
            await self._send_to_friends(interaction, fresh)

            # Лог в файл
            log = load(LOG_FILE, {})
            log[str(self.member.id)] = {
                "verified_by": str(interaction.user),
                "verified_by_id": interaction.user.id,
                "gender": gender,
                "timestamp": datetime.datetime.now().strftime("%d.%m.%Y %H:%M"),
            }
            save(LOG_FILE, log)

            # Лапки стаффу за верификацию
            coins, coins_total = add_verify_credit(guild.id, interaction.user.id)
            cur = staff_currency(guild.id)

            result_embed = discord.Embed(
                title=f"✅ Верифицирован как {symbol}",
                description=(
                    f"{self.member.mention} верифицирован {interaction.user.mention}\n\n"
                    f"🐾 **+{coins}** {cur} за верификацию · всего **{coins_total}**"
                ),
                color=discord.Color.green(),
                timestamp=datetime.datetime.now(),
            )
            result_embed.set_thumbnail(url=self.member.display_avatar.url)
            result_embed.add_field(name="ID", value=str(self.member.id), inline=True)
            result_embed.add_field(name="Роль", value=role.mention, inline=True)
            result_embed.add_field(name="Хелпер", value=interaction.user.mention, inline=True)
            await edit(result_embed)

            # Лог в канал с кнопкой изменить роль
            if log_ch_id:
                log_ch = guild.get_channel(int(log_ch_id))
                if log_ch:
                    await log_ch.send(
                        embed=result_embed,
                        view=ChangeRoleView(self.member, male_id, female_id),
                    )

    @discord.ui.button(label="Девушка", style=discord.ButtonStyle.primary, emoji="🐾")
    async def female(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return
        await self._apply(interaction, "female")

    @discord.ui.button(label="Парень", style=discord.ButtonStyle.primary, emoji="🐾")
    async def male(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return
        await self._apply(interaction, "male")

    @discord.ui.button(label="Недопуск", style=discord.ButtonStyle.danger, emoji="✖️")
    async def reject(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return
        await interaction.response.send_message(
            "На сколько недопуск?",
            view=DenySelectView(self),
            ephemeral=True,
        )

    async def on_timeout(self):
        self.done = True


class BanModal(discord.ui.Modal, title="Причина бана"):
    reason = discord.ui.TextInput(
        label="Причина",
        placeholder="например: спам, нарушение правил...",
        min_length=1,
        max_length=200,
    )

    def __init__(self, member: discord.Member):
        super().__init__()
        self.member = member

    async def on_submit(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = guild.get_member(self.member.id)
        try:
            target = member or discord.Object(id=self.member.id)
            await guild.ban(target, reason=f"Бан от {interaction.user}: {self.reason.value}", delete_message_days=0)
        except discord.Forbidden:
            await interaction.response.send_message("Нет прав для бана.", ephemeral=True)
            return
        embed = discord.Embed(
            title="🔨 Забанен",
            description=f"<@{self.member.id}> забанен {interaction.user.mention}",
            color=discord.Color.dark_red(),
            timestamp=datetime.datetime.now(),
        )
        embed.add_field(name="Причина", value=self.reason.value, inline=False)
        embed.add_field(name="ID", value=str(self.member.id), inline=True)
        await interaction.response.send_message(embed=embed)


class ChangeRoleView(discord.ui.View):
    """Кнопки изменения роли в лог-канале."""

    def __init__(self, member: discord.Member, male_id: int, female_id: int):
        super().__init__(timeout=None)
        self.member = member
        self.male_id = male_id
        self.female_id = female_id

    @discord.ui.button(label="Сменить на ♀", style=discord.ButtonStyle.primary, emoji="🐾")
    async def set_female(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        await self._change(interaction, self.female_id, self.male_id, "♀")

    @discord.ui.button(label="Сменить на ♂", style=discord.ButtonStyle.primary, emoji="🐾")
    async def set_male(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        await self._change(interaction, self.male_id, self.female_id, "♂")

    @discord.ui.button(label="🔨 Бан", style=discord.ButtonStyle.danger)
    async def ban_member(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Только администраторы и выше
        admin_ids = [
            1573422768421077063,  # Администратор
            1573680796475195482,  # Главный администратор
            1573422762205257763,  # Владелец
            1573680800233426984,  # Владелица
        ]
        is_admin = interaction.user.guild_permissions.administrator or any(
            r.id in admin_ids for r in interaction.user.roles
        )
        if not is_admin:
            await interaction.response.send_message("Только администраторы могут банить.", ephemeral=True)
            return
        await interaction.response.send_modal(BanModal(self.member))

    async def _change(self, interaction: discord.Interaction, give_id: int, remove_id: int, symbol: str):
        guild = interaction.guild
        member = guild.get_member(self.member.id)
        if not member:
            await interaction.response.send_message("Участник покинул сервер.", ephemeral=True)
            return
        give_role   = guild.get_role(give_id)
        remove_role = guild.get_role(remove_id)
        try:
            if remove_role and remove_role in member.roles:
                await member.remove_roles(remove_role, reason=f"Смена роли от {interaction.user}")
            if give_role:
                await member.add_roles(give_role, reason=f"Смена роли от {interaction.user}")
        except discord.Forbidden:
            await interaction.response.send_message("Нет прав изменять роли.", ephemeral=True)
            return
        # Обновить embed
        old_embed = interaction.message.embeds[0] if interaction.message.embeds else None
        new_embed = discord.Embed(
            title=f"✅ Верифицирован как {symbol}",
            description=old_embed.description if old_embed else member.mention,
            color=discord.Color.green(),
            timestamp=datetime.datetime.now(),
        )
        new_embed.set_thumbnail(url=member.display_avatar.url)
        new_embed.add_field(name="ID", value=str(member.id), inline=True)
        new_embed.add_field(name="Роль", value=give_role.mention if give_role else symbol, inline=True)
        new_embed.add_field(name="Изменил", value=interaction.user.mention, inline=True)
        await interaction.response.edit_message(embed=new_embed, view=self)


class PickMemberView(discord.ui.View):
    """Временный дропдаун с актуальным списком гостей."""

    def __init__(self, options: list[discord.SelectOption]):
        super().__init__(timeout=60)
        select = discord.ui.Select(
            placeholder="Выбери гостя из проходки...",
            options=options,
            min_values=1,
            max_values=1,
        )
        select.callback = self._on_select
        self.add_item(select)

    async def _on_select(self, interaction: discord.Interaction):
        member_id = int(interaction.data["values"][0])
        member = interaction.guild.get_member(member_id)
        if not member:
            await interaction.response.send_message("Участник не найден.", ephemeral=True)
            return
        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return
        male_id, female_id, _ = _get_ids(interaction.guild.id)
        if _already_verified(member, male_id, female_id):
            await interaction.response.send_message(f"{member.mention} уже верифицирован.", ephemeral=True)
            return
        voice_name = "🔇 · не в войсе"
        if member.voice and member.voice.channel:
            voice_name = f"🔊 · {member.voice.channel.name}"
        embed = _make_embed(member, voice_name)
        view = VerifyView(member=member, verifier=interaction.user)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        self.stop()


class VerifyPanelView(discord.ui.View):
    """Persistent панель верификации для стаффа: дропдаун + кнопка Пинг."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Пинг",
        style=discord.ButtonStyle.secondary,
        emoji="🔔",
        custom_id="verify_panel_ping",
    )
    async def ping(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        male_id, female_id, _ = _get_ids(interaction.guild.id)
        waiting = []
        for vc in interaction.guild.voice_channels:
            if "роходка" in vc.name or "проходка" in vc.name.lower():
                for m in vc.members:
                    if not _already_verified(m, male_id, female_id):
                        waiting.append(f"{m.mention} — {vc.name}")
        if not waiting:
            await interaction.response.send_message("Нет гостей в проходках.", ephemeral=True)
            return
        await interaction.response.send_message(
            "🔔 Гости в проходках:\n" + "\n".join(waiting), ephemeral=True
        )

    @discord.ui.button(
        label="Выбрать гостя",
        style=discord.ButtonStyle.primary,
        emoji="🐾",
        custom_id="verify_panel_pick",
    )
    async def pick(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return
        male_id, female_id, _ = _get_ids(interaction.guild.id)
        options = []
        for vc in interaction.guild.voice_channels:
            if "роходка" in vc.name or "проходка" in vc.name.lower():
                for m in vc.members:
                    if not _already_verified(m, male_id, female_id):
                        options.append(discord.SelectOption(
                            label=m.display_name[:25],
                            description=vc.name[:50],
                            value=str(m.id),
                        ))
        if not options:
            await interaction.response.send_message("Нет гостей в проходках.", ephemeral=True)
            return
        options = options[:25]
        view = PickMemberView(options)
        await interaction.response.send_message("Выбери гостя:", view=view, ephemeral=True)


class Verify(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self._ready_scan_done = False

    @commands.Cog.listener()
    async def on_ready(self):
        # Один раз за старт: роль новичка получает запрет говорить в проходках,
        # личные запреты и старые серверные мьюты подчищаем.
        if self._ready_scan_done:
            return
        self._ready_scan_done = True
        for guild in self.bot.guilds:
            try:
                channels = await _sync_passage_overwrites(guild)
                personal = await _clear_member_overwrites(guild)
                mutes = await _clear_server_mutes(guild)
                logger.info(
                    "Проходка: роль настроена в %s каналах, снято личных запретов %s, серверных мьютов %s",
                    channels,
                    personal,
                    mutes,
                )
            except (discord.Forbidden, discord.HTTPException):
                continue

        # Временные недопуски: просроченные снять, будущие досчитать после рестарта
        try:
            resumed = await _resume_temp_denials(self.bot)
            if resumed:
                logger.info("Временные недопуски восстановлены: %s", resumed)
        except Exception:  # noqa: BLE001 — не должны падать из-за одного гильд-файла
            logger.exception("Не смог восстановить временные недопуски")

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.bot:
            return
        role = await _ensure_unverified_role(member.guild)
        if role is None:
            return
        try:
            await member.add_roles(role, reason="Новичок: до верификации")
        except (discord.Forbidden, discord.HTTPException):
            pass
        # Роль могли создать только что — тогда права в проходках ещё не стоят
        await _sync_passage_overwrites(member.guild)

    @commands.Cog.listener()
    async def on_voice_state_update(
        self,
        member: discord.Member,
        before: discord.VoiceState,
        after: discord.VoiceState,
    ):
        if member.bot or member.guild is None:
            return

        # Мут держится на роли новичка и только в проходках. Серверный мьют
        # на человеке — всегда хвост старых сборок: снимаем, не спрашивая.
        if not getattr(after, "mute", False):
            return
        if _staff_mute_entry(member.guild.id, member.id) is not None:
            return
        await _clear_global_mute(member, "Снят серверный мьют: мут только по роли в проходке")

    @commands.Cog.listener()
    async def on_member_update(self, before: discord.Member, after: discord.Member):
        if after.bot or before.roles == after.roles:
            return
        if _staff_mute_entry(after.guild.id, after.id) is not None:
            return
        voice = getattr(after, "voice", None)
        if voice is not None and getattr(voice, "mute", False):
            await _clear_global_mute(
                after, "Снят серверный мьют после смены ролей: мут только по роли в проходке"
            )

    @app_commands.command(name="voice_diag", description="Почему человек не может говорить (только стафф)")
    @app_commands.describe(member="Кого проверяем")
    async def voice_diag(self, interaction: discord.Interaction, member: discord.Member):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return

        guild = interaction.guild
        voice = getattr(member, "voice", None)
        uv_role = _find_unverified_role(guild)
        lines = [
            f"серверный мьют: **{'да' if voice and voice.mute else 'нет'}**",
            f"сам себя заглушил: **{'да' if voice and voice.self_mute else 'нет'}**",
            f"наушники выключены: **{'да' if voice and voice.deaf else 'нет'}**",
            f"роль новичка: **{'есть' if uv_role is not None and uv_role in member.roles else 'нет'}**",
        ]
        can_mute = _can_mute_members(guild)
        lines.append(f"бот может снимать мьют: **{'да' if can_mute else 'нет — нет права «Заглушать участников»'}**")

        channel = voice.channel if voice else None
        if channel is not None:
            perms = channel.permissions_for(member)
            lines.append(f"канал: **#{channel.name}**")
            lines.append(f"право говорить здесь: **{'да' if perms.speak else 'нет'}**")
            lines.append("запреты канала: " + _speak_overwrites(channel))
            category = getattr(channel, "category", None)
            if category is not None:
                lines.append(f"категория «{category.name}»: " + _speak_overwrites(category))
            else:
                lines.append("категория: нет")
        else:
            lines.append("в войсе: **нет**")

        embed = discord.Embed(
            title="🔎 Диагностика микрофона",
            description="\n".join(lines),
            color=discord.Color.from_str("#a9c9ff"),
        )
        roles = [r.mention for r in member.roles if r != guild.default_role]
        embed.add_field(name="Роли", value=", ".join(roles)[:1000] or "нет", inline=False)
        embed.set_footer(text=f"сборка {BUILD}")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="verify", description="Верифицировать участника (только стафф)")
    @app_commands.describe(member="Участник которого верифицируем")
    async def verify(self, interaction: discord.Interaction, member: discord.Member):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return

        block = _dayoff_block(interaction)
        if block:
            await interaction.response.send_message(block, ephemeral=True)
            return

        male_id, female_id, _ = _get_ids(interaction.guild.id)

        if _already_verified(member, male_id, female_id):
            await interaction.response.send_message(
                f"{member.mention} уже верифицирован.", ephemeral=True
            )
            return

        # Найти голосовой канал участника
        voice_name = "🔇 · не в войсе"
        if member.voice and member.voice.channel:
            voice_name = f"🔊 · {member.voice.channel.name}"

        embed = _make_embed(member, voice_name)
        view = VerifyView(member=member, verifier=interaction.user)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @app_commands.command(name="unverify", description="Снять верификацию (только стафф)")
    @app_commands.describe(member="Участник")
    async def unverify(self, interaction: discord.Interaction, member: discord.Member):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return

        male_id, female_id, _ = _get_ids(interaction.guild.id)
        roles_to_remove = [r for r in member.roles if r.id in (male_id, female_id)]
        if not roles_to_remove:
            await interaction.response.send_message(
                f"{member.mention} не верифицирован.", ephemeral=True
            )
            return

        await member.remove_roles(*roles_to_remove, reason=f"Снятие верификации от {interaction.user}")

        # Возвращаем роль новичка и, если сидит в проходке, снова закрываем микрофон
        uv_role = await _ensure_unverified_role(interaction.guild)
        if uv_role is not None:
            try:
                await member.add_roles(uv_role, reason="Снятие верификации")
            except (discord.Forbidden, discord.HTTPException):
                pass
        # Мут в проходке включится сам: у человека снова роль новичка
        await _sync_passage_overwrites(interaction.guild)

        await interaction.response.send_message(
            f"✅ Верификация снята с {member.mention}.", ephemeral=True
        )

    @app_commands.command(name="mute", description="Заглушить участника (только стафф)")
    @app_commands.describe(
        member="Кого глушим",
        minutes="На сколько минут (0 — пока не снимут вручную)",
        reason="Причина",
    )
    async def mute(
        self,
        interaction: discord.Interaction,
        member: discord.Member,
        minutes: int = 0,
        reason: str = "",
    ):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        if member.bot:
            await interaction.response.send_message("Ботов не глушим.", ephemeral=True)
            return
        if not _can_mute_members(interaction.guild):
            await interaction.response.send_message(
                "У бота нет права «Заглушать участников» — без него мьют не поставить. "
                "Настройки сервера → роли → роль бота.",
                ephemeral=True,
            )
            return

        if member.id == interaction.guild.owner_id:
            await interaction.response.send_message(
                "Владельца сервера заглушить нельзя — Discord не разрешает это ни одному боту.",
                ephemeral=True,
            )
            return

        me = interaction.guild.me
        if me is not None and getattr(member, "top_role", None) is not None and member.top_role >= me.top_role:
            await interaction.response.send_message(
                "Не могу: роль участника выше или равна роли бота.\n"
                f"Роль бота: {me.top_role.mention}, роль участника: {member.top_role.mention}.\n"
                "Подними роль бота выше в «Настройки сервера → Роли».",
                ephemeral=True,
            )
            return

        try:
            await member.edit(mute=True, reason=f"Мут от {interaction.user}: {reason}"[:400])
        except (discord.Forbidden, discord.HTTPException):
            await interaction.response.send_message(
                "Не смог заглушить: проверь право «Заглушать участников» и что роль бота выше роли участника.",
                ephemeral=True,
            )
            return

        until = 0.0
        if minutes and minutes > 0:
            until = datetime.datetime.now(datetime.timezone.utc).timestamp() + minutes * 60
        _save_staff_mute(
            interaction.guild.id,
            member.id,
            {
                "until": until,
                "by": interaction.user.id,
                "reason": reason[:200],
                "at": datetime.datetime.now().strftime("%d.%m.%Y %H:%M"),
            },
        )

        text = f"🔇 {member.mention} заглушен"
        if minutes and minutes > 0:
            text += f" на **{minutes} мин.**"
        if reason:
            text += f"\nПричина: {reason}"
        await interaction.response.send_message(text, ephemeral=True)

        if minutes and minutes > 0:
            asyncio.create_task(self._auto_unmute(interaction.guild.id, member.id, minutes * 60))

    async def _auto_unmute(self, guild_id: int, member_id: int, seconds: int):
        await asyncio.sleep(seconds)
        if _staff_mute_entry(guild_id, member_id) is not None:
            return  # успели замутить заново — не мешаем
        _save_staff_mute(guild_id, member_id, None)
        guild = self.bot.get_guild(guild_id) if self.bot else None
        if guild is None:
            return
        member = guild.get_member(member_id)
        if member is not None:
            await _clear_global_mute(member, "Мут истёк")

    @app_commands.command(name="unmute", description="Снять мут с гостя в проходке (только стафф)")
    @app_commands.describe(member="Кого размутить")
    async def unmute(self, interaction: discord.Interaction, member: discord.Member):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        if member.bot:
            await interaction.response.send_message("Ботам мут не нужен.", ephemeral=True)
            return

        _save_staff_mute(interaction.guild.id, member.id, None)
        removed = await _unmute_guest(member, f"Размутил {interaction.user}")
        if not removed:
            await interaction.response.send_message(
                "Снимать нечего: мьюта на человеке нет. Если не слышно — проверь его "
                "«Заглушить»/«Выключить звук» в самом клиенте, это его кнопки, не сервер.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            f"🔊 {member.mention} размучен: " + ", ".join(removed) + ".\n"
            "Если не слышно — пусть перезайдёт в канал.",
            ephemeral=True,
        )

    @app_commands.command(
        name="unmute_all",
        description="Снять серверные мьюты со всех, кто сейчас в войсах (только стафф)",
    )
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def unmute_all(self, interaction: discord.Interaction):
        if not _is_staff(interaction.user):
            await interaction.response.send_message("Нет прав.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        cleared = await _clear_server_mutes(interaction.guild, f"Размутил {interaction.user}")
        await interaction.followup.send(
            f"🔊 Снято серверных мьютов: **{cleared}**.\n"
            f"В проходке новички всё равно молчат — это право роли, а не мьют человеку.",
            ephemeral=True,
        )

    @app_commands.command(name="verify_stats", description="Статистика верификаций")
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.checks.has_permissions(manage_guild=True)
    async def verify_stats(self, interaction: discord.Interaction):
        log = load(LOG_FILE, {})
        total  = len(log)
        male   = sum(1 for v in log.values() if v.get("gender") == "male")
        female = sum(1 for v in log.values() if v.get("gender") == "female")
        embed = discord.Embed(title="📊 Статистика верификаций", color=discord.Color.from_str("#a9c9ff"))
        embed.add_field(name="Всего", value=str(total),  inline=True)
        embed.add_field(name="♂",     value=str(male),   inline=True)
        embed.add_field(name="♀",     value=str(female), inline=True)

        rows = staff_top(interaction.guild.id, 5)
        if rows:
            medals = ["🥇", "🥈", "🥉", "▫️", "▫️"]
            embed.add_field(
                name="Топ хелперов",
                value="\n".join(
                    f"{medals[i]} <@{uid}> — {info.get('verified_total', 0)} вериф."
                    for i, (uid, info) in enumerate(rows)
                ),
                inline=False,
            )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="post_team", description="Запостить состав команды в канал")
    @app_commands.describe(channel="Канал куда постить (обычно 🧸--наша-команда)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def post_team(self, interaction: discord.Interaction, channel: discord.TextChannel):
        embed = discord.Embed(
            color=discord.Color.from_str("#a9c9ff"),
        )
        embed.add_field(
            name="Лапки, которые заботятся о доме",
            value=(
                "<@&1573422762205257763> — хозяин дома.\n"
                "<@&1573680800233426984> — хозяйка дома.\n"
                "<@&1573680796475195482> — комьюнити менеджер.\n"
                "<@&1574078485075333130> — главный администратор.\n"
                "<@&1573422768421077063> — порядок на сервере."
            ),
            inline=False,
        )
        embed.add_field(name="\u3000", value="\u3000", inline=False)
        embed.add_field(
            name="Чтобы всем было спокойно",
            value=(
                "<@&1573680792679489556> — порядок в чатах и голосе.\n"
                "<@&1573422776919007424> — порядок в чатах и голосе.\n"
                "<@&1573422779376865280> — знакомство с новыми участниками."
            ),
            inline=False,
        )
        embed.add_field(name="\u3000", value="\u3000", inline=False)
        embed.add_field(
            name="Чтобы было интересно",
            value="Хочешь быть рядом? <#1573422995811344466>",
            inline=False,
        )
        await channel.send(embed=embed)
        await interaction.response.send_message(f"✅ Запощено в {channel.mention}", ephemeral=True)

    @app_commands.command(name="post_welcome", description="Запостить embed с кнопкой в канал знакомства")
    @app_commands.describe(channel="Канал куда постить (обычно 👋--знакомство)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def post_welcome(self, interaction: discord.Interaction, channel: discord.TextChannel):
        embed = discord.Embed(
            title="Добро пожаловать домой",
            description=(
                "Заходи в 🍑 · Проходка и жди — добрая лапка поможет освоиться.\n\n"
                "Нажми кнопку ниже, чтобы позвать хелпера 🐾"
            ),
            color=discord.Color.from_str("#a9c9ff"),
        )
        await channel.send(embed=embed, view=CallHelperView())
        await interaction.response.send_message(f"✅ Запощено в {channel.mention}", ephemeral=True)

    @app_commands.command(name="post_rules", description="Запостить правила сервера в канал")
    @app_commands.describe(channel="Канал куда постить правила (обычно 📜--правила)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def post_rules(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        COLOR = 0xa9c9ff
        FOOTER = "ROET DELUXE • ПРАВИЛА СООБЩЕСТВА"

        def emb(title, fields, n):
            e = discord.Embed(title=title, color=COLOR)
            e.set_footer(text=f"{FOOTER}  /  {n}")
            for f in fields:
                e.add_field(name=f[0], value=f[1], inline=False)
            return e

        await channel.send(embed=discord.Embed(
            title="ROET DELUXE • ПРАВИЛА СЕРВЕРА",
            description=(
                "Мы придерживаемся [Discord ToS](https://discord.com/terms) и "
                "[Community Guidelines](https://discord.com/guidelines).\n\n"
                "**Разделы:** 01 Общение · 02 Текстовые каналы · 03 Голосовые комнаты\n"
                "04 Профили · 05–06 Сразу бан · 07 Наказания"
            ),
            color=COLOR,
        ))
        import asyncio
        await asyncio.sleep(0.5)
        embeds = [
            emb("01 · ОБЩЕНИЕ И УВАЖЕНИЕ", [
                ("1.1 · Оскорбления", "Запрещены унижения, оскорбления близких и провокации.\n> **Наказание:** Предупреждение → мут 1 час."),
                ("1.2 · Личные границы", "Не навязывайте общение и не преследуйте участников.\n> **Наказание:** Предупреждение → мут 2 часа."),
                ("1.3 · Провокационные споры", "Не разжигайте конфликты на политической и религиозной почве.\n> **Наказание:** Предупреждение → мут 2 часа."),
            ], "02 из 08"),
            emb("02 · ТЕКСТОВЫЕ КАНАЛЫ", [
                ("2.1 · Спам и флуд", "Не засоряйте чат повторяющимися сообщениями и капсом.\n> **Наказание:** Предупреждение → мут 30 минут."),
                ("2.2 · Назначение канала", "Пишите по теме канала. Команды ботов — в 🧺 корзина.\n> **Наказание:** Предупреждение → мут 30 минут."),
                ("2.3 · Упоминания", "Не отмечайте участников многократно без причины.\n> **Наказание:** Предупреждение → мут 1 час."),
            ], "03 из 08"),
            emb("03 · ГОЛОСОВЫЕ КОМНАТЫ", [
                ("3.1 · Микрофон", "Запрещены крики, помехи и усиление микрофона.\n> **Наказание:** Предупреждение → мут 1 час."),
                ("3.2 · Помехи общению", "Не перебивайте намеренно и не мешайте беседе.\n> **Наказание:** Предупреждение → мут 1 час."),
                ("3.3 · Трансляции", "На трансляции распространяются те же запреты на контент.\n> **Наказание:** Предупреждение → мут 1 час."),
            ], "04 из 08"),
            emb("04 · ПРОФИЛИ И ОБРАЩЕНИЯ", [
                ("4.1 · Ник и профиль", "Не используйте оскорбительные ники и не копируйте профили стаффа.\n> **Наказание:** Требование исправить → мут 1 час при отказе."),
                ("4.2 · Жалобы", "Не подделывайте доказательства и не спамьте обращениями.\n> **Наказание:** Предупреждение → мут 1 час."),
            ], "05 из 08"),
            emb("05 · СРАЗУ БАН — БЕЗОПАСНОСТЬ", [
                ("\u200b", "**За любой из пунктов — бессрочный бан без предупреждения.**"),
                ("5.1 · Личные данные и угрозы", "Запрещены доксинг, шантаж, угрозы и публикация чужих данных."),
                ("5.2 · Запрещённый контент", "Запрещены порнография, жестокость и сексуализация несовершеннолетних."),
                ("5.3 · Дискриминация", "Запрещены призывы к насилию и унижение по любым признакам."),
                ("5.4 · Травля", "Запрещены рейды, организованная травля и атаки на сервер."),
            ], "06 из 08"),
            emb("06 · СРАЗУ БАН — ОБМАН", [
                ("\u200b", "**За любой из пунктов — бессрочный бан без предупреждения.**"),
                ("6.1 · Мошенничество", "Запрещены фишинг, кража аккаунтов и вредоносные файлы."),
                ("6.2 · Реклама", "Без согласования запрещена реклама серверов и услуг."),
                ("6.3 · Обход наказаний", "Запрещено обходить мут и бан через другие аккаунты."),
            ], "07 из 08"),
            emb("07 · НАКАЗАНИЯ И ОБРАЩЕНИЯ", [
                ("Градация", "Первое нарушение — предупреждение. Повтор в 48 часов — мут."),
                ("Повторные нарушения", "3 мута за 48 часов → 1 варн. 3 варна → бан на 30 дней."),
                ("Куда обратиться", "Создай тикет в 🎫 поддержка. Укажи пункт и приложи доказательства."),
            ], "08 из 08"),
        ]
        for e in embeds:
            await channel.send(embed=e)
            await asyncio.sleep(0.5)

        await interaction.followup.send(f"✅ Правила запощены в {channel.mention}", ephemeral=True)

    @app_commands.command(name="post_map", description="Запостить карту сервера: маршрут, чаты, планы")
    @app_commands.describe(channel="Канал куда постить карту")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    async def post_map(self, interaction: discord.Interaction, channel: discord.TextChannel):
        await interaction.response.defer(ephemeral=True)
        taken: set = set()
        unresolved = []
        embeds = []
        for title, entries in MAP_SECTIONS:
            e = discord.Embed(title=title, color=discord.Color.from_str("#a9c9ff"))
            lines = []
            for pattern, emoji, desc in entries:
                ch = _find_channel(interaction.guild, pattern, taken)
                if ch:
                    taken.add(ch.id)
                    lines.append(f"{emoji} {ch.mention} — {desc}")
                else:
                    unresolved.append(pattern)
                    lines.append(f"{emoji} `{pattern}` — {desc}")
            if title == "Планы на вечер":
                lines.append(MAP_HELPER_LINE)
            e.description = "\n".join(lines)
            embeds.append(e)

        await channel.send(embeds=embeds)
        if unresolved:
            await interaction.followup.send(
                f"✅ Запощено в {channel.mention}. Не нашёл каналы: "
                + ", ".join(f"`{p}`" for p in unresolved)
                + " — пришли верные имена, поправлю.",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"✅ Запощено в {channel.mention}, все каналы нашлись.", ephemeral=True
            )

    @app_commands.command(name="setup_verify", description="Настроить верификацию и поставить панель")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        log_channel="Канал для логов верификаций",
        panel_channel="Канал стаффа где ставится панель с дропдауном",
        role_male="Роль ♂",
        role_female="Роль ♀",
        unverified_role="Роль новичка до верификации (по умолчанию создам сам)",
    )
    @app_commands.checks.has_permissions(administrator=True)
    async def setup_verify(
        self,
        interaction: discord.Interaction,
        log_channel: discord.TextChannel,
        panel_channel: discord.TextChannel = None,
        role_male: discord.Role = None,
        role_female: discord.Role = None,
        unverified_role: discord.Role = None,
    ):
        data = load(SETTINGS_FILE, {})
        cfg = data.setdefault(str(interaction.guild.id), {})
        cfg["log_channel_id"] = log_channel.id
        if role_male:
            cfg["role_male"] = role_male.id
        if role_female:
            cfg["role_female"] = role_female.id
        if unverified_role:
            cfg["unverified_role_id"] = unverified_role.id
        save(SETTINGS_FILE, data)

        if unverified_role is None:
            # Роль новичка создаём сразу, чтобы гости получали её с первой секунды
            made = await _ensure_unverified_role(interaction.guild)
            if made is not None:
                unverified_role = made

        if panel_channel:
            panel_embed = discord.Embed(
                title="🔑 Доступ",
                description="Участники ожидающие верификации. Выбери из списка.",
                color=discord.Color.from_str("#a9c9ff"),
            )
            await panel_channel.send(embed=panel_embed, view=VerifyPanelView())

        embed = discord.Embed(title="✅ Верификация настроена", color=discord.Color.green())
        embed.add_field(name="Логи", value=log_channel.mention, inline=True)
        if panel_channel:
            embed.add_field(name="Панель", value=panel_channel.mention, inline=True)
        if role_male:
            embed.add_field(name="♂", value=role_male.mention, inline=True)
        if role_female:
            embed.add_field(name="♀", value=role_female.mention, inline=True)
        if unverified_role:
            embed.add_field(name="Новичок", value=unverified_role.mention, inline=True)
        await interaction.response.send_message(embed=embed, ephemeral=True)


class CallHelperView(discord.ui.View):
    """Persistent кнопка «Вызвать Хелпера» в канале знакомства."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Вызвать Хелпера",
        style=discord.ButtonStyle.primary,
        emoji="🐾",
        custom_id="call_helper",
    )
    async def call_helper(self, interaction: discord.Interaction, button: discord.ui.Button):
        member = interaction.user

        # Не даём спамить — проверяем уже верифицирован ли
        male_id, female_id, log_ch_id = _get_ids(interaction.guild.id)
        if _already_verified(member, male_id, female_id):
            await interaction.response.send_message(
                "Ты уже верифицирован 🐾", ephemeral=True
            )
            return

        # Найти голосовой канал
        voice_name = "не в войсе"
        if member.voice and member.voice.channel:
            voice_name = member.voice.channel.name

        # Пинг хелперов в канал логов
        cfg = load(SETTINGS_FILE, {}).get(str(interaction.guild.id), {})
        log_ch_id_int = cfg.get("log_channel_id")
        staff_ch_id   = cfg.get("staff_channel_id") or log_ch_id_int

        embed = discord.Embed(
            title="🔔 Нужна верификация",
            description=f"{member.mention} ждёт хелпера",
            color=discord.Color.from_str("#a9c9ff"),
        )
        embed.set_thumbnail(url=member.display_avatar.url)
        embed.add_field(name="Участник", value=f"{member} (`{member.id}`)", inline=False)
        embed.add_field(name="Проходка", value=voice_name, inline=True)

        # Найти роль хелпера для пинга
        helper_role = discord.utils.get(interaction.guild.roles, name="Хелпер")
        ping = helper_role.mention if helper_role else "@Хелпер"

        if staff_ch_id:
            ch = interaction.guild.get_channel(int(staff_ch_id))
            if ch:
                await ch.send(content=ping, embed=embed)

        await interaction.response.send_message(
            "Позвал хелпера — жди в проходке 🐾", ephemeral=True
        )


async def setup(bot: commands.Bot):
    bot.add_view(CallHelperView())
    bot.add_view(VerifyPanelView())
    await bot.add_cog(Verify(bot))
