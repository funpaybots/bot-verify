# -*- coding: utf-8 -*-
"""Сторож: бот на паузе, если хозяина (dev) нет на сервере.

Раз в 10 минут проверяем, что человек с OWNER_ID на сервере и у него
есть роль dev. Если его нет три проверки подряд (30 минут) — все
команды отвечают вежливым отказом, данные и роли не трогаются.
Вернулся и роль на месте — бот сам оживает, без рестарта.

Настройка (Bothost → Переменные):
  OWNER_ID      — Discord ID хозяина (обязательно, без него сторож выключен)
  DEV_ROLE_ID   — ID роли dev (необязательно, иначе ищем по имени)
  GUARD_MINUTES — период проверки в минутах, по умолчанию 10
  GUARD_MISSES  — сколько промахов подряд до паузы, по умолчанию 3

Сетевые сбои Discord не считаются промахами: пауза только когда
Discord явно ответил «такого участника нет» (404).
"""
import asyncio
import json
import logging
import os
import time

import discord
from discord import app_commands
from discord.ext import commands

import storage

log = logging.getLogger(__name__)

STATE_FILE = "guard.json"
DEFAULT_GUILD_ID = 1573386089467748482
DEFAULT_OWNER_ID = 677219386066599938
DEFAULT_DEV_ROLE_ID = 1573687750647881768
DEFAULT_ROLE_NAME = "dev"
DEFAULT_MINUTES = 10
DEFAULT_MISSES = 3

PAUSE_TEXT = (
    "🛑 Бот на паузе: хозяин (dev) не на сервере. "
    "Как только вернётся — всё заработает само."
)


def _env_int(name: str, default: int = 0) -> int:
    try:
        raw = str(os.environ.get(name, "")).strip()
        return int(raw) if raw else default
    except (TypeError, ValueError):
        return default


def _guild_from_config() -> int:
    """GUILD_ID из env или config.json, иначе — сервер Night Cat."""
    gid = _env_int("GUILD_ID")
    if gid:
        return gid
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                gid = int(json.load(f).get("guild_id") or 0)
        except (OSError, ValueError, json.JSONDecodeError):
            gid = 0
    return gid or DEFAULT_GUILD_ID


class Guard:
    """Проверяет присутствие хозяина и держит флаг паузы."""

    def __init__(self, bot, guild_id=None, owner_id=None, role_id=None,
                 role_name=DEFAULT_ROLE_NAME, minutes=None, misses=None):
        self.bot = bot
        self.guild_id = int(guild_id or _guild_from_config())
        self.owner_id = int(
            owner_id if owner_id is not None
            else (_env_int("OWNER_ID") or DEFAULT_OWNER_ID)
        )
        self.role_id = int(
            role_id if role_id is not None
            else (_env_int("DEV_ROLE_ID") or DEFAULT_DEV_ROLE_ID)
        )
        self.role_name = (role_name or DEFAULT_ROLE_NAME).strip().lower()
        self.check_seconds = max(60, (minutes or _env_int("GUARD_MINUTES", DEFAULT_MINUTES)) * 60)
        self.misses_to_pause = max(1, misses or _env_int("GUARD_MISSES", DEFAULT_MISSES))
        self.paused = False
        self.misses = 0
        self.reason = ""
        self.last_check = 0.0
        self._restore()

    # ── состояние ────────────────────────────────────────────────────────────
    @property
    def enabled(self) -> bool:
        return bool(self.owner_id and self.guild_id)

    def _restore(self):
        """Пауза переживает рестарт: иначе перезапуск = обход сторожа."""
        if not self.enabled:
            return
        state = storage.load(STATE_FILE, {})
        if state.get("paused"):
            self.paused = True
            self.reason = str(state.get("reason") or "")

    def _save(self):
        if not self.enabled:
            return
        storage.save(STATE_FILE, {"paused": self.paused, "reason": self.reason})

    # ── проверка ─────────────────────────────────────────────────────────────
    def has_role(self, member) -> bool:
        roles = list(getattr(member, "roles", []) or [])
        if self.role_id:
            return any(getattr(r, "id", None) == self.role_id for r in roles)
        return any(
            str(getattr(r, "name", "")).strip().lower() == self.role_name for r in roles
        )

    async def check_once(self):
        """Одна проверка. None — проверить не смогли (сеть/бот не на сервере)."""
        if not self.enabled:
            return None
        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            return None
        try:
            member = await guild.fetch_member(self.owner_id)
        except discord.NotFound:
            member = None
        except (discord.HTTPException, asyncio.TimeoutError) as e:
            log.warning("Сторож: проверка не удалась (%s) — не считаю промахом", e)
            return None

        self.last_check = time.time()
        ok = member is not None and self.has_role(member)
        if ok:
            self.misses = 0
            if self.paused:
                self.paused = False
                self.reason = ""
                self._save()
                log.warning("Сторож: хозяин вернулся — бот снова работает")
            return True

        self.misses += 1
        self.reason = "нет на сервере" if member is None else f"нет роли {self.role_name}"
        if self.misses >= self.misses_to_pause and not self.paused:
            self.paused = True
            self._save()
            log.error(
                "Сторож: %s, промахов подряд %s — бот на паузе",
                self.reason, self.misses,
            )
        return False

    async def run(self):
        await self.bot.wait_until_ready()
        while not self.bot.is_closed():
            try:
                await self.check_once()
            except Exception:
                log.exception("Сторож: сбой проверки")
            await asyncio.sleep(self.check_seconds)

    # ── гейт команд ──────────────────────────────────────────────────────────
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not self.paused:
            return True
        name = getattr(getattr(interaction, "command", None), "name", "")
        if name == "guard":
            return True
        try:
            await interaction.response.send_message(PAUSE_TEXT, ephemeral=True)
        except discord.HTTPException:
            pass
        return False

    def status_line(self) -> str:
        if not self.enabled:
            return "⚪ Сторож выключен: не задан OWNER_ID (Bothost → Переменные)."
        minutes = self.check_seconds // 60
        if self.paused:
            return (
                f"🛑 Пауза: {self.reason}. Проверка каждые {minutes} мин, "
                f"промахов подряд: {self.misses}."
            )
        if self.misses:
            return (
                f"🟡 Хозяин не найден ({self.reason}), промахов "
                f"{self.misses}/{self.misses_to_pause}. До паузы ещё "
                f"{self.misses_to_pause - self.misses} проверк(и)."
            )
        return (
            f"🟢 Хозяин на месте. Проверка каждые {minutes} мин, "
            f"пауза после {self.misses_to_pause} промахов подряд."
        )


class GuardCog(commands.Cog):
    def __init__(self, bot, guild_id=None):
        self.bot = bot
        self.guard = Guard(bot, guild_id=guild_id)
        self._task = None

    async def cog_load(self):
        self.bot.tree.interaction_check = self.guard.interaction_check
        if not self.guard.enabled:
            log.warning("Сторож выключен: задай OWNER_ID в Bothost → Переменные")
        self._task = asyncio.create_task(self.guard.run())

    async def cog_unload(self):
        if self._task is not None:
            self._task.cancel()

    @app_commands.command(name="guard", description="Сторож: на месте ли хозяин (dev)")
    async def guard_status(self, interaction: discord.Interaction):
        await self.guard.check_once()
        await interaction.response.send_message(self.guard.status_line(), ephemeral=True)


async def setup(bot):
    await bot.add_cog(GuardCog(bot))
