import asyncio
import os
import secrets
import sqlite3
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

intents = discord.Intents.default()
intents.members = True

USE_GLOBAL_SYNC = True

OWNER_ID = 1105773508606316597

DB_PATH = os.path.join(os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "."), "isb.db")

PUBLIC_COMMANDS = {"add_admin", "add_whitelist"}

GUILD_ID = int(os.environ.get("GUILD_ID", "0") or "0")

EMBED_COLOR = 0x2E8B57

db = sqlite3.connect(DB_PATH)
with db:
    db.execute("CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY)")
bot = ISBBot()


def make_embed(title: str, description: Optional[str] = None, color: int = 0x808080) -> discord.Embed:
def make_embed(title: str, description: Optional[str] = None, color: int = EMBED_COLOR) -> discord.Embed:
    embed = discord.Embed(title=title, description=description, color=color)
    embed.set_footer(text=f"LOG-{secrets.token_hex(3).upper()}")
    embed.set_footer(text=secrets.token_hex(3).upper())
    return embed


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        embed = make_embed("Unauthorized", "Access denied.", 0xFF0000)
        embed = make_embed("Access Denied", "You do not have permission to use this command.")
    else:
        print(f"Command error: {error}")
        embed = make_embed("Error", "Something went wrong.", 0xFF0000)
        embed = make_embed("Command Error", "The command could not be completed. Please try again later.")

    ephemeral = not (interaction.command and interaction.command.name in PUBLIC_COMMANDS)
    if interaction.response.is_done():
        await interaction.followup.send(embed=embed, ephemeral=ephemeral)
        await interaction.followup.send(embed=embed, ephemeral=True)
    else:
        await interaction.response.send_message(embed=embed, ephemeral=ephemeral)
        await interaction.response.send_message(embed=embed, ephemeral=True)


def _fmt_dt_utc(dt: Optional[datetime]) -> str:
            bot.tree.copy_global_to(guild=guild)
            synced = await bot.tree.sync(guild=guild)
            message = f"Successfully synced {len(synced)} command(s) to the guild."
        await interaction.followup.send(embed=make_embed("Uplink Calibrated", message, 0x00FF00), ephemeral=True)
        await interaction.followup.send(embed=make_embed("Command Sync Complete", message), ephemeral=True)
        print(f"Manual sync: {len(synced)} commands synced.")
    except Exception as e:
        await interaction.followup.send(embed=make_embed("Sync Failed", f"Failed to sync commands: {e}", 0xFF0000), ephemeral=True)
        await interaction.followup.send(
            embed=make_embed("Command Sync Failed", "Command synchronization failed. Please review the bot logs."),
            ephemeral=True,
        )
        print(f"Manual sync error: {e}")


async def add_admin(interaction: discord.Interaction, user_id: str):
    target = parse_user_id(user_id)
    if target is None:
        await interaction.response.send_message(embed=make_embed("Invalid ID", "Enter a valid Discord user ID.", 0xFF0000))
        await interaction.response.send_message(
            embed=make_embed("Invalid User ID", "Enter a valid Discord user ID or mention."),
            ephemeral=True,
        )
        return
    if user_is_admin(target):
        await interaction.response.send_message(embed=make_embed("No Change", f"<@{target}> is already an admin."))
        await interaction.response.send_message(
            embed=make_embed("No Change", f"<@{target}> (`{target}`) is already an administrator."),
            ephemeral=True,
        )
        return
    with db:
        db.execute("INSERT INTO admins VALUES (?)", (target,))
        db.execute("DELETE FROM whitelist WHERE user_id = ?", (target,))
    await interaction.response.send_message(embed=make_embed("Admin Added", f"<@{target}> (`{target}`) is now an admin.", 0x00FF00))
    await interaction.response.send_message(
        embed=make_embed("Administrator Added", f"<@{target}> (`{target}`) now has administrator access."),
        ephemeral=True,
    )


@bot.tree.command(name="add_whitelist", description="Add a user to the standard whitelist (admin only).")
async def add_whitelist(interaction: discord.Interaction, user_id: str):
    target = parse_user_id(user_id)
    if target is None:
        await interaction.response.send_message(embed=make_embed("Invalid ID", "Enter a valid Discord user ID.", 0xFF0000))
        await interaction.response.send_message(
            embed=make_embed("Invalid User ID", "Enter a valid Discord user ID or mention."),
            ephemeral=True,
        )
        return
    if user_is_whitelisted(target):
        await interaction.response.send_message(embed=make_embed("No Change", f"<@{target}> already has access."))
        await interaction.response.send_message(
            embed=make_embed("No Change", f"<@{target}> (`{target}`) already has access."),
            ephemeral=True,
        )
        return
    with db:
        db.execute("INSERT INTO whitelist VALUES (?)", (target,))
    await interaction.response.send_message(embed=make_embed("User Whitelisted", f"<@{target}> (`{target}`) now has standard access.", 0x00FF00))
    await interaction.response.send_message(
        embed=make_embed("Whitelist Updated", f"<@{target}> (`{target}`) now has standard access."),
        ephemeral=True,
    )


@bot.tree.command(name="remove_admin", description="Remove administrator access from a user.")
@app_commands.describe(user_id="Discord user ID")
@app_commands.guild_only()
@is_admin()
async def remove_admin(interaction: discord.Interaction, user_id: str):
    target = parse_user_id(user_id)
    if target is None:
        await interaction.response.send_message(
            embed=make_embed("Invalid User ID", "Enter a valid Discord user ID or mention."),
            ephemeral=True,
        )
        return
    if target == OWNER_ID:
        await interaction.response.send_message(
            embed=make_embed("Action Not Allowed", "The bot owner cannot be removed from the administrator list."),
            ephemeral=True,
        )
        return
    if not user_is_admin(target):
        await interaction.response.send_message(
            embed=make_embed("No Change", f"<@{target}> (`{target}`) is not an administrator."),
            ephemeral=True,
        )
        return
    with db:
        db.execute("DELETE FROM admins WHERE user_id = ?", (target,))
    await interaction.response.send_message(
        embed=make_embed("Administrator Removed", f"Administrator access was removed from <@{target}> (`{target}`)."),
        ephemeral=True,
    )


@bot.tree.command(name="remove_whitelist", description="Remove a user from the standard whitelist.")
@app_commands.describe(user_id="Discord user ID")
@app_commands.guild_only()
@is_admin()
async def remove_whitelist(interaction: discord.Interaction, user_id: str):
    target = parse_user_id(user_id)
    if target is None:
        await interaction.response.send_message(
            embed=make_embed("Invalid User ID", "Enter a valid Discord user ID or mention."),
            ephemeral=True,
        )
        return
    if db.execute("SELECT 1 FROM whitelist WHERE user_id = ?", (target,)).fetchone() is None:
        await interaction.response.send_message(
            embed=make_embed("No Change", f"<@{target}> (`{target}`) is not on the standard whitelist."),
            ephemeral=True,
        )
        return
    with db:
        db.execute("DELETE FROM whitelist WHERE user_id = ?", (target,))
    await interaction.response.send_message(
        embed=make_embed("Whitelist Updated", f"Standard access was removed from <@{target}> (`{target}`)."),
        ephemeral=True,
    )


async def send_user_list(interaction: discord.Interaction, title: str, user_ids: List[int]) -> None:
    if not user_ids:
        await interaction.response.send_message(
            embed=make_embed(title, "No users are currently recorded in this list."),
            ephemeral=True,
        )
        return

    page_size = 40
    pages = [user_ids[index:index + page_size] for index in range(0, len(user_ids), page_size)]
    allowed_mentions = discord.AllowedMentions.none()
    for page_number, page in enumerate(pages, start=1):
        entries = "\n".join(f"<@{user_id}> (`{user_id}`)" for user_id in page)
        description = f"Page {page_number} of {len(pages)} | {len(user_ids)} total\n\n{entries}"
        embed = make_embed(title, description)
        if interaction.response.is_done():
            await interaction.followup.send(
                embed=embed,
                ephemeral=True,
                allowed_mentions=allowed_mentions,
            )
        else:
            await interaction.response.send_message(
                embed=embed,
                ephemeral=True,
                allowed_mentions=allowed_mentions,
            )


@bot.tree.command(name="list_admin", description="View the administrator list.")
@app_commands.guild_only()
@is_admin()
async def list_admin(interaction: discord.Interaction):
    user_ids = [
        row[0]
        for row in db.execute("SELECT user_id FROM admins ORDER BY user_id").fetchall()
    ]
    await send_user_list(interaction, "Administrator List", user_ids)


@bot.tree.command(name="list_whitelist", description="View the standard whitelist.")
@app_commands.guild_only()
@is_admin()
async def list_whitelist(interaction: discord.Interaction):
    user_ids = [
        row[0]
        for row in db.execute("SELECT user_id FROM whitelist ORDER BY user_id").fetchall()
    ]
    await send_user_list(interaction, "Standard Whitelist", user_ids)


token = os.environ.get("TOKEN")
if not token:
    raise RuntimeError("TOKEN env var is not set.")
