import asyncio
import os
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

intents = discord.Intents.default()
intents.members = True

USE_GLOBAL_SYNC = True

WHITELIST_USER_IDS = {1105773508606316597}

GUILD_ID = int(os.environ.get("GUILD_ID", "0") or "0")

FOOTER_TEXT = "Information extracted from ISB database."


class ISBBot(commands.Bot):
    def __init__(self) -> None:
        super().__init__(command_prefix="!", intents=intents)
        self.http_session: Optional[aiohttp.ClientSession] = None

    async def setup_hook(self) -> None:
        timeout = aiohttp.ClientTimeout(total=20, connect=10, sock_read=15)
        self.http_session = aiohttp.ClientSession(timeout=timeout)

        try:
            if USE_GLOBAL_SYNC:
                synced = await self.tree.sync()
                print(f"Successfully synced {len(synced)} command(s) globally.")
            else:
                if not GUILD_ID:
                    raise RuntimeError("USE_GLOBAL_SYNC=False but GUILD_ID env var is not set.")
                guild = discord.Object(id=GUILD_ID)
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
                print(f"Successfully synced {len(synced)} command(s) to guild {guild.id}.")
        except Exception as e:
            print(f"Command sync failed: {e}")

    async def close(self) -> None:
        try:
            if self.http_session and not self.http_session.closed:
                await self.http_session.close()
        finally:
            await super().close()


bot = ISBBot()


def make_embed(title: str, description: Optional[str] = None, color: int = 0x808080) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color)
    embed.set_footer(text=FOOTER_TEXT)
    return embed


def is_whitelisted():
    async def predicate(interaction: discord.Interaction) -> bool:
        return interaction.user.id in WHITELIST_USER_IDS

    return app_commands.check(predicate)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        embed = make_embed("Unauthorized", "Access denied.", 0xFF0000)
    else:
        print(f"Command error: {error}")
        embed = make_embed("Error", "Something went wrong.", 0xFF0000)

    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=True)


def _fmt_dt_utc(dt: Optional[datetime]) -> str:
    if not dt:
        return "Not available"
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _iso_to_dt(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except Exception:
        return None


async def _http_json(url: str, *, params: Optional[dict] = None) -> Dict[str, Any]:
    assert bot.http_session is not None
    headers = {
        "User-Agent": "ISB-IntelligenceBot/1.0",
        "Accept": "application/json",
    }
    last_exc: Optional[Exception] = None
    for attempt in range(3):
        try:
            async with bot.http_session.get(url, params=params, headers=headers) as resp:
                if resp.status == 429:
                    retry_after = float(resp.headers.get("Retry-After", "1") or "1")
                    await asyncio.sleep(min(5.0, retry_after) + (0.2 * attempt))
                    continue
                if resp.status >= 400:
                    text = await resp.text()
                    raise RuntimeError(f"HTTP {resp.status} for {url}: {text[:200]}")
                return await resp.json()
        except Exception as e:
            last_exc = e
            await asyncio.sleep(0.4 * (attempt + 1))
    raise RuntimeError(f"Request failed after retries: {last_exc}")


async def _paged(url: str, *, params: Optional[dict] = None, limit: int = 100) -> AsyncIterator[Dict[str, Any]]:
    cursor: Optional[str] = None
    params = dict(params or {})
    params.setdefault("limit", limit)
    while True:
        if cursor:
            params["cursor"] = cursor
        data = await _http_json(url, params=params)
        for item in data.get("data", []) or []:
            yield item
        cursor = data.get("nextPageCursor")
        if not cursor:
            break


async def get_group_members_with_ranks(group_id: int) -> Dict[str, Dict[str, Any]] | str:
    members: Dict[str, Dict[str, Any]] = {}
    url = f"https://groups.roblox.com/v1/groups/{group_id}/users"
    try:
        async for user_data in _paged(url, params={"sortOrder": "Asc"}):
            user = user_data.get("user") or {}
            username = user.get("username") or user.get("name") or "Unknown"
            role = user_data.get("role") or {}
            members[username] = {
                "rank_name": role.get("name", "Unknown"),
                "rank_num": role.get("rank", "Unknown"),
            }
        return members
    except Exception as e:
        return f"Unable to retrieve group {group_id} members: {e}"


async def get_user_groups(user_id: int) -> List[Dict[str, Any]] | str:
    url = f"https://groups.roblox.com/v1/users/{user_id}/groups/roles"
    try:
        data = await _http_json(url)
        groups: List[Dict[str, Any]] = []
        for entry in data.get("data", []) or []:
            g = entry.get("group") or {}
            r = entry.get("role") or {}
            groups.append(
                {
                    "name": g.get("name", "Unknown"),
                    "rank": r.get("name", "Unknown"),
                    "rank_num": r.get("rank", "Unknown"),
                }
            )
        return groups
    except Exception as e:
        return f"Unable to retrieve groups: {e}"


@bot.tree.command(name="calibrate_uplink", description="Calibrate uplink (admin only).")
@is_whitelisted()
async def calibrate_uplink(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    try:
        if USE_GLOBAL_SYNC:
            synced = await bot.tree.sync()
            message = f"Successfully synced {len(synced)} command(s) globally."
        else:
            if not GUILD_ID:
                raise RuntimeError("GUILD_ID env var is not set.")
            guild = discord.Object(id=GUILD_ID)
            bot.tree.copy_global_to(guild=guild)
            synced = await bot.tree.sync(guild=guild)
            message = f"Successfully synced {len(synced)} command(s) to the guild."
        await interaction.followup.send(embed=make_embed("Uplink Calibrated", message, 0x00FF00), ephemeral=True)
        print(f"Manual sync: {len(synced)} commands synced.")
    except Exception as e:
        await interaction.followup.send(embed=make_embed("Sync Failed", f"Failed to sync commands: {e}", 0xFF0000), ephemeral=True)
        print(f"Manual sync error: {e}")


token = os.environ.get("TOKEN")
if not token:
    raise RuntimeError("TOKEN env var is not set.")

bot.run(token)
