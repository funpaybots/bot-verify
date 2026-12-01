# -*- coding: utf-8 -*-
"""Предупреждения: /warn, /warnings, /unwarn, /clearwarns.

Вариативные правила — пороги автонаказаний настраиваются в data/warn_settings.json.
"""

import datetime
import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from cogs.staff_core import is_staff
from storage import load, save

WARN_FILE = "warnings.json"
SETTINGS_FILE = "warn_settings.json"

log = logging.getLogger(__name__)

COLOR = 0xFFC24B  # янтарный

# пороги по умолчанию: сколько варнов → какое действие
DEFAULT_RULES = [
    {"count": 3, "action": "timeout", "minutes": 60},
    {"count": 5, "action": "timeout", "minutes": 1440},
    {"count": 7, "action": "kick"},
    {"count": 10, "action": "ban", "delete_days": 1},
]


def _now_str() -> str:
    return datetime.datetime.now().strftime("%d.%m.%Y %H:%M")


def _fmt_dt(dt: datetime.datetime) -> str:
    return discord.utils.format_dt(dt, "R")


def _rules(guild_id: int) -> list:
    data = load(SETTINGS_FILE, {})
    rules = data.get(str(guild_id), {}).get("rules")
    return rules if isinstance(rules, list) and rules else DEFAULT_RULES


def _warn_list(guild_id: int, user_id: int) -> list:
    data = load(WARN_FILE, {})
    return data.get(str(guild_id), {}).get(str(user_id), [])


def _add_warn(guild_id: int, user_id: int, record: dict) -> list:
    data = load(WARN_FILE, {})
    guild_data = data.setdefault(str(guild_id), {})
    guild_data.setdefault(str(user_id), []).append(record)
    save(WARN_FILE, data)
    return guild_data[str(user_id)]


def _remove_warn(guild_id: int, user_id: int, index: int) -> Optional[dict]:
    """Удалить варн по номеру (1-based). None — если не найден."""
    data = load(WARN_FILE, {})
    guild_data = data.get(str(guild_id), {})
    records = guild_data.get(str(user_id), [])
    if not 1 <= index <= len(records):
        return None
    removed = records.pop(index - 1)
    if records:
        guild_data[str(user_id)] = records
    else:
        guild_data.pop(str(user_id), None)
    save(WARN_FILE, data)
    return removed


def _clear_warns(guild_id: int, user_id: int) -> int:
    data = load(WARN_FILE, {})
    guild_data = data.get(str(guild_id), {})
    removed = len(guild_data.get(str(user_id), []))
    if str(user_id) in guild_data:
        del guild_data[str(user_id)]
        save(WARN_FILE, data)
    return removed


def _embed(title: str, color: int = COLOR) -> discord.Embed:
    return discord.Embed(title=title, color=color, timestamp=discord.utils.utcnow())


class ModWarnings(commands.Cog):
    """Система предупреждений для стаффа."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    # ── проверки ──

    @staticmethod
    def _target_check(interaction: discord.Interaction, user: discord.Member) -> Optional[str]:
        if interaction.guild is None:
            return "Команда работает только на сервере."
        if user.id == interaction.user.id:
            return "Нельзя выдать предупреждение самому себе."
        if user.id == interaction.client.user.id:
            return "Я не могу предупредить сам себя."
        me = interaction.guild.me
        author = interaction.user
        if user.id == interaction.guild.owner_id:
            return "Это владелец сервера — над ним не работает."
        if not isinstance(author, discord.Member):
            return "Нужна роль на сервере."
        if author.id != interaction.guild.owner_id and user.top_role >= author.top_role:
            return "Роль участника не ниже твоей."
        if me is not None and user.top_role >= me.top_role:
            return "Роль участника не ниже роли бота — подними роль бота в настройках."
        return None

    # ── /warn ──

    @app_commands.command(name="warn", description="Выдать предупреждение участнику")
    @app_commands.guild_only()
    @app_commands.describe(user="Кому", reason="За что", silent="Не отправлять ЛС участнику")
    async def warn(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        reason: str,
        silent: bool = False,
    ) -> None:
        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "❌ Эта команда для стаффа.", ephemeral=True
            )
        problem = self._target_check(interaction, user)
        if problem:
            return await interaction.response.send_message(f"❌ {problem}", ephemeral=True)

        await interaction.response.defer()

        records = _add_warn(
            interaction.guild_id,
            user.id,
            {
                "reason": reason,
                "mod": str(interaction.user),
                "mod_id": interaction.user.id,
                "date": _now_str(),
                "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            },
        )
        total = len(records)

        # автонаказание по порогу
        действие = ""
        for rule in sorted(_rules(interaction.guild_id), key=lambda r: r.get("count", 999)):
            if total == rule.get("count"):
                действие = await self._apply_rule(interaction, user, rule, total)
                break

        # ЛС участнику
        if not silent:
            try:
                await user.send(
                    f"⚠️ **Предупреждение** на сервере «{interaction.guild.name}»\n"
                    f"Причина: {reason}\n"
                    f"Всего предупреждений: **{total}**"
                )
            except discord.HTTPException:
                pass  # ЛС закрыты — не ошибка

        embed = _embed("⚠️ Предупреждение")
        embed.add_field(name="Участник", value=f"{user.mention} ({user.id})", inline=False)
        embed.add_field(name="Причина", value=reason[:1024], inline=False)
        embed.add_field(name="Модератор", value=interaction.user.mention, inline=True)
        embed.add_field(name="Всего", value=f"**{total}**", inline=True)
        if действие:
            embed.description = действие
            embed.color = discord.Color.orange()

        await interaction.followup.send(embed=embed)

    async def _apply_rule(self, interaction, user, rule, total) -> str:
        action = rule.get("action")
        try:
            if action == "timeout":
                minutes = int(rule.get("minutes", 60))
                await user.timeout(
                    datetime.timedelta(minutes=minutes), reason=f"Авто-мут: {total} предупреждений"
                )
                return f"🔇 Авто-мут на {minutes} мин. ({total}-е предупреждение)"
            if action == "kick":
                try:
                    await user.send(f"Ты кикнут с «{interaction.guild.name}»: {total} предупреждений.")
                except discord.HTTPException:
                    pass
                await user.kick(reason=f"Авто-кик: {total} предупреждений")
                return f"👢 Авто-кик ({total}-е предупреждение)"
            if action == "ban":
                days = int(rule.get("delete_days", 0))
                try:
                    await user.send(f"Ты забанен на «{interaction.guild.name}»: {total} предупреждений.")
                except discord.HTTPException:
                    pass
                await user.ban(
                    reason=f"Авто-бан: {total} предупреждений",
                    delete_message_seconds=days * 86400,
                )
                return f"⛔ Авто-бан ({total}-е предупреждение)"
        except discord.Forbidden:
            return (
                f"⚠️ Сработал порог ({total}), но у бота нет прав на «{action}». "
                "Подними роль бота выше роли участника."
            )
        except discord.HTTPException:
            return f"⚠️ Сработал порог ({total}), но Discord отклонил «{action}»."
        return ""

    # ── /warnings ──

    @app_commands.command(name="warnings", description="Показать предупреждения участника")
    @app_commands.guild_only()
    @app_commands.describe(user="Чьи предупреждения")
    async def warnings(self, interaction: discord.Interaction, user: discord.Member) -> None:
        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "❌ Эта команда для стаффа.", ephemeral=True
            )
        records = _warn_list(interaction.guild_id, user.id)
        if not records:
            return await interaction.response.send_message(
                f"У {user.mention} предупреждений нет.", ephemeral=True
            )

        start = max(1, len(records) - 9)
        lines = []
        for i, r in enumerate(records[-10:], start=start):
            lines.append(f"`{i}.` {r.get('date', '?')} — {r.get('reason', '')[:120]} — *{r.get('mod', '?')}*")

        embed = _embed(f"⚠️ Предупреждения: {user.display_name}")
        embed.description = "\n".join(lines)
        embed.add_field(name="Всего", value=f"**{len(records)}**", inline=True)
        порог = next((r_ for r_ in sorted(_rules(interaction.guild_id), key=lambda x: x.get("count", 999)) if r_.get("count", 0) > len(records)), None)
        if порог:
            embed.add_field(
                name="Следующий порог",
                value=f"{порог['count']} → {порог.get('action')}",
                inline=True,
            )
        if len(records) > 10:
            embed.set_footer(text=f"Показаны последние 10 из {len(records)}")
        await interaction.response.send_message(embed=embed)

    # ── /unwarn ──

    @app_commands.command(name="unwarn", description="Снять конкретное предупреждение по номеру")
    @app_commands.guild_only()
    @app_commands.describe(user="У кого", номер="Номер предупреждения из /warnings")
    async def unwarn(
        self,
        interaction: discord.Interaction,
        user: discord.Member,
        номер: app_commands.Range[int, 1],
    ) -> None:
        if not is_staff(interaction.user):
            return await interaction.response.send_message(
                "❌ Эта команда для стаффа.", ephemeral=True
            )
        removed = _remove_warn(interaction.guild_id, user.id, номер)
        if removed is None:
            total = len(_warn_list(interaction.guild_id, user.id))
            return await interaction.response.send_message(
                f"❌ У {user.mention} нет предупреждения №{номер} (всего: {total}).",
                ephemeral=True,
            )
        embed = _embed("🧹 Предупреждение снято", 0x5FBF7E)
        embed.add_field(name="Участник", value=user.mention, inline=True)
        embed.add_field(name="Снял", value=interaction.user.mention, inline=True)
        embed.add_field(
            name="Снятое",
            value=f"{removed.get('date', '?')} — {removed.get('reason', '')[:200]}",
            inline=False,
        )
        embed.add_field(
            name="Осталось",
            value=f"**{len(_warn_list(interaction.guild_id, user.id))}**",
            inline=True,
        )
        await interaction.response.send_message(embed=embed)

    # ── /clearwarns ──

    @app_commands.command(name="clearwarns", description="Обнулить все предупреждения участника")
    @app_commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.describe(user="Чьи предупреждения обнулить")
    async def clearwarns(self, interaction: discord.Interaction, user: discord.Member) -> None:
        removed = _clear_warns(interaction.guild_id, user.id)
        embed = _embed("🧹 Предупреждения обнулены", 0x5FBF7E)
        embed.add_field(name="Участник", value=user.mention, inline=True)
        embed.add_field(name="Удалено", value=f"**{removed}**", inline=True)
        embed.add_field(name="Кто", value=interaction.user.mention, inline=True)
        await interaction.response.send_message(embed=embed)


async def setup(bot: commands.Bot):
    await bot.add_cog(ModWarnings(bot))
