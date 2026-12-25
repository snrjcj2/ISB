import asyncio
import io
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

GUILD_ID = int(os.environ.get("GUILD_ID", "0") or "0")

EMBED_COLOR = 0x2E8B57
ACCENT_GREEN = 0x20C997

ICON_PROFILE = "👤"
ICON_CONNECTIONS = "👥"
ICON_GROUPS = "👪"
ICON_INVENTORY = "🎒"
ICON_GAMEPASSES = "🎮"
ICON_FAVORITES = "★"
ICON_BADGES = "🏅"
ICON_REPORT = "◆"

db = sqlite3.connect(DB_PATH)
with db:
    db.execute("CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS whitelist (user_id INTEGER PRIMARY KEY)")
    db.execute("INSERT OR IGNORE INTO admins VALUES (?)", (OWNER_ID,))


def user_is_admin(user_id: int) -> bool:
    return db.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,)).fetchone() is not None


def user_is_whitelisted(user_id: int) -> bool:
    if user_is_admin(user_id):
        return True
    return db.execute("SELECT 1 FROM whitelist WHERE user_id = ?", (user_id,)).fetchone() is not None


def parse_user_id(value: str) -> Optional[int]:
    value = value.strip().removeprefix("<@").removeprefix("!").removesuffix(">")
    if value.isascii() and value.isdigit() and 17 <= len(value) <= 19:
        return int(value)
    return None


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


def make_embed(title: str, description: Optional[str] = None, color: int = EMBED_COLOR) -> discord.Embed:
    embed = discord.Embed(title=f"ISB  |  {title.upper()}", description=description, color=color)
    embed.set_footer(text=secrets.token_hex(3).upper())
    return embed


def is_admin():
    async def predicate(interaction: discord.Interaction) -> bool:
        return user_is_admin(interaction.user.id)

    return app_commands.check(predicate)


def is_whitelisted():
    async def predicate(interaction: discord.Interaction) -> bool:
        return user_is_whitelisted(interaction.user.id)

    return app_commands.check(predicate)


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        embed = make_embed("Access Denied", "You do not have permission to use this command.")
    else:
        print(f"Command error: {error}")
        embed = make_embed("Command Error", "The command could not be completed. Please try again later.")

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


async def lookup_roblox_user(identity: str) -> Dict[str, Any]:
    identity = identity.strip()
    if identity.isdigit():
        return await _http_json(f"https://users.roblox.com/v1/users/{int(identity)}")

    assert bot.http_session is not None
    async with bot.http_session.post(
        "https://users.roblox.com/v3/usernames/users",
        json={"usernames": [identity], "excludeBannedUsers": False},
        headers={"User-Agent": "ISB-IntelligenceBot/1.0", "Accept": "application/json"},
    ) as response:
        if response.status >= 400:
            text = await response.text()
            raise RuntimeError(f"HTTP {response.status}: {text[:200]}")
        data = await response.json()
    users = data.get("data") or []
    if not users:
        raise LookupError(f"No Roblox account matched \"{identity}\".")
    user_id = users[0]["id"]
    return await _http_json(f"https://users.roblox.com/v1/users/{user_id}")


async def get_count(url: str) -> Optional[int]:
    try:
        data = await _http_json(url)
        if isinstance(data.get("count"), int):
            return data["count"]
        if isinstance(data.get("data"), list):
            return len(data["data"])
    except Exception:
        return None
    return None


async def get_group_count(user_id: int) -> Optional[int]:
    try:
        groups = await get_user_groups(user_id)
        if isinstance(groups, str):
            return None
        return len(groups)
    except Exception:
        return None


async def get_badges(user_id: int) -> tuple[Optional[int], List[Dict[str, Any]]]:
    count = await get_count(f"https://badges.roblox.com/v1/users/{user_id}/badges/count")
    awarded: List[Dict[str, Any]] = []
    try:
        data = await _http_json(
            f"https://badges.roblox.com/v1/users/{user_id}/badges/awarded-dates",
            params={"limit": 100, "sortOrder": "Asc"},
        )
        awarded = data.get("data") or []
    except Exception:
        pass
    return count, awarded


def _age_text(created: Optional[str]) -> str:
    created_dt = _iso_to_dt(created)
    if not created_dt:
        return "Not available"
    age = datetime.now(timezone.utc) - created_dt
    years = age.days // 365
    if years >= 1:
        return f"{years} year{'s' if years != 1 else ''}"
    months = age.days // 30
    if months >= 1:
        return f"{months} month{'s' if months != 1 else ''}"
    return f"{age.days} day{'s' if age.days != 1 else ''}"


def _suspicion_assessment(profile: Dict[str, Any], stats: Dict[str, Optional[int]]) -> tuple[str, str]:
    created = _iso_to_dt(profile.get("created"))
    age_days = (datetime.now(timezone.utc) - created).days if created else 365
    description = (profile.get("description") or "").strip()

    score = 0
    reasons: List[str] = []
    if age_days < 30:
        score += 35
        reasons.append("account is less than 30 days old")
    elif age_days < 180:
        score += 15
        reasons.append("account is relatively new")
    if not description:
        score += 10
        reasons.append("profile description is empty")
    if profile.get("isBanned"):
        score += 55
        reasons.append("account is currently banned")
    if not stats.get("friends"):
        score += 5
        reasons.append("no public friend activity recorded")

    score = min(score, 100)
    if score >= 55:
        level = "Elevated"
    elif score >= 20:
        level = "Moderate"
    else:
        level = "Low"
    reason_text = "; ".join(reasons) if reasons else "no strong pattern signals detected"
    return f"{level} ({score}%)", reason_text


def make_badge_timeline(
    username: str,
    badge_count: Optional[int],
    awarded: List[Dict[str, Any]],
    created: Optional[str],
) -> io.BytesIO:
    from PIL import Image, ImageDraw, ImageFont

    width, height = 720, 300
    image = Image.new("RGB", (width, height), (17, 24, 39))
    draw = ImageDraw.Draw(image)

    font_path_candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ]
    regular = ImageFont.truetype(font_path_candidates[0], 16)
    bold = ImageFont.truetype(font_path_candidates[1], 19)
    small = ImageFont.truetype(font_path_candidates[0], 12)

    draw.text((24, 18), f"{username} · Badge Timeline", fill=(220, 228, 239), font=bold)
    total = badge_count if badge_count is not None else len(awarded)
    draw.text((24, 43), f"{total} total badges", fill=(150, 163, 184), font=regular)

    left, right, top, bottom = 64, 690, 84, 250
    for i in range(5):
        y = top + i * (bottom - top) // 4
        draw.line((left, y, right, y), fill=(45, 55, 72), width=1)

    start_dt = _iso_to_dt(created)
    end_dt = datetime.now(timezone.utc)
    if not start_dt:
        start_dt = end_dt.replace(year=max(end_dt.year - 1, 2006))

    years = list(range(start_dt.year, end_dt.year + 1))
    if not years:
        years = [end_dt.year]

    annual_count = {year: 0 for year in years}
    for item in awarded:
        awarded_dt = _iso_to_dt(item.get("awardedDate"))
        if awarded_dt:
            if awarded_dt.year in annual_count:
                annual_count[awarded_dt.year] += 1

    cumulative = 0
    points: List[tuple[int, int]] = []
    year_values: List[tuple[int, int]] = []
    maximum = max(total, 1)
    for year in years:
        cumulative += annual_count.get(year, 0)
        if len(years) == 1:
            x = left
        else:
            x = left + (year - years[0]) * (right - left) // (years[-1] - years[0])
        y = bottom - min(cumulative, maximum) * (bottom - top) // maximum
        points.append((x, y))
        year_values.append((year, x))

    if len(points) == 1:
        points = [(left, bottom), (right, bottom)]
        year_values = [(years[0], left), (end_dt.year, right)]
    elif not any(cumulative for cumulative in annual_count.values()) and total:
        points = [(left, bottom - 20), (right, bottom - 20)]

    if len(points) > 1:
        draw.line(points, fill=(32, 201, 151), width=4)
        for x, y in points:
            draw.ellipse((x - 5, y - 5, x + 5, y + 5), fill=(32, 201, 151), outline=(220, 228, 239))

    for year, x in year_values:
        draw.text((x - 18, bottom + 10), str(year), fill=(150, 163, 184), font=small)

    draw.text((left, height - 24), "Cumulative badge awards", fill=(150, 163, 184), font=small)

    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


@bot.tree.command(name="calibrate_uplink", description="Calibrate uplink (admin only).")
@is_admin()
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
        await interaction.followup.send(embed=make_embed("Command Sync Complete", message), ephemeral=True)
        print(f"Manual sync: {len(synced)} commands synced.")
    except Exception as e:
        await interaction.followup.send(
            embed=make_embed("Command Sync Failed", "Command synchronization failed. Please review the bot logs."),
            ephemeral=True,
        )
        print(f"Manual sync error: {e}")


@bot.tree.command(name="add_admin", description="Add a user to the admin list (admin only).")
@app_commands.describe(user_id="Discord User ID")
@app_commands.guild_only()
@is_admin()
async def add_admin(interaction: discord.Interaction, user_id: str):
    target = parse_user_id(user_id)
    if target is None:
        await interaction.response.send_message(
            embed=make_embed("Invalid User ID", "Enter a valid Discord user ID or mention."),
            ephemeral=True,
        )
        return
    if user_is_admin(target):
        await interaction.response.send_message(
            embed=make_embed("No Change", f"<@{target}> (`{target}`) is already an administrator."),
            ephemeral=True,
        )
        return
    with db:
        db.execute("INSERT INTO admins VALUES (?)", (target,))
        db.execute("DELETE FROM whitelist WHERE user_id = ?", (target,))
    await interaction.response.send_message(
        embed=make_embed("Administrator Added", f"<@{target}> (`{target}`) now has administrator access."),
        ephemeral=True,
    )


@bot.tree.command(name="add_whitelist", description="Add a user to the standard whitelist (admin only).")
@app_commands.describe(user_id="Discord User ID")
@app_commands.guild_only()
@is_admin()
async def add_whitelist(interaction: discord.Interaction, user_id: str):
    target = parse_user_id(user_id)
    if target is None:
        await interaction.response.send_message(
            embed=make_embed("Invalid User ID", "Enter a valid Discord user ID or mention."),
            ephemeral=True,
        )
        return
    if user_is_whitelisted(target):
        await interaction.response.send_message(
            embed=make_embed("No Change", f"<@{target}> (`{target}`) already has access."),
            ephemeral=True,
        )
        return
    with db:
        db.execute("INSERT INTO whitelist VALUES (?)", (target,))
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


@bot.tree.command(name="background-check", description="Run a public Roblox background check.")
@app_commands.describe(identity="Roblox username or numeric user ID")
@app_commands.guild_only()
@is_whitelisted()
async def background_check(interaction: discord.Interaction, identity: str):
    await interaction.response.defer(ephemeral=True)
    try:
        profile = await lookup_roblox_user(identity)
        user_id = int(profile["id"])
        username = profile.get("name") or profile.get("displayName") or str(user_id)
        display_name = profile.get("displayName") or username
        created = profile.get("created")

        friends, followers, following, groups, gamepasses, favorites, inventory, badge_count, avatar = (
            await asyncio.gather(
                get_count(f"https://friends.roblox.com/v1/users/{user_id}/friends/count"),
                get_count(f"https://friends.roblox.com/v1/users/{user_id}/followers/count"),
                get_count(f"https://friends.roblox.com/v1/users/{user_id}/followings/count"),
                get_group_count(user_id),
                get_count(f"https://apis.roblox.com/asset-presentation-service/v1/users/{user_id}/game-passes"),
                get_count(f"https://favorites.roblox.com/v1/users/{user_id}/favorites/games"),
                get_count(f"https://inventory.roblox.com/v1/users/{user_id}/assets/collectibles"),
                get_badges(user_id),
                _http_json(
                    "https://thumbnails.roblox.com/v1/users/avatar-headshot",
                    params={
                        "userIds": user_id,
                        "size": "420x420",
                        "format": "Png",
                        "isCircular": "false",
                    },
                ),
            )
        )

        # Split the combined badge result safely.
        if isinstance(badge_count, tuple):
            badge_count, awarded = badge_count

        stats = {
            "friends": friends,
            "followers": followers,
            "following": following,
            "groups": groups,
            "gamepasses": gamepasses,
            "favorites": favorites,
            "inventory": inventory,
            "badges": badge_count,
        }
        suspicion, suspicion_reason = _suspicion_assessment(profile, stats)

        created_dt = _iso_to_dt(created)
        joined_text = _fmt_dt_utc(created_dt).replace(" UTC", "") if created_dt else "Not available"
        age = _age_text(created)
        description = (
            profile.get("description") or ""
        ).strip().replace("\n", " ")
        if len(description) > 160:
            description = description[:157] + "..."

        status = "Banned" if profile.get("isBanned") else "Active"
        account_assessment = "Elevated" if suspicion.startswith("Elevated") else (
            "Moderate" if suspicion.startswith("Moderate") else "Standard"
        )

        embed = make_embed(
            f"{username}",
            (
                f"{ICON_REPORT}  **BACKGROUND CHECK**\n"
                f"Display name: **{display_name}** · Profile status: **{status}**\n"
                f"Account assessment: **{account_assessment}** · Updated just now"
            ),
            ACCENT_GREEN,
        )
        embed.set_thumbnail(
            url=(avatar.get("data") or [{}])[0].get("imageUrl")
            if isinstance(avatar, dict) and avatar.get("data")
            else f"https://www.roblox.com/users/{user_id}/profile"
        )

        embed.add_field(
            name=f"{ICON_REPORT} External Records",
            value="No external record scan was requested.",
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_PROFILE} Profile Information",
            value=(
                f"**Joined:** {joined_text} ({age} ago)\n"
                f"**User ID:** `{user_id}`\n"
                f"**Description:** {description or 'None provided'}"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_CONNECTIONS} Connections",
            value=(
                f"**Friends:** {friends if friends is not None else 'Unavailable'} · "
                f"**Followers:** {followers if followers is not None else 'Unavailable'} · "
                f"**Following:** {following if following is not None else 'Unavailable'}"
            ),
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_GROUPS} Groups",
            value=f"**Memberships:** {groups if groups is not None else 'Unavailable'}",
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_INVENTORY} Inventory",
            value=f"**Collectibles:** {inventory if inventory is not None else 'Unavailable'}",
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_GAMEPASSES} Gamepasses",
            value=f"**Public gamepasses:** {gamepasses if gamepasses is not None else 'Unavailable'}",
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_FAVORITES} Favorites",
            value=f"**Favorite games:** {favorites if favorites is not None else 'Unavailable'}",
            inline=False,
        )
        embed.add_field(
            name=f"{ICON_BADGES} Badges",
            value=f"**Recorded badges:** {badge_count if badge_count is not None else 'Unavailable'}",
            inline=False,
        )
        embed.add_field(
            name="AI Suspicion",
            value=f"**{suspicion}** · {suspicion_reason}",
            inline=False,
        )

        chart = make_badge_timeline(username, badge_count, awarded, created)
        embed.set_image(url="attachment://badge-timeline.png")

        await interaction.followup.send(
            embed=embed,
            file=discord.File(chart, filename="badge-timeline.png"),
            ephemeral=True,
        )
    except LookupError as e:
        await interaction.followup.send(
            embed=make_embed("Lookup Failed", str(e)),
            ephemeral=True,
        )
    except Exception as e:
        print(f"Background check failed: {e}")
        await interaction.followup.send(
            embed=make_embed(
                "Background Check Failed",
                "The Roblox profile could not be retrieved. The account may be unavailable or the service may be rate-limited.",
            ),
            ephemeral=True,
        )


token = os.environ.get("TOKEN")
if not token:
    raise RuntimeError("TOKEN env var is not set.")

bot.run(token)
