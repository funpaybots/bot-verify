# -*- coding: utf-8 -*-
import asyncio
import json
import logging
import os

import discord
from discord import app_commands
from discord.ext import commands

import backup
from backup import backup_loop
from version import BUILD

logger = logging.getLogger(__name__)


def _load_config():
    token = os.environ.get("DISCORD_BOT_TOKEN") or os.environ.get("BOT_TOKEN")
    guild_id = os.environ.get("GUILD_ID")

    config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(config_path):
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            if not token:
                token = cfg.get("token")
            if not guild_id:
                guild_id = cfg.get("guild_id")
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("Не удалось прочитать config.json: %s", e)

    if not token:
        raise RuntimeError(
            "Токен не найден. Укажи DISCORD_BOT_TOKEN / BOT_TOKEN в env или token в config.json"
        )

    guild_id = int(guild_id) if guild_id else None
    return token, guild_id


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    token, guild_id = _load_config()

    # Если GUILD_ID не задан через env/config — используем дефолтный
    if not guild_id:
        guild_id = 1573386089467748482

    intents = discord.Intents.default()
    # Нужен для on_member_join и выдачи роли новичка при входе
    intents.members = True

    bot = commands.Bot(command_prefix="!", intents=intents)
    bot.guild_id = guild_id
    synced_once = False
    backup_started = False

    @bot.event
    async def on_ready():
        nonlocal synced_once, backup_started
        logger.info("Залогинились как %s (id=%s) · сборка %s", bot.user, bot.user.id, BUILD)
        if not backup_started:
            backup_started = True
            bot.loop.create_task(backup_loop(bot))
            logger.info(
                "Авто-бэкап data/ запущен: каждые %s ч., храним %s",
                backup.INTERVAL_HOURS,
                backup.KEEP,
            )
        if synced_once:
            return
        synced_once = True

        try:
            if guild_id:
                guild = discord.Object(id=guild_id)
                bot.tree.copy_global_to(guild=guild)
                # Чистим глобальные копии: иначе Discord показывает по две одинаковые команды
                # (одна глобальная от старых запусков, одна гильдейная).
                bot.tree.clear_commands(guild=None)
                try:
                    await bot.tree.sync()
                except Exception as e:
                    logger.warning("Не смог очистить глобальные команды: %s", e)
                synced = await bot.tree.sync(guild=guild)
                names = sorted(
                    c.get("name", "?") if isinstance(c, dict) else getattr(c, "name", "?")
                    for c in synced
                )
                logger.info(
                    "Синкнуто %d команд на гильдию %d: %s",
                    len(synced), guild_id, ", ".join(names),
                )
            else:
                synced = await bot.tree.sync()
                logger.info("Синкнуто %d глобальных команд", len(synced))
        except discord.Forbidden:
            logger.error(
                "Синк команд запрещён (Missing Access): проверь, что бот приглашён на гильдию %s "
                "со scope bot+applications.commands.",
                guild_id,
            )
        except Exception as e:
            logger.exception("Не удалось синкнуть команды: %s", e)

    @bot.tree.error
    async def on_app_command_error(interaction: discord.Interaction, error):
        name = getattr(interaction.command, "name", "?")
        if isinstance(error, app_commands.MissingPermissions):
            msg = "🔒 Нужны права: " + ", ".join(error.missing_permissions) + "."
        elif isinstance(error, app_commands.CheckFailure):
            msg = "🔒 Эта команда тебе недоступна."
        elif isinstance(error, app_commands.CommandOnCooldown):
            msg = f"⏳ Не так часто. Подожди {error.retry_after:.0f} сек."
        else:
            logger.error("Ошибка команды /%s: %s", name, error)
            msg = f"⚠️ Ошибка: `{type(error).__name__}`"
        try:
            if interaction.response.is_done():
                await interaction.followup.send(msg, ephemeral=True)
            else:
                await interaction.response.send_message(msg, ephemeral=True)
        except Exception:
            logger.exception("Не удалось отправить сообщение об ошибке команды")

    # Коги (и persistent-вьюхи из их setup) грузим ДО подключения к гейтвею.
    for ext in ("cogs.verify", "cogs.staff", "cogs.warnings"):
        await bot.load_extension(ext)
        logger.info("Cog %s загружен", ext.split(".")[-1])
    # Сторож: бот на паузе, если хозяина (dev) нет на сервере.
    try:
        await bot.load_extension("guard")
        logger.info("Сторож загружен")
    except Exception as e:
        logger.error("ОШИБКА загрузки сторожа: %s", e)
    logger.info("Загружены коги: %s", ", ".join(sorted(bot.cogs)))

    await bot.start(token)
