# Cat Bot - A Discord bot about catching cats.
# Copyright (C) 2026 Lia Milenakos & Cat Bot Contributors
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as published
# by the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import asyncio
import base64
import datetime
import hashlib
import hmac
import io
import json
import logging
import math
import os
import platform
import random
import re
import subprocess
import sys
import time
import traceback
from collections import defaultdict
from collections.abc import Awaitable, Callable
from typing import Literal, NotRequired, TypedDict

import aiohttp
import anyio
import asyncpg
import discord
import discord.http
import discord.ui.view as _uiv
import discord_emoji
import emoji
import psutil
import unidecode
from aiohttp import web
from discord import ButtonStyle
from discord.ext import commands
from discord.ui import ActionRow, Button, LayoutView, Modal, Separator, TextDisplay, TextInput, Thumbnail, View
from nacl.signing import VerifyKey
from PIL import Image

import config
import msg2img
from catpg import RawSQL, _get_pool, transaction
from database import Channel, Prism, Profile, Reminder, Restore, Server, Snake, User, WrappedProfile

logger = logging.getLogger()


class PackEntry(TypedDict):
    name: str
    value: int
    upgrade: int
    totalvalue: int
    special: bool


class NewsEntry(TypedDict):
    title: str
    emoji: str
    active: bool


class SparkleEntry(TypedDict):
    odds: float
    emoji: str
    percent: str
    punct: str


class FishingEntry(TypedDict):
    cost: int
    value: float


class DataWrapper:
    type_dict: dict[str, int]
    filtered_errors: list[str]
    pack_data: list[PackEntry]
    badge_list: list[str]
    prism_names_start: list[str]
    prism_names_end: list[str]
    lb_types: dict[str, str]
    vote_button_texts: list[str]
    hints: list[str]
    funny: list[str]
    news_list: list[NewsEntry]
    achs: dict[str, str]
    reactions: dict[str, str]
    letter_mapping: dict[str, str]
    dark_market_followups: list[str]
    custom_cough_strings: dict[str, str]
    sparkle_messages: list[SparkleEntry]
    roulette_colors: list[str]  # mapping of colors to numbers by indexes
    cat_translations: list[str]
    illegal: list[str]
    bomb_party_prompts: list[str]
    sentences: list[str]
    cat_fortunes: list[str]
    cat_fortune_titles: list[str]
    cat_activities: list[str]
    debt_msgs: list[str]
    family_guy_funny_moments: list[str]  # ??? (used in /roll when sides=0)
    catball_responses: list[str]
    dice_names: dict[str, str]  # loosely based on https://en.wikipedia.org/wiki/Dice
    scratch_opts: list[str]
    win_combinations: list[list[int]]
    nuke_confirmation_lines: list[str]
    fishing_upgrades: dict[str, list[FishingEntry]]
    ach_categories: dict[str, str]
    muted_ach_categories: list[str]
    aura_display_names: dict[str, str]
    simple_lbs: dict[str, list[str]]
    catnip_rarities: list[str]
    pumpkin_trick: list[list]
    pumpkin_treat: list[list]

    def __init__(self, data):
        self.data = data

    def __getitem__(self, key):
        return self.data[key]

    def __getattr__(self, key):
        return self.data[key]


# static data (large lists/dicts) is kept in dicts.json and loaded once here
with open("dicts.json", "r", encoding="utf-8") as f:
    data = DataWrapper(json.load(f))

# this list stores unique non-duplicate cattypes
cattypes: list[str] = list(data.type_dict.keys())

TOTAL_CAT_WEIGHT = sum(data.type_dict.values())
CAT_VALUES = {ct: TOTAL_CAT_WEIGHT / data.type_dict[ct] for ct in cattypes}
PRISM_VALUE = round(sum(CAT_VALUES.values()), 2)

cattype_lc_dict = {i.lower(): i for i in cattypes}
allowedemojis = [i.lower() + "cat" for i in cattypes]

pack_names = [i["name"] for i in data.pack_data]
prism_names = [j + i for i in data.prism_names_end for j in data.prism_names_start]

config.filtered_errors = data.filtered_errors

last_active_article = [k for k, v in enumerate(data.news_list) if v["active"]][-1]


# laod the jsons
with open("config/aches.json", "r") as f:
    ach_list = json.load(f)

with open("config/battlepass.json", "r", encoding="utf-8") as f:
    config.battle = json.load(f)

with open("config/catnip.json", "r", encoding="utf-8") as f:
    catnip_list = json.load(f)

with open("assets/lists/fanhalo.txt") as f:
    fanhalo_list = f.read().split("\n")

with open("assets/lists/rickroll.txt") as f:
    rickroll_list = [line for line in f.read().split("\n") if line]


# convert achievement json to a few other things
ach_names = ach_list.keys()
ach_titles = {value["title"].lower(): key for (key, value) in ach_list.items()}

bot = commands.AutoShardedBot(
    command_prefix="this is a placebo bot which will be replaced when this will get loaded",
    intents=discord.Intents.default(),
)

supporter_group = discord.app_commands.Group(name="supporter", description="supporter-only commands", guild_only=True)
mod_group = discord.app_commands.Group(
    name="mod", description="server mod-only commands", guild_only=True, default_permissions=discord.Permissions(manage_guild=True)
)
admin_group = discord.app_commands.Group(
    name="admin", description="dangerous admin-only commands", guild_only=True, default_permissions=discord.Permissions(administrator=True)
)


class TTLStore:
    def __init__(self, ttl: float) -> None:
        self.ttl = ttl
        self._data: dict = {}

    def add(self, key) -> None:
        self._data[key] = time.time()

    def discard(self, key) -> None:
        self._data.pop(key, None)

    def __contains__(self, key) -> bool:
        ts = self._data.get(key)
        return ts is not None and ts + self.ttl > time.time()

    def expire(self, now: float) -> None:
        cutoff = now - self.ttl
        self._data = {k: t for k, t in self._data.items() if t > cutoff}


class Colors:
    brown = 0x6E593C
    gray = 0xCCCCCC
    green = 0x007F0E
    yellow = 0xFFFF00
    maroon = 0x750F0E
    demonic = 0xC12929
    rose = 0xFF81C6
    red = 0xFF0000
    orange = 0xFF6A00
    black = 0x000001


GuildMessageable = discord.TextChannel | discord.Thread | discord.VoiceChannel | discord.StageChannel | discord.PartialMessageable


try:
    COMMIT = subprocess.check_output(["git", "rev-parse", "HEAD"], stderr=subprocess.DEVNULL).decode().strip()
except subprocess.CalledProcessError:
    COMMIT = "unknown"

# trigger warning, base64 encoded for your convinience
NONOWORDS = [base64.b64decode(i).decode("utf-8") for i in ["bmlja2E=", "bmlja2Vy", "bmlnYQ==", "bmlnZ2E=", "bmlnZ2Vy"]]

# timeout for views
# higher one means buttons work for longer but uses more ram to keep track of them
VIEW_TIMEOUT = 3600

# store credits usernames to prevent excessive api calls
gen_credits = {}

# due to some stupid individuals spamming the hell out of reactions, we ratelimit them
reactions_ratelimit = {}

# sort of the same thing but for pointlaughs and per channel instead of peruser
pointlaugh_ratelimit = {}

# cooldowns for some commands
catchcooldown = TTLStore(6)
fakecooldown = TTLStore(30)
customcatcooldown = TTLStore(300)

# prevent ratelimits/abuse
casino_lock = TTLStore(60)
fish_lock = TTLStore(60)

# ???
rigged_users = []

# to prevent double catches
temp_catches_storage = TTLStore(60)

# to prevent double spawns
temp_spawns_storage = TTLStore(60)

# to prevent bugged edits
temp_message_storage = TTLStore(5)
temp_message_queue = defaultdict(asyncio.Queue)

# docs suggest on_ready can be called multiple times
on_ready_debounce = False

# fallback for fetching missing votes on background loops using top.gg replay api thing
try:
    with open("cursor.txt", "r", encoding="utf-8") as f:
        last_vote_cursor = f.read().strip() or None
except FileNotFoundError:
    last_vote_cursor = None

# d.py doesnt cache app emojis so we do it on our own yippe
emojis = {}

# for mentioning em, will be auto-fetched in on_ready()
COMMAND_IDS = {}

# for dev commands, this is fetched in on_ready
OWNER_ID = 553093932012011520

# for discord webhook auth
public_key = None

# for funny stats, you can probably edit background_loop to restart every X of them
loop_count = 0

# :truefear:
murdered = False

# loops in dpy can randomly break, i check if is been over X minutes since last loop to restart it
last_loop_time = 0

vote_server = None

server_count = "..."


def get_emoji(name: str) -> str:
    if config.EMOJI and name in allowedemojis:
        themed_name = data.emoji_theme_prefixes[config.EMOJI] + name
        if themed_name in emojis:
            return emojis[themed_name]
    if name in emojis:
        return emojis[name]
    elif name in emoji.EMOJI_DATA:
        return name
    else:
        return "🔳"


def pack_field(name: str) -> str:
    return f"pack_{name.lower()}"


pack_columns = [pack_field(name) for name in pack_names]


def is_exclusive_pack(pack: PackEntry | dict) -> bool:
    return pack["value"] < 0


def get_short_emoji(emoji: str) -> str:
    return re.sub(r":[A-Za-z0-9_]*:", ":i:", get_emoji(emoji), count=1)


def get_aura_emoji(emoji: str, auras: list[str], short: bool = False) -> str:
    emoji_pre = emoji.lower() + "cat"
    if config.EMOJI and emoji_pre in allowedemojis:
        emoji_pre = data.emoji_theme_prefixes[config.EMOJI] + emoji_pre
    cattype_index = cattypes.index(emoji)
    suffix = auras[cattype_index]
    if suffix and suffix in ["r", "p", "c", "y", "a"]:
        return get_short_emoji(emoji_pre + f"_{suffix}") if short else get_emoji(emoji_pre + f"_{suffix}")
    return get_short_emoji(emoji_pre) if short else get_emoji(emoji_pre)


def get_command_mention(name: str) -> str:
    return f"</{name}:{COMMAND_IDS[name]}>" if name in COMMAND_IDS else f"/{name}"


def generate_ip():
    banned_ip = "95.102.103.167"  # check for Regon's IPv4 address
    while True:
        ip = ".".join(str(random.randint(1, 255)) for _ in range(4))
        if ip != banned_ip:
            return ip


def plural(word: str, count: int) -> str:
    if count == 1:
        return word
    return word + "s"


def log_stats(key: str, tags: dict | None = None, value: float = 1) -> None:
    logger.debug("Cat Bot - %s", json.dumps({"name": str(key), "gauge": {"value": int(value)}, "tags": tags or {}}))


def nav_callback(callback: Callable, emoji: str | None = None) -> Callable:
    async def wrapper(interaction: discord.Interaction) -> None:
        tags = {"target": getattr(callback, "__name__", str(callback))}
        if emoji:
            tags["emoji"] = emoji
        log_stats("nav", tags)
        await callback(interaction)

    return wrapper


def as_button_callback(callback: Callable) -> Callable:
    # :godlikeaysm:
    return callback


async def fetch_dm_channel(user: User) -> discord.abc.Messageable:
    if user.dm_channel_id:
        return bot.get_partial_messageable(user.dm_channel_id)
    else:
        person = await bot.fetch_user(user.user_id)
        if person.dm_channel is None:
            await person.create_dm()
            assert person.dm_channel is not None
        user.dm_channel_id = person.dm_channel.id
        await user.save()
        return person.dm_channel


async def send_or_edit(interaction: discord.Interaction, *args, **kwargs) -> None:
    if interaction.type == discord.InteractionType.application_command:
        await interaction.response.send_message(*args, **kwargs)
    else:
        await interaction.response.edit_message(*args, **kwargs)


async def is_rain_active(channel_id: int) -> bool:
    try:
        channel = await Channel.get_or_none(channel_id=channel_id)
        return bool(channel and channel.cat_rains > 0)
    except Exception:
        return False


async def announce_rain_remaining(channel_id: int, remaining: int) -> None:
    if remaining <= 0 or remaining % 44 != 0:
        return
    try:
        await bot.get_partial_messageable(channel_id).send(f"# ‼️ {remaining} CATS REMAINING ‼️")
    except Exception:
        pass


async def try_dm(user_id: int, *args, **kwargs) -> discord.Message | None:
    try:
        global_user = await User.get_or_create(user_id=user_id)
        dm_channel = await fetch_dm_channel(global_user)
        return await dm_channel.send(*args, **kwargs)
    except Exception:
        return None


def get_guild_id(msg: discord.Interaction | discord.PartialMessage) -> int:
    if msg.guild and msg.guild.id:
        return msg.guild.id
    else:
        assert isinstance(msg.channel, discord.PartialMessageable) and msg.channel.guild_id
        return msg.channel.guild_id


async def check_channel_setupped(guild: Server, channel: GuildMessageable) -> bool:
    if not guild.only_setupped_channels:
        return True
    db_channel = await Channel.get_or_none(channel_id=channel.id)
    return db_channel is not None


def count_achievements(profile) -> tuple[int, int]:
    total = sum([1 if ach_list[k]["parent"] not in data.muted_ach_categories else 0 for k in ach_names])
    unlocked = sum([int(profile[k]) if ach_list[k]["parent"] not in data.muted_ach_categories else 0 for k in ach_names])
    return unlocked, total


def get_category_achs(category: str) -> list[str]:
    # a parent is either a category name or another ach, so walk up the chain to the root
    achs = []
    for ach_id in ach_names:
        parent = ach_list[ach_id]["parent"]
        while parent in ach_list:
            parent = ach_list[parent]["parent"]
        if parent == category:
            achs.append(ach_id)
    return achs


def impostor_check(interaction: discord.Interaction) -> bool:
    return bool(interaction.message) and bool(interaction.message.interaction_metadata) and interaction.message.interaction_metadata.user != interaction.user


class NavButton(TypedDict):
    emoji: NotRequired[str]
    label: NotRequired[str]
    callback: NotRequired[Callable]
    url: NotRequired[str]
    custom_id: NotRequired[str]
    style: NotRequired[ButtonStyle]


async def nav_row(profile: Profile, current: str) -> ActionRow:
    nav_view_data: list[NavButton] = [
        {"emoji": "🎒", "callback": inventory.callback, "custom_id": "nav:inventory"},
        {"emoji": "⬆️", "callback": battlepass.callback, "custom_id": "nav:battlepass"},
        {"emoji": "ach", "callback": achievements.callback, "custom_id": "nav:achievements"},
        {"emoji": "🧩", "callback": minigames, "custom_id": "nav:minigames"},
    ]

    # cta button
    global_user = await User.get_or_create(user_id=profile.user_id)
    if global_user.tutorial_state < 10:
        # tutorial
        nav_view_data.append({"emoji": "❓", "callback": tutorial.callback, "style": ButtonStyle.green, "custom_id": "nav:tutorial"})
    elif not profile.read_wrapped:
        nav_view_data.append({"emoji": "♻️", "label": "2026 Wrapped", "callback": wrapped.callback, "style": ButtonStyle.red, "custom_id": "nav:wrapped"})
    elif len(data.news_list) > len(global_user.news_state.strip()) or global_user.news_state.strip()[last_active_article] == "0":
        # unread news
        nav_view_data.append({"emoji": "❗", "callback": news.callback, "style": ButtonStyle.green, "custom_id": "nav:news"})
    elif not global_user.premium:
        # premium cta
        emo = random.choice(["👑", "💎", "✨", "☔", "🌠", "💫"])
        if current == "👑":
            current = emo
        nav_view_data.append({"emoji": emo, "callback": premium, "custom_id": "nav:premium"})
    else:
        # rain cta
        nav_view_data.append({"emoji": "☔", "url": "https://catbot.shop/"})

    row = ActionRow()
    for entry in nav_view_data:
        style = entry.get("style", ButtonStyle.blurple if current == entry["emoji"] else ButtonStyle.gray)
        button = Button(
            label=entry.get("label", None),
            url=entry.get("url", None),
            emoji=get_emoji(entry["emoji"]),
            style=style,
            custom_id=entry.get("custom_id"),
        )
        if entry.get("callback"):
            button.callback = nav_callback(entry["callback"], entry["emoji"] if entry.get("custom_id") == "nav:premium" else None)
        row.add_item(button)
    return row


def minigame_row(current: str | None) -> ActionRow:
    minigame_view_data: list[NavButton] = [
        {"emoji": "🎰", "callback": casino.callback, "custom_id": "mini:casino"},
        {"emoji": "🐟", "callback": fish.callback, "custom_id": "mini:fish"},
        {"emoji": "🍪", "callback": bakery.callback, "custom_id": "mini:bakery"},
        {"emoji": "🍎", "callback": snake.callback, "custom_id": "mini:snake"},
        {"emoji": "🎲", "callback": pig.callback, "custom_id": "mini:pig"},
    ]
    row = ActionRow()
    for entry in minigame_view_data:
        button = Button(
            label=entry.get("label", None),
            emoji=entry["emoji"],
            style=ButtonStyle.blurple if current == entry["emoji"] else ButtonStyle.gray,
            custom_id=entry["custom_id"],
        )
        button.callback = nav_callback(entry["callback"])
        row.add_item(button)
    return row


async def inventory_row(profile: Profile, current: str) -> ActionRow:
    inventory_view_data: list[NavButton] = [
        {"emoji": "nicecat", "callback": inventory.callback, "custom_id": "inv:cats"},
        {"emoji": "goldpack", "callback": packs.callback, "custom_id": "inv:packs"},
        {"emoji": "☔", "callback": rain.callback, "custom_id": "inv:rain"},
    ]
    prism_count = await Prism.count("guild_id = $1 AND user_id = $2", profile.guild_id, profile.user_id)
    if profile.collecter or prism_count:
        inventory_view_data.append({"emoji": "prism", "callback": prism.callback, "custom_id": "inv:prism"})
    else:
        inventory_view_data.append({"emoji": "prism", "custom_id": "inv:prism"})

    if not profile.dark_market_active:
        inventory_view_data.append({"emoji": "catnip_disabled", "custom_id": "inv:catnip"})
    else:
        hours_left = math.ceil((profile.catnip_active - time.time()) / 3600)
        inventory_view_data.append(
            {"emoji": "catnip", "callback": catnip.callback, "label": f"{hours_left}h" if hours_left > 0 else "", "custom_id": "inv:catnip"}
        )

    row = ActionRow()
    for entry in inventory_view_data:
        button = Button(
            label=entry.get("label", None),
            emoji=get_emoji(entry["emoji"]) if entry.get("emoji") else None,
            style=ButtonStyle.blurple if current == entry["emoji"] else ButtonStyle.gray,
            disabled=entry.get("callback", None) is None,
            custom_id=entry["custom_id"],
        )
        if entry.get("callback", None) is not None:
            button.callback = nav_callback(entry["callback"])
        row.add_item(button)
    return row


def casino_row(user: Profile, current: str) -> ActionRow:
    casino_view_data: list[NavButton] = [
        {"emoji": "↘️"},
        {"emoji": "🎰", "callback": slots, "custom_id": "casino:slots"},
        {"emoji": "🎡", "callback": roulette, "custom_id": "casino:roulette"},
        {"emoji": "🃏", "callback": blackcat, "custom_id": "casino:blackcat"},
        {"label": f"{user.casino_balance:,}", "emoji": "💰", "callback": casino.callback, "custom_id": "casino:balance"},
    ]
    row = ActionRow()
    for entry in casino_view_data:
        button = Button(
            label=entry.get("label", None),
            emoji=entry["emoji"],
            style=ButtonStyle.blurple if current == entry["emoji"] else ButtonStyle.gray,
            disabled=entry.get("callback", None) is None,
            custom_id=entry.get("custom_id"),
        )
        if entry.get("callback", None) is not None:
            button.callback = nav_callback(entry["callback"])
        row.add_item(button)
    return row


def register_persistent_rows() -> None:
    for view in list(bot.persistent_views):
        if getattr(view, "_catbot_persistent_rows", False):
            view.stop()

    persistent = LayoutView(timeout=None)
    persistent._catbot_persistent_rows = True  # type: ignore

    buttons = [
        ("nav:inventory", inventory.callback),
        ("nav:battlepass", battlepass.callback),
        ("nav:achievements", achievements.callback),
        ("nav:minigames", minigames),
        ("nav:tutorial", tutorial.callback),
        ("nav:wrapped", wrapped.callback),
        ("nav:news", news.callback),
        ("nav:premium", premium),
        ("mini:casino", casino.callback),
        ("mini:fish", fish.callback),
        ("mini:bakery", bakery.callback),
        ("mini:snake", snake.callback),
        ("mini:pig", pig.callback),
        ("inv:cats", inventory.callback),
        ("inv:packs", packs.callback),
        ("inv:rain", rain.callback),
        ("inv:prism", prism.callback),
        ("inv:catnip", catnip.callback),
        ("casino:slots", slots),
        ("casino:roulette", roulette),
        ("casino:blackcat", blackcat),
        ("casino:balance", casino.callback),
        ("refresh:battlepass", battlepass.callback),
        ("refresh:achievements", achievements.callback),
        ("refresh:bakery", bakery.callback),
        ("refresh:snake", snake.callback),
        ("refresh:last", last.callback),
    ]

    row = ActionRow()
    for i, (custom_id, callback) in enumerate(buttons):
        if i and i % 5 == 0:
            persistent.add_item(row)
            row = ActionRow()
        button = Button(label="\u200b", custom_id=custom_id)
        button.callback = as_button_callback(callback) if custom_id.startswith("refresh:") else nav_callback(callback)
        row.add_item(button)
    persistent.add_item(row)
    bot.add_view(persistent)


# this is some common code which is run whether someone gets an achievement
async def achemb(
    message: discord.Message | discord.Interaction,
    ach_id: str,
    send_type: str,
    author_string: discord.abc.User | discord.Member | None = None,
) -> None:
    if not author_string:
        if isinstance(message, discord.Message):
            author_string = message.author
        elif isinstance(message, discord.Interaction):
            author_string = message.user
        else:
            return
    author = author_string.id

    guild_id = get_guild_id(message)
    profile = await Profile.get_or_create(guild_id=guild_id, user_id=author)

    if ach_id == "failed_gambler":
        assert isinstance(message, discord.Interaction)
        await message.followup.send(
            f"you lost all your money! get *+100 more cat dollars* whenever you complete the vote quest: {get_command_mention('battlepass')}", ephemeral=True
        )

    if profile[ach_id]:
        return

    if ach_id == "collecter":
        assert isinstance(message, discord.Interaction)
        await message.followup.send(
            f"""You just unlocked {get_emoji("prism")} __Prisms__!
These are *permanent* power-ups which have a chance to *bump your cat rarity* by one whenever you catch a cat.
Each prism you craft will increase the chance by a *small amount for everyone*, **and by a larger amount for you**!
The cost of making a Prism is *one of every cat type*.
Head over to {get_command_mention("prism")} to learn more!""",
            ephemeral=True,
        )

    profile[ach_id] = True
    log_stats("achievement", {"ach_id": ach_id})
    ach_data = ach_list[ach_id]
    title = ach_data["title"]
    desc = ach_data["description"]
    if ach_id == "dataminer":
        desc = "Your head hurts -- you seem to have forgotten what you just did to get this."

    username = author_string.mention
    if author_string == bot.user:
        username += " (what)"

    unlocks = [i["title"] for i in ach_list.values() if i["parent"] == ach_id]
    if not unlocks:
        unlocks_str = None
    elif len(unlocks) > 3:
        unlocks_str = f"-# Discovered {len(unlocks)} achievements"
    else:
        unlocks_str = "\n".join(f"-# Discovered: {i}" for i in unlocks)

    view = LayoutView(timeout=10)
    if ach_data["difficulty"] != 6:
        embed = Container(
            f"{get_emoji('ach')} Achievement get!",
            f"## {title}",
            desc,
            unlocks_str,
            "===",
            f"-# Unlocked by {username}",
            accent_color=Colors.green,
        )
        view2 = None
    else:
        if ach_id == "thanksforplaying":
            title = "Catnip Addict"
            desc = "Uncover the mafia's truth"

        embed = Container(
            f"{get_emoji('demonic_ach')} Demonic achievement unlocked! 🌟",
            f"## {title}",
            desc + " ✨",
            unlocks_str,
            "===",
            f"-# Congrats to {username}!!",
            accent_color=Colors.demonic,
        )

        view2 = LayoutView(timeout=10)
        embed2 = embed.copy()
        embed2.accent_color = Colors.yellow
        view2.add_item(embed2)
    view.add_item(embed)

    await profile.save()
    result = None
    server = await Server.get_or_create(server_id=guild_id)
    assert isinstance(message.channel, GuildMessageable)
    mute = not await check_channel_setupped(server, message.channel)
    # during cat rains, channel-visible achievement embeds get dmed instead to ratelimits
    raining = send_type in ("reply", "send") and isinstance(message, discord.Message) and await is_rain_active(message.channel.id)
    dm_sent = False
    try:
        if send_type == "ephemeral":
            assert isinstance(message, discord.Interaction)
            result = await message.followup.send(view=view, ephemeral=True, wait=True)
        if send_type == "reply":
            assert isinstance(message, discord.Message)
            if raining:
                result = await try_dm(author, view=view)
                dm_sent = result is not None
            if result is None:
                result = await message.reply(view=view)
        if send_type == "send":
            if raining:
                result = await try_dm(author, view=view)
                dm_sent = result is not None
            if result is None:
                result = await message.channel.send(view=view)
        if send_type == "followup":
            assert isinstance(message, discord.Interaction)
            result = await message.followup.send(view=view, ephemeral=mute, wait=True)
        if send_type == "response":
            assert isinstance(message, discord.Interaction)
            result = (await message.response.send_message(view=view, ephemeral=mute)).resource
        await progress(message, profile, "achievement")
        await finale(message, profile)
    except (discord.NotFound, discord.Forbidden):
        pass

    if result:
        assert not isinstance(result, discord.InteractionCallbackActivityInstance)
        if mute and send_type in ["reply", "send"] and not dm_sent:
            await result.delete(delay=5)
        elif ach_id == "curious" and not dm_sent:
            await result.delete(delay=15)
        elif view2:
            await asyncio.sleep(2)
            await result.edit(view=view2)
            await asyncio.sleep(2)
            await result.edit(view=view)
            await asyncio.sleep(2)
            await result.edit(view=view2)
            await asyncio.sleep(2)
            await result.edit(view=view)


async def generate_quest(user: Profile, quest_type: str) -> None:
    while True:
        quest = random.choice(list(config.battle["quests"][quest_type].keys()))
        match quest:
            case "plush":
                # removed quests
                continue
            case "prism":
                total_count = await Prism.count("guild_id = $1", user.guild_id)
                user_count = await Prism.count("guild_id = $1 AND user_id = $2", user.guild_id, user.user_id)
                global_boost = 0.06 * math.log(2 * total_count + 1)
                prism_boost = global_boost + 0.05 * math.log(2 * user_count + 1)
                if prism_boost < 0.15:
                    continue
            case "achievement":
                unlocked, _ = count_achievements(user)
                if unlocked > 30:
                    continue
        break

    quest_data = config.battle["quests"][quest_type][quest]
    user[f"{quest_type}_reward"] = random.randint(quest_data["xp_min"] // 10, quest_data["xp_max"] // 10) * 10
    user[f"{quest_type}_cooldown"] = 0
    if quest_type != "vote":
        user[f"{quest_type}_quest"] = quest
    await user.save()


def get_current_season() -> int:
    start_date = datetime.datetime(2024, 12, 1, tzinfo=datetime.UTC)
    current_date = discord.utils.utcnow() + datetime.timedelta(hours=4)
    full_months_passed = (current_date.year - start_date.year) * 12 + (current_date.month - start_date.month)
    if current_date.day < start_date.day:
        full_months_passed -= 1
    return full_months_passed


def get_next_season_start() -> int:
    now = discord.utils.utcnow() + datetime.timedelta(hours=4)
    if now.month == 12:
        next_month = datetime.datetime(now.year + 1, 1, 1, tzinfo=datetime.UTC)
    else:
        next_month = datetime.datetime(now.year, now.month + 1, 1, tzinfo=datetime.UTC)
    return int((next_month - datetime.timedelta(hours=4)).timestamp())


def get_next_weekly_refresh() -> int:
    now = discord.utils.utcnow() + datetime.timedelta(hours=4)
    month_start = datetime.datetime(now.year, now.month, 1, tzinfo=datetime.UTC) - datetime.timedelta(hours=4)
    month_start_ts = int(month_start.timestamp())
    next_week = int((time.time() - month_start_ts) // 604800) + 1
    next_season = get_next_season_start()
    if next_week >= 4:
        return next_season
    next_refresh = month_start_ts + 604800 * next_week
    return min(next_season, next_refresh)


async def refresh_quests(user: Profile) -> None:
    await user.refresh_from_db()
    current_date = discord.utils.utcnow() + datetime.timedelta(hours=4)
    full_months_passed = get_current_season()
    if user.season != full_months_passed:
        user.bp_history += f"{user.season},{user.battlepass},{user.progress};"
        user.battlepass = 0
        user.progress = 0

        user.catch_quest = ""
        user.catch_progress = 0
        user.catch_cooldown = 1
        user.catch_reward = 0

        user.misc_quest = ""
        user.misc_progress = 0
        user.misc_cooldown = 1
        user.misc_reward = 0

        user.weekly_quest = ""
        user.weekly_progress = 0
        user.weekly_cattypes = []

        user.season = full_months_passed
        await user.save()
    elif user.battlepass >= 10 and user.reminder_season == 0:
        user.reminder_season = get_next_season_start()
        await user.save()
    if 12 * 3600 < user.vote_cooldown + 12 * 3600 < time.time():
        await generate_quest(user, "vote")
    if 12 * 3600 < user.catch_cooldown + 12 * 3600 < time.time():
        await generate_quest(user, "catch")
    if 12 * 3600 < user.misc_cooldown + 12 * 3600 < time.time():
        await generate_quest(user, "misc")

    # randomize weeklies seeded by guild_id
    weeklies = random.Random(user.guild_id).sample(list(config.battle["quests"]["weekly"].keys()), 4)
    weeklies.append("")
    month_start = datetime.datetime(current_date.year, current_date.month, 1, tzinfo=datetime.UTC) - datetime.timedelta(hours=4)
    week_number = int((time.time() - int(month_start.timestamp())) // 604800)
    correct_weekly = weeklies[week_number]
    if correct_weekly != user.weekly_quest:
        server = await Server.get_or_create(server_id=user.guild_id)
        if server.legacy_catching and correct_weekly == "bonus":
            # i do NOT gaf of ensuring there wont be a duplicate "catch" weekly
            correct_weekly = "catch"
            if correct_weekly == user.weekly_quest:
                # already set, no need to update
                return
        user.weekly_progress = 0
        user.weekly_cattypes = []
        user.weekly_quest = correct_weekly
        await user.save()


async def build_catch_quests(user: Profile, cattype: str, time_seconds: float, got_prism_boost: bool) -> list[str]:
    quests = ["3cats", "catch"]
    if cattype == "Fine":
        quests.append("fine")
        quests.append("2fine")
    if cattype == "Good":
        quests.append("good")
    if time_seconds >= 0 and time_seconds < 10:
        quests.append("under10")
    if time_seconds >= 0:
        quests.append("even" if int(time_seconds) % 2 == 0 else "odd")
    if cattype not in ["Fine", "Nice", "Good"]:
        quests.append("rare+")
    if got_prism_boost:
        quests.append("prism")
    if user.catch_quest == "finenice":
        # 0 none
        # 1 fine
        # 2 nice
        # 3 both
        if cattype == "Fine" and user.catch_progress in [0, 2]:
            quests.append("finenice")
        elif cattype == "Nice" and user.catch_progress in [0, 1]:
            quests.append("finenice")
            quests.append("finenice")
    if cattypes.index(cattype) > 4:
        quests.append("wild+")
    if cattypes.index(cattype) > 8:
        quests.append("brave+")
    if cattypes.index(cattype) > 11:
        quests.append("superior+")
    if cattype == "Rare":
        quests.append("rare")
    if cattype == "Sus":
        quests.append("sus")
    if user.weekly_quest == "different":
        idx = cattypes.index(cattype)
        current = user.weekly_cattypes.copy()
        if idx not in current:
            current.append(idx)
            user.weekly_cattypes = current
            quests.append("different")
            await user.save()
    return quests


async def multi_progress(message: discord.Message | discord.Interaction, user: Profile, quests: list[str], is_belated: bool = False) -> None:
    await refresh_quests(user)
    await user.refresh_from_db()
    for quest in quests:
        if return_user := await progress(message, user, quest, is_belated, False):
            user = return_user


class LevelData(TypedDict):
    xp: int
    reward: str
    amount: int


async def progress(message: discord.Message | discord.Interaction, user: Profile, quest: str, is_belated: bool = False, refetch: bool = True) -> Profile:
    if refetch:
        await refresh_quests(user)
        await user.refresh_from_db()

    # progress
    current_xp = None
    if user.catch_quest == quest:
        if user.catch_cooldown != 0:
            return user
        quest_data = config.battle["quests"]["catch"][quest]
        user.catch_progress += 1
        if user.catch_progress >= quest_data["progress"]:
            user.catch_cooldown = int(time.time())
            current_xp = user.progress + user.catch_reward
            user.catch_progress = 0
            user.reminder_catch = 1
    elif quest == "vote":
        if user.vote_cooldown != 0:
            return user
        quest_data = config.battle["quests"]["vote"][quest]
        global_user = await User.get_or_create(user_id=user.user_id)
        user.vote_cooldown = global_user.vote_time_topgg

        # Weekdays 0 Mon - 6 Sun
        # double vote xp rewards if Friday, Saturday or Sunday
        voted_at = datetime.datetime.fromtimestamp(global_user.vote_time_topgg, tz=datetime.UTC)
        if voted_at.weekday() >= 4:
            user.vote_reward *= 2

        streak_data = get_streak_reward(global_user.vote_streak)
        if streak_data["reward"]:
            user[f"pack_{streak_data['reward']}"] += 1

        user.casino_balance += 100

        current_xp = user.progress + user.vote_reward
    elif user.misc_quest == quest:
        if user.misc_cooldown != 0:
            return user
        quest_data = config.battle["quests"]["misc"][quest]
        user.misc_progress += 1
        if user.misc_progress >= quest_data["progress"]:
            user.misc_cooldown = int(time.time())
            current_xp = user.progress + user.misc_reward
            user.misc_progress = 0
            user.reminder_misc = 1
    elif user.weekly_quest == quest:
        quest_data = config.battle["quests"]["weekly"][quest]
        if user.weekly_progress >= quest_data["progress"]:
            return user
        user.weekly_progress += 1
        if user.weekly_progress >= quest_data["progress"]:
            user.weekly_progress = quest_data["progress"]
            current_xp = user.progress + 2000
            user.pack_lucky += 1
            user.reminder_weekly = get_next_weekly_refresh()
            await achemb(message, "weekly_demon", "send")
    else:
        return user

    await user.save()
    if current_xp is None:
        return user

    user.quests_completed += 1

    log_stats("quest", {"quest": quest})
    old_xp = user.progress
    level_complete_embeds = []

    if user.battlepass >= len(config.battle["seasons"][str(user.season)]):
        level_data: LevelData = {"xp": 2000, "reward": "Mystery", "amount": 1}
        level_text = "Extra Rewards"
    else:
        level_data: LevelData = config.battle["seasons"][str(user.season)][user.battlepass]
        level_text = f"Level {user.battlepass + 1}"

    new_level_text = None
    if current_xp >= level_data["xp"]:
        log_stats("bp_lvl_complete", {"level": user.battlepass})
        xp_progress = current_xp
        active_level_data = level_data
        while xp_progress >= active_level_data["xp"]:
            user.battlepass += 1
            if user.battlepass >= 10 and user.reminder_season == 0:
                user.reminder_season = get_next_season_start()
            xp_progress -= active_level_data["xp"]
            user.progress = xp_progress
            pack_chosen = None
            if active_level_data["reward"] in cattypes:
                user[f"cat_{active_level_data['reward']}"] += active_level_data["amount"]
            elif active_level_data["reward"] == "Rain":
                user.rain_minutes += active_level_data["amount"]
            elif active_level_data["reward"] == "Mystery":
                pack_options = [pack["name"] for pack in data.pack_data if not pack["special"]]
                pack_weights = [1 / pack["totalvalue"] for pack in data.pack_data if not pack["special"]]
                pack_chosen = random.choices(pack_options, weights=pack_weights, k=1)[0]
                user[f"pack_{pack_chosen.lower()}"] += 1
            else:
                user[f"pack_{active_level_data['reward'].lower()}"] += 1
            await user.save()

            packs_ping = get_command_mention("packs")
            if active_level_data["reward"] == "Rain":
                description = f"You got ☔ {active_level_data['amount']} Rain Minutes!"
            elif active_level_data["reward"] in cattypes:
                description = f"You got {get_emoji(active_level_data['reward'].lower() + 'cat')} {active_level_data['amount']} {active_level_data['reward']}!"
            elif pack_chosen:
                description = (
                    f"You got a {get_emoji('mysterypack')} -> {get_emoji(pack_chosen.lower() + 'pack')} {pack_chosen} pack!\nDo {packs_ping} to open it!"
                )
            else:
                description = (
                    f"You got a {get_emoji(active_level_data['reward'].lower() + 'pack')} {active_level_data['reward']} pack!\nDo {packs_ping} to open it!"
                )
            title = f"Level {user.battlepass} Complete!"
            embed_level_up = Container(f"## {title}", description, accent_color=Colors.yellow)
            level_complete_embeds.append(embed_level_up)

            if user.battlepass >= len(config.battle["seasons"][str(user.season)]):
                active_level_data: LevelData = {"xp": 2000, "reward": "Mystery", "amount": 1}
                new_level_text = "Extra Rewards"
            else:
                active_level_data: LevelData = config.battle["seasons"][str(user.season)][user.battlepass]
                new_level_text = f"Level {user.battlepass + 1}"

        assert new_level_text is not None
        embed_progress = await progress_embed(
            user,
            active_level_data,
            xp_progress,
            0,
            quest_data,
            current_xp - old_xp,
            new_level_text,
        )

    else:
        user.progress = current_xp
        await user.save()
        embed_progress = await progress_embed(
            user,
            level_data,
            current_xp,
            old_xp,
            quest_data,
            current_xp - old_xp,
            level_text,
        )

    if is_belated:
        embed_progress.add_item(TextDisplay("-# For catching late"))
    elif bot.user and user.user_id == bot.user.id:
        embed_progress.add_item(TextDisplay("-# im so good at this"))

    assert isinstance(message.channel, GuildMessageable)
    server = await Server.get_or_create(server_id=user.guild_id)
    if await check_channel_setupped(server, message.channel):
        view = LayoutView(timeout=1)
        view.add_item(TextDisplay(f"<@{user.user_id}>"))
        for embed in level_complete_embeds:
            view.add_item(embed)
        view.add_item(embed_progress)
        if await is_rain_active(message.channel.id) and await try_dm(user.user_id, view=view):
            return user
        await message.channel.send(view=view)

    return user


async def progress_embed(
    user: Profile, level_data: LevelData, current_xp: int, old_xp: int, quest_data: dict, diff: int, level_text: str
) -> discord.ui.Container:
    percentage_before = int(old_xp / level_data["xp"] * 10)
    percentage_after = int(current_xp / level_data["xp"] * 10)
    percenteage_left = 10 - percentage_after

    progress_line = get_emoji("staring_square") * percentage_before + "🟨" * (percentage_after - percentage_before) + "⬛" * percenteage_left

    title = quest_data["title"] if "top.gg" not in quest_data["title"] else "Vote on Top.gg"

    match level_data["reward"]:
        case "Rain":
            reward_text = get_emoji(str(level_data["amount"]) + "rain")
        case "Mystery":
            reward_text = get_emoji("mysterypack")
        case "random cats":
            reward_text = f"{level_data['amount']}x ❓"
        case _ if level_data["reward"] in cattypes:
            reward_text = f"{level_data['amount']}x {get_emoji(level_data['reward'].lower() + 'cat')}"
        case _:
            reward_text = get_emoji(level_data["reward"].lower() + "pack")

    global_user = await User.get_or_create(user_id=user.user_id)
    streak_data = get_streak_reward(global_user.vote_streak)
    if streak_data["reward"] and "top.gg" in quest_data["title"]:
        streak_reward = f"\n🔥 **Streak Bonus!** +1 {streak_data['emoji']} {streak_data['reward'].capitalize()} pack"
    elif quest_data in config.battle["quests"]["weekly"].values():
        streak_reward = f"\n🍀 **Weekly Quest!** +1 {get_emoji('luckypack')} Lucky pack!"
    else:
        streak_reward = ""

    return Container(
        f"-# {get_command_mention('battlepass')} {level_text}",
        f"## ✅ {title}",
        f"{progress_line} {reward_text}\n{current_xp}/{level_data['xp']} XP (+{diff}){streak_reward}",
        accent_color=Colors.green,
    )


def get_streak_reward(streak: int) -> dict:
    if streak == 0:
        return {"reward": None, "emoji": "⬛", "done_emoji": get_emoji("staring_square")}
    elif streak % 100 == 0:
        return {"reward": "diamond", "emoji": get_emoji("diamondpack"), "done_emoji": get_emoji("diamondpack_claimed")}
    elif streak % 25 == 0:
        return {"reward": "platinum", "emoji": get_emoji("platinumpack"), "done_emoji": get_emoji("platinumpack_claimed")}
    elif streak % 5 == 0 and streak != 5:
        return {"reward": "gold", "emoji": get_emoji("goldpack"), "done_emoji": get_emoji("goldpack_claimed")}
    else:
        return {"reward": None, "emoji": "⬛", "done_emoji": get_emoji("staring_square")}


def get_streak_extend_time(vote_streak: int) -> int:
    if vote_streak < 10:
        return 24
    if vote_streak < 20:
        return 36
    if vote_streak < 50:
        return 48
    if vote_streak < 100:
        return 60
    return 72


# handle curious people clicking buttons
async def do_funny(message: discord.Interaction) -> None:
    assert message.guild is not None
    await message.response.send_message(random.choice(data.funny), ephemeral=True)
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    user.funny += 1
    await user.save()
    await achemb(message, "curious", "ephemeral")
    if user.funny >= 50:
        await achemb(message, "its_not_working", "followup")


# not :eyes:
async def debt_cutscene(message: discord.Interaction, user: Profile) -> None:
    if user.debt_seen:
        return

    await achemb(message, "debt_seen", "ephemeral")
    for debt_msg in data.debt_msgs:
        await asyncio.sleep(4)
        await message.followup.send(debt_msg, ephemeral=True)


# :eyes:
async def finale(message: discord.Interaction | discord.Message, user: Profile) -> None:
    if user.finale_seen:
        return

    # check ach req
    unlocked, total = count_achievements(user)
    if unlocked != total:
        return

    if isinstance(message, discord.Message):
        author_string = message.author
    elif isinstance(message, discord.Interaction):
        author_string = message.user
    else:
        return

    user.finale_seen = True
    await user.save()

    assert isinstance(message.channel, GuildMessageable)
    await asyncio.sleep(5)
    await message.channel.send("...")
    await asyncio.sleep(3)
    await message.channel.send("You...")
    await asyncio.sleep(3)
    await message.channel.send("...actually did it.")
    await asyncio.sleep(3)
    view = LayoutView(timeout=1)
    view.add_item(
        Container(
            f"{get_emoji('staring_cat')} All achievements complete!",
            "## True Ending achieved!",
            "You are finally free.",
            f"-# Congrats to {author_string.mention}!",
            accent_color=Colors.rose,
        )
    )
    await message.channel.send(view=view)


# function to autocomplete cat_type choices for /givecat, which also allows more than 25 options
async def cat_type_autocomplete(interaction: discord.Interaction, current: str) -> list[discord.app_commands.Choice[str]]:
    return [discord.app_commands.Choice(name=choice, value=choice) for choice in [*cattypes, "Random"] if current.lower() in choice.lower()][:25]


async def lb_type_autocomplete(interaction: discord.Interaction, current: str) -> list[discord.app_commands.Choice[str]]:
    assert interaction.guild is not None
    return [
        discord.app_commands.Choice(name=choice, value=choice)
        for choice in ["All"] + await cats_in_server(interaction.guild.id)
        if current.lower() in choice.lower()
    ][:25]


async def cats_in_server(guild_id: int) -> list[str]:
    cols = ", ".join(f'bool_or("cat_{t}" > 0) AS "cat_{t}"' for t in cattypes)
    row = await _get_pool().fetchrow(f"SELECT {cols} FROM profile WHERE guild_id = $1;", guild_id)
    return [t for t in cattypes if row and row[f"cat_{t}"]]


# function to autocomplete cat_type choices for /gift, which shows only cats user has and how many of them they have
async def gift_autocomplete(interaction: discord.Interaction, current: str) -> list[discord.app_commands.Choice[str]]:
    assert interaction.guild is not None
    user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
    actual_user = await User.get_or_create(user_id=interaction.user.id)
    choices = []
    for choice in cattypes:
        if current.lower() in choice.lower() and user[f"cat_{choice}"] > 0:
            choices.append(discord.app_commands.Choice(name=f"{choice} (x{user[f'cat_{choice}']})", value=choice))
    if current.lower() in "rain" and actual_user.rain_minutes > 0:
        choices.append(discord.app_commands.Choice(name=f"Rain ({actual_user.rain_minutes} {plural('minute', actual_user.rain_minutes)})", value="rain"))
    for choice in data.pack_data:
        if user[f"pack_{choice['name'].lower()}"] > 0:
            pack_name = choice["name"]
            pack_amount = user[f"pack_{pack_name.lower()}"]
            choices.append(discord.app_commands.Choice(name=f"{pack_name} pack (x{pack_amount})", value=pack_name.lower()))
    return choices[:25]


# function to convert a snowflake to "X days ago"
def snow_to_rel(snowflake: int) -> str:
    delta = discord.utils.utcnow() - discord.utils.snowflake_time(snowflake)
    seconds = max(0, int(delta.total_seconds()))

    for unit, unit_seconds in (("d", 86_400), ("h", 3_600), ("m", 60)):
        if seconds >= unit_seconds:
            return f"{seconds // unit_seconds}{unit} ago"

    return f"{seconds}s ago"


# function to autocomplete operation choice for /undo, which also allows more than 25 options
async def undo_autocomplete(interaction: discord.Interaction, current: str) -> list[discord.app_commands.Choice[str]]:
    assert interaction.guild is not None
    time_snowflake = discord.utils.time_snowflake(discord.utils.utcnow() - datetime.timedelta(days=7))
    return [
        discord.app_commands.Choice(
            name=(f"reset - {entry.username}" if entry.username else "nuke") + f" ({snow_to_rel(entry.id)})",
            value=str(entry.id),
        )
        async for entry in Restore.filter("guild_id = $1 AND id > $2 ORDER BY id DESC", interaction.guild.id, time_snowflake)
    ][:25]


# converts string to lowercase alphanumeric characters only
def alnum(string: str) -> str:
    return "".join(item for item in string.lower() if item.isalnum())


async def spawn_cat(ch_id: int, localcat: str | None = None, force_spawn: bool = False) -> str:
    if not (channel := await Channel.get_or_none(channel_id=ch_id)):
        return "channel not setup"
    if channel.cat or channel.yet_to_spawn > time.time() + 10:
        return "cat already spawned"

    if not localcat:
        localcat = random.choices(cattypes, weights=list(data.type_dict.values()))[0]
    icon = get_emoji(localcat.lower() + "cat")
    image_path = f"{config.GIT_REPO_LINK}/assets/images/spawn/{localcat.lower()}_cat.webp"
    channeley = bot.get_partial_messageable(ch_id)

    appearstring = '{emoji} {type} cat has appeared! Type "cat" to catch it!' if not channel.appear else channel.appear
    appearstring = appearstring.replace("{emoji}", str(icon)).replace("{type}", localcat)

    if ch_id in temp_spawns_storage:
        return "cat spawn already in progress"

    temp_spawns_storage.add(ch_id)

    try:
        view = LayoutView(timeout=1)
        view.add_item(TextDisplay(appearstring))
        view.add_item(discord.ui.MediaGallery(discord.MediaGalleryItem(image_path)))
        message_is_sus = await channeley.send(view=view, allowed_mentions=discord.AllowedMentions.all())
    except discord.Forbidden as e:
        await channel.delete()
        temp_spawns_storage.discard(ch_id)
        if e.text == "Access to file uploads has been limited for this guild":
            return "your server is limited by discord, cat bot cant operate here"
        return "sending message forbidden (no permissions)"
    except discord.NotFound:
        await channel.delete()
        temp_spawns_storage.discard(ch_id)
        return "not found (cant access channel)"
    except Exception as e:
        temp_spawns_storage.discard(ch_id)
        return str(e)

    if channel.cat_rains:
        temp_message_storage.add(message_is_sus.id)
    config.belated_catchers.pop(ch_id, None)
    channel.cat = message_is_sus.id
    channel.yet_to_spawn = 0
    channel.forcespawned = bool(force_spawn)
    channel.cattype = localcat
    await channel.save()
    temp_spawns_storage.discard(ch_id)
    log_stats("spawn")
    return f"ok, now i will send cats in <#{ch_id}>\nrun `/mod forget` to undo this"


async def resolve_reminder_guild_name(guild_id: int) -> str:
    guild = await Server.get_or_create(server_id=guild_id)
    try:
        if not guild.name:
            guild.name = (await bot.fetch_guild(guild_id)).name
            await guild.save()
    except Exception:
        guild.name = "Unknown Server"
        await guild.save()
    return guild.name


async def send_quest_reminders(quest_type: str, start_time: int) -> None:
    reminder_count = 0
    while True:
        record = await _get_pool().fetchrow(
            f"""
            WITH due AS (
                SELECT id
                FROM profile
                WHERE reminders_enabled = true AND reminder_{quest_type} != 0
                    AND (({quest_type}_cooldown != 0 AND {quest_type}_cooldown + 43200 < $1)
                    OR (reminder_{quest_type} > 1 AND reminder_{quest_type} < $1))
                ORDER BY reminder_{quest_type}
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE profile AS p
            SET reminder_{quest_type} = 0
            FROM due
            WHERE p.id = due.id
            RETURNING p.*
            """,
            start_time,
        )
        if not record:
            break
        user = Profile(record)
        await asyncio.sleep(0.2)

        await refresh_quests(user)
        await user.refresh_from_db()

        quest_data = config.battle["quests"][quest_type][user[f"{quest_type}_quest"]]

        embed = discord.Embed(
            title=f"{get_emoji(quest_data['emoji'])} {quest_data['title']}",
            description=f"Reward: **{user[f'{quest_type}_reward']}** XP",
            color=Colors.green,
        )

        view = View(timeout=VIEW_TIMEOUT)
        jump_button = Button(label="Jump", url=f"https://discord.com/channels/{user.guild_id}")
        view.add_item(jump_button)

        guild_name = await resolve_reminder_guild_name(user.guild_id)

        try:
            user_user = await User.get_or_create(user_id=user.user_id)
            user_dm = await fetch_dm_channel(user_user)
            await user_dm.send(f"A new quest is available in {guild_name}!", embed=embed, view=view)
        except Exception:
            pass
        reminder_count += 1

    log_stats("reminders", {"type": quest_type}, reminder_count)


async def send_season_reminders(start_time: int) -> None:
    reminder_count = 0
    while True:
        record = await _get_pool().fetchrow(
            """
            WITH due AS (
                SELECT id
                FROM profile
                WHERE reminders_enabled = true AND reminder_season != 0 AND reminder_season < $1
                ORDER BY reminder_season
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE profile AS p
            SET reminder_season = 0
            FROM due
            WHERE p.id = due.id
            RETURNING p.*
            """,
            start_time,
        )
        if not record:
            break
        user = Profile(record)
        await asyncio.sleep(0.2)

        await refresh_quests(user)
        await user.refresh_from_db()

        view = View(timeout=1)
        jump_button = Button(label="Jump", url=f"https://discord.com/channels/{user.guild_id}")
        view.add_item(jump_button)

        guild_name = await resolve_reminder_guild_name(user.guild_id)
        try:
            user_user = await User.get_or_create(user_id=user.user_id)
            user_dm = await fetch_dm_channel(user_user)
            await user_dm.send(
                f"A new Cattlepass season has started in {guild_name}! {get_command_mention('battlepass')}",
                view=view,
            )
        except Exception:
            pass
        reminder_count += 1

    log_stats("reminders", {"type": "season"}, reminder_count)


async def send_weekly_reminders(start_time: int) -> None:
    reminder_count = 0
    while True:
        record = await _get_pool().fetchrow(
            """
            WITH due AS (
                SELECT id
                FROM profile
                WHERE reminders_enabled = true AND reminder_weekly != 0 AND reminder_weekly < $1
                ORDER BY reminder_weekly
                LIMIT 1
                FOR UPDATE SKIP LOCKED
            )
            UPDATE profile AS p
            SET reminder_weekly = 0
            FROM due
            WHERE p.id = due.id
            RETURNING p.*
            """,
            start_time,
        )
        if not record:
            break
        user = Profile(record)
        await asyncio.sleep(0.2)

        await refresh_quests(user)
        await user.refresh_from_db()

        if not user.weekly_quest:
            continue

        quest_data = config.battle["quests"]["weekly"][user.weekly_quest]
        title = quest_data["title"]
        if user.weekly_quest == "bonus":
            title = "Complete 2 bonus minigames"
        embed = discord.Embed(
            title=f"{get_emoji(quest_data['emoji'])} {title}",
            description=f"Reward: **2000** XP + 1 {get_emoji('luckypack')} Lucky pack",
            color=Colors.green,
        )

        view = View(timeout=1)
        jump_button = Button(label="Jump", url=f"https://discord.com/channels/{user.guild_id}")
        view.add_item(jump_button)

        guild_name = await resolve_reminder_guild_name(user.guild_id)
        try:
            user_user = await User.get_or_create(user_id=user.user_id)
            user_dm = await fetch_dm_channel(user_user)
            await user_dm.send(f"A new weekly quest is available in {guild_name}!", embed=embed, view=view)
        except Exception:
            pass
        reminder_count += 1

    log_stats("reminders", {"type": "weekly"}, reminder_count)


async def update_snake(snake_data: Snake) -> None:
    sleep_time = snake_data.next_update - time.time()
    if sleep_time > 0:
        await asyncio.sleep(sleep_time)
    if murdered:
        return

    await snake_data.refresh_from_db()

    vote_reset_list = [0, 0, 0, -100]
    random.shuffle(vote_reset_list)

    valid_coords = {y * 10 + x for y in range(8) for x in range(8)}
    move_mappings = {-10: "⬆️", 10: "⬇️", -1: "⬅️", 1: "➡️"}

    snake_data.next_update = round(time.time() - (time.time() % 3600) + 3600)

    voter_ids = {p.user_id for p in await Profile.collect_limit(["user_id"], "voted_snake = true")}
    await _get_pool().execute("UPDATE profile SET voted_snake = false WHERE voted_snake = true;")

    if not snake_data.active:
        # reset game
        snake_data.pieces = [random.randint(0, 7) * 10 + random.randint(0, 7)]
        snake_data.apple = random.randint(0, 7) * 10 + random.randint(0, 7)
        while snake_data.apple == snake_data.pieces[0]:
            snake_data.apple = random.randint(0, 7) * 10 + random.randint(0, 7)
        snake_data.votes_left, snake_data.votes_up, snake_data.votes_down, snake_data.votes_right = vote_reset_list
        snake_data.active = True
        snake_data.dead = False
        await snake_data.save()
        return

    vote_results = {(-1, 0): snake_data.votes_up, (1, 0): snake_data.votes_down, (0, -1): snake_data.votes_left, (0, 1): snake_data.votes_right}
    first, second, _, fourth = list(dict(sorted(vote_results.items(), key=lambda item: item[1], reverse=True)).items())
    if first[1] <= 0 or first[1] <= second[1] * 1.15:
        # tie
        winner = fourth[0]
    else:
        # no tie
        winner = first[0]

    move_emoji = move_mappings[winner[0] * 10 + winner[1]]
    pieces = snake_data.pieces.copy()
    coords = pieces[-1]
    y, x = coords // 10 + winner[0], coords % 10 + winner[1]
    new_coords = y * 10 + x
    if not (0 <= y < 8 and 0 <= x < 8):
        # wall hit
        snake_data.active = False
        snake_data.dead = True
        await snake_data.save()
        await snake_dms(voter_ids, f"{move_emoji}💀 The snake has hit the wall!")
        return

    apple_y, apple_x = snake_data.apple // 10, snake_data.apple % 10
    if apple_y == y and apple_x == x:
        # apple eat
        pieces.append(new_coords)
        apple_options = list(valid_coords - set(pieces))
        if not apple_options:
            # win!
            snake_data.active = False
            await snake_data.save()
            await snake_dms(voter_ids, f"{move_emoji}🎉 You won!")
            return
        snake_data.apple = random.choice(apple_options)
        move_emoji += "🍎"
    else:
        # normal move
        pieces.append(new_coords)
        pieces.pop(0)
        if new_coords in pieces[:-1]:
            # tail hit
            snake_data.active = False
            snake_data.dead = True
            await snake_data.save()
            await snake_dms(voter_ids, f"{move_emoji}💀 The snake has hit it's tail!")
            return

    snake_data.pieces = pieces
    snake_data.votes_left, snake_data.votes_up, snake_data.votes_down, snake_data.votes_right = vote_reset_list
    await snake_data.save()
    await snake_dms(voter_ids, f"{move_emoji} The snake has moved!")


async def snake_dms(voter_ids: set[int], msg: str) -> None:
    for uid in list(voter_ids):
        try:
            user = await User.get_or_create(user_id=uid)
            if not user.snake_dms:
                continue
            user_dm = await fetch_dm_channel(user)
            await user_dm.send(msg)
            await asyncio.sleep(0.5)
        except Exception:
            pass


# a loop for various maintenance which is ran every minute
async def background_loop() -> None:
    global pointlaugh_ratelimit, reactions_ratelimit, loop_count, last_vote_cursor, server_count, emojis

    current_loop = loop_count
    loop_count += 1

    pointlaugh_ratelimit = {}
    reactions_ratelimit = {}
    temp_message_queue.clear()

    for store in (catchcooldown, fakecooldown, customcatcooldown, casino_lock, fish_lock, temp_catches_storage, temp_spawns_storage):
        store.expire(time.time())

    # clean up anything older than 5 minutes
    for ch_id in list(config.belated_catchers.keys()):
        if config.belated_catchers[ch_id].get("timestamp", 0) < time.time() - 300:
            del config.belated_catchers[ch_id]

    try:
        async with await anyio.open_file("config/emojis_cache.json", "r", encoding="utf-8") as f:
            emojis = json.loads(await f.read())
    except Exception:
        pass

    try:
        if current_loop % 10 == 0:
            raise NotImplementedError
        app_info = await bot.application_info()
        approx_server_count = app_info.approximate_guild_count
        if approx_server_count < 10_000:
            server_count = f"{approx_server_count:,}"
        elif approx_server_count < 100_000:
            server_count = f"{approx_server_count / 1000:,.1f}K"
        else:
            server_count = f"{approx_server_count // 1000:,}K"
        await bot.change_presence(activity=discord.CustomActivity(name=f"Catting in {server_count} servers"))
    except Exception:
        approx_server_count = None

    if config.CLUSTERING and not config.CLUSTERING_ZERO:
        return

    if config.TOP_GG_MODERN_TOKEN:
        try:
            async with aiohttp.ClientSession() as session:
                if approx_server_count and (not config.MIN_SERVER_SEND or approx_server_count > config.MIN_SERVER_SEND):
                    # send server count to top.gg
                    r = await session.post(
                        "https://top.gg/api/v1/projects/@me/metrics",
                        headers={"Authorization": f"Bearer {config.TOP_GG_MODERN_TOKEN}"},
                        json={"server_count": approx_server_count},
                    )
                    r.close()

                # post commands to top.gg
                r = await session.post(
                    "https://top.gg/api/v1/projects/@me/commands",
                    headers={"Authorization": f"Bearer {config.TOP_GG_MODERN_TOKEN}"},
                    json=[command.to_dict(bot.tree) for command in bot.tree._get_all_commands(guild=None) if command.to_dict(bot.tree)["type"] == 1],
                )
                r.close()

                # fallback fetch votes
                if last_vote_cursor:
                    suffix = "cursor=" + last_vote_cursor
                else:
                    timestamp = discord.utils.utcnow() - datetime.timedelta(minutes=1)
                    suffix = "startDate=" + timestamp.replace(tzinfo=None).isoformat()
                r = await session.get(
                    f"https://top.gg/api/v1/projects/@me/votes?{suffix}",
                    headers={"Authorization": f"Bearer {config.TOP_GG_MODERN_TOKEN}"},
                )
                response_data = await r.json()
                r.close()

                the_votes = response_data.get("data", [])
                for vote_data in the_votes:
                    if not vote_data.get("created_at", 0) or not vote_data.get("platform_id", 0):
                        continue
                    created_at = datetime.datetime.fromisoformat(vote_data["created_at"]).timestamp()
                    vote_user = await User.get_or_create(user_id=int(vote_data["platform_id"]))
                    await do_vote(vote_user, created_at)

                last_vote_cursor = response_data.get("cursor", "")
                async with await anyio.open_file("cursor.txt", "w") as f:
                    await f.write(last_vote_cursor)
                logger.info(f"Fetched {len(the_votes)} votes, cursor {last_vote_cursor}")

        except Exception:
            logger.warning("Posting to top.gg failed.")

    assert bot.user is not None

    # refresh snake
    snake_data = await Snake.get_or_create(id=1)
    if snake_data.next_update - time.time() < 58:
        bot.loop.create_task(update_snake(snake_data))

    # refresh materialized view
    await _get_pool().execute("REFRESH MATERIALIZED VIEW CONCURRENTLY profile_sums_mv;")

    # revive dead catch loops
    counter = 0
    async for channel in Channel.limit(["channel_id"], "yet_to_spawn < $1 AND cat = 0", time.time(), refetch=False):
        counter += 1
        await spawn_cat(channel.channel_id)
        await asyncio.sleep(0.1)
    log_stats("revived", {}, counter)

    # THIS IS CONSENTUAL AND TURNED OFF BY DEFAULT DONT BAN ME
    #
    # i wont go into the details of this because its a complicated mess which took me like solid 30 minutes of planning
    #
    # vote reminders
    reminder_count = 0
    start_time = int(time.time())
    while True:
        user = await User.collect(
            f"vote_time_topgg != 0 AND vote_time_topgg + 43200 < {start_time} AND reminder_vote != 0 AND reminder_vote < {start_time} "
            + 'AND EXISTS(SELECT 1 FROM profile WHERE profile.user_id = "user".user_id AND reminders_enabled = true) LIMIT 1',
        )
        if not user or not user[0]:
            break
        user = user[0]
        await asyncio.sleep(0.2)

        view = View(timeout=VIEW_TIMEOUT)
        button = Button(
            emoji=get_emoji("topgg"),
            label=random.choice(data.vote_button_texts),
            url="https://top.gg/bot/966695034340663367/vote",
        )
        view.add_item(button)

        try:
            user_dm = await fetch_dm_channel(user)
            await user_dm.send(
                "You can vote now!" if user.vote_streak < 10 else f"Vote now to keep your {user.vote_streak} streak going!",
                view=view,
            )
        except Exception:
            pass

        next_reminder = int(time.time()) + 12 * 3600
        streak_expires = user.vote_time_topgg + get_streak_extend_time(user.vote_streak) * 3600
        if user.vote_streak > 20 and next_reminder < streak_expires:
            user.reminder_vote = next_reminder
        else:
            user.reminder_vote = 0
        reminder_count += 1
        await user.save()

    log_stats("reminders", {"type": "vote"}, reminder_count)

    # catch and misc quest reminders
    await send_quest_reminders("catch", start_time)
    await send_quest_reminders("misc", start_time)
    await send_season_reminders(start_time)
    await send_weekly_reminders(start_time)

    # manual reminders
    async for reminder in Reminder.filter("time < $1", time.time()):
        try:
            user = await User.get_or_create(user_id=reminder.user_id)
            user_dm = await fetch_dm_channel(user)
            await user_dm.send(reminder.text)
            await asyncio.sleep(0.5)
        except Exception:
            pass
        await reminder.delete()

    # pulses
    if config.BACKUP_ID:
        backupchannel = bot.get_partial_messageable(config.BACKUP_ID)
        await backupchannel.send(f"In {server_count} servers, loop {current_loop}.")


async def on_connect() -> None:
    global emojis
    if len(emojis) != 0:
        return

    try:
        async with await anyio.open_file("config/emojis_cache.json", "r", encoding="utf-8") as f:
            emojis = json.loads(await f.read())
        return
    except Exception:
        pass

    emojis = {emoji.name: str(emoji) for emoji in await bot.fetch_application_emojis()}
    try:
        async with await anyio.open_file("config/emojis_cache.json", "w", encoding="utf-8") as f:
            await f.write(json.dumps(emojis))
    except Exception:
        pass


# some code which is run when bot is started
async def on_ready() -> None:
    global OWNER_ID, on_ready_debounce, gen_credits, public_key
    if on_ready_debounce:
        return
    on_ready_debounce = True
    logger.info("cat is now online")
    appinfo = bot.application
    if appinfo is not None:
        if appinfo.team and appinfo.team.owner_id:
            OWNER_ID = appinfo.team.owner_id
        else:
            OWNER_ID = appinfo.owner.id
        public_key = VerifyKey(bytes.fromhex(appinfo.verify_key))

    # fetch github contributors
    url = "https://api.github.com/repos/milenakos/cat-bot/contributors"
    contributors = []

    async with aiohttp.ClientSession() as session, session.get(url, headers={"User-Agent": "CatBot/1.0 https://github.com/milenakos/cat-bot"}) as response:
        if response.status == 200:
            data = await response.json()
            for contributor in data:
                login = contributor["login"].replace("_", r"\_")
                if login not in ["milenakos", "ImgBotApp", "imgbot[bot]", "Neoexm"]:
                    contributors.append(login)
        else:
            logger.warning(f"Error: {response.status} - {await response.text()}")

    gen_credits = "\n".join(
        [
            "Made by **Lia Milenakos**",
            "With contributions from **" + ", ".join(contributors) + "**",
            "Original Cat Image: **pathologicals**",
            "APIs: **weilbyte.dev, the-trivia-api.com, wordnik.com**",
            "Open Source Projects: **[discord.py](https://github.com/Rapptz/discord.py), [asyncpg](https://github.com/MagicStack/asyncpg)**",
            "Art, suggestions, and a lot more: **TheTrashCell**",
            "Banner art: **2braincelledcreature**",
            "Testers: **aflyde, azalichia, amethystultrakill, thetrashcell, ruby404.\\_., meryl.\\_n**",
            "Enjoying the bot: **You <3**",
        ]
    )


def to_roman_numeral(value: int) -> str:
    roman_map = {1: "I", 4: "IV", 5: "V", 9: "IX", 10: "X", 40: "XL", 50: "L", 90: "XC", 100: "C", 400: "CD", 500: "D", 900: "CM", 1000: "M"}
    result = ""
    remainder = value
    for i in sorted(roman_map.keys(), reverse=True):
        times = remainder // i
        remainder %= i
        result += roman_map[i] * times
    return result


def is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n < 4:
        return True
    if n % 2 == 0:
        return False
    for i in range(3, int(n**0.5) + 1, 2):
        if n % i == 0:
            return False
    return True


async def play_minigame(interaction: discord.Interaction, belated: dict | None = None) -> None:
    assert isinstance(interaction.channel, GuildMessageable)
    if belated is None:
        if interaction.channel.id not in config.belated_catchers:
            await interaction.response.send_message("No active minigame in this channel.", ephemeral=True)
            return
        belated = config.belated_catchers[interaction.channel.id]
    assert belated is not None

    if interaction.user.id not in [c[0] for c in belated["late_catchers"]]:
        await interaction.response.send_message("You are not eligible to play this minigame.", ephemeral=True)
        return

    cattype = belated["cattype"]
    if cattype == "Real" and not belated.get("trivia_answer"):
        await interaction.response.send_message("This minigame has expired.", ephemeral=True)
        return

    belated["late_catchers"] = [c for c in belated["late_catchers"] if c[0] != interaction.user.id]

    log_stats("minigame_start", {"cattype": cattype})

    modal = Modal(title="Bonus Cat Minigame")

    assert interaction.message is not None
    # ensure minigame is the same for all participants
    mrandom = random.Random(interaction.message.id)

    match cattype:
        case "Fine":
            random_text = mrandom.choice(data.sentences) + "\n" + mrandom.choice(data.sentences)
            picked = mrandom.choice(list({i for i in random_text.upper() if i.isalpha()}))
            answer = random_text.upper().count(picked)
            modal.add_item(TextDisplay(f"## Count the amount of {picked}'s in this text\n\n{random_text}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=2))
        case "Nice":
            random_numbers = [mrandom.randint(-100, 100) for _ in range(5)]
            answer = " ".join(map(str, sorted(random_numbers)))
            modal.add_item(TextDisplay(f"## Sort the numbers in ascending order\n\n{', '.join(map(str, random_numbers))}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=100))
        case "Good":
            random_text = mrandom.choice(data.sentences)
            answer = 0
            for vowel in "AEIOU":
                answer += random_text.lower().count(vowel.lower())
            modal.add_item(TextDisplay(f"## Count the amount of vowels (AEIOU, no Y) in the sentence below\n\n{random_text}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=2))
        case "Rare":
            base = mrandom.randint(200, 900)
            num_range = [base + (i * 100) for i in range(-2, 2)]
            mrandom.shuffle(num_range)
            items = {
                num_range[0]: str(num_range[0]),
                num_range[1]: str(num_range[1] // 2) + " * 2",
                num_range[2]: str(num_range[2] * 3) + "/3",
                num_range[3]: str(num_range[3] - 111) + " + 111",
            }
            items = dict(mrandom.sample(list(items.items()), len(items)))
            options = [discord.RadioGroupOption(label=value, value=str(key)) for key, value in items.items()]
            modal.add_item(discord.ui.Label(text="Choose the biggest number", component=discord.ui.RadioGroup(options=options, id=67)))
            answer = max(items.keys())
        case "Wild":
            colors = ["red", "yellow", "blue", "green"]
            options = [discord.RadioGroupOption(label=color) for color in colors]
            modal.add_item(discord.ui.Label(text="Three options are safe, and one is a fail", component=discord.ui.RadioGroup(options=options, id=67)))
            # intentionally don't use mrandom
            answer = random.choice(colors)
        case "Gremlin":
            expr = str(mrandom.randint(1, 15)) + " + " + str(mrandom.randint(1, 15)) + " * " + str(mrandom.randint(2, 10))
            modal.add_item(
                discord.ui.Label(text=f"What's the result of {expr}?", component=discord.ui.TextInput(placeholder="Answer", id=67, min_length=1, max_length=3))
            )
            answer = eval(expr)
        case "Epic":
            random_text = mrandom.choice(data.sentences)
            answer = random_text.upper()
            modal.add_item(TextDisplay(f"## Retype this text in UPPERCASE\n\n{random_text}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=100))
        case "Sus":
            random_text = mrandom.choice(data.sentences)
            random_letter = ""
            while not random_letter.isalpha():
                random_letter = mrandom.choice(random_text).upper()
            answer = random_text.replace(random_letter, "").replace(random_letter.lower(), "")
            modal.add_item(
                TextDisplay(
                    f"## Retype this text without the letter '{random_letter}/{random_letter.lower()}'\n\n{random_text}",
                )
            )
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=100))
        case "Brave":
            asc_digits = sorted(mrandom.sample(range(1, 10), 6))
            answer = "".join(map(str, asc_digits))
            option_texts = [answer]
            while len(option_texts) < 25:
                candidate_digits = [mrandom.randint(1, 9) for _ in range(6)]
                candidate = "".join(map(str, candidate_digits))
                if candidate in option_texts:
                    continue
                if all(candidate_digits[i] < candidate_digits[i + 1] for i in range(5)):
                    continue
                option_texts.append(candidate)
            mrandom.shuffle(option_texts)
            options = [discord.SelectOption(label=text, value=text) for text in option_texts]
            modal.add_item(discord.ui.Label(text="Find the number whose digits only ascend", component=discord.ui.Select(options=options, id=67)))
        case "Rickroll":
            answer = mrandom.choice(rickroll_list) + ". " + mrandom.choice(rickroll_list)
            modal.add_item(TextDisplay(f"## Retype this text\n\n{answer}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=200))
        case "Reverse":
            line = mrandom.choice(data.sentences)
            split_line = line.split()
            split_line.reverse()
            answer = " ".join(split_line)
            modal.add_item(TextDisplay(f"## Reverse the word order of this text\n\n{line}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=100))
        case "Superior":
            number = mrandom.randint(10_000, 99_999)
            answer = sum(int(i) for i in str(number))
            modal.add_item(TextDisplay(f"## What is the sum of the digits of this number\n\n{number}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=2))
        case "Trash":
            answer = mrandom.choice(data.bomb_party_prompts)
            modal.add_item(
                discord.ui.Label(
                    text=f"Type a 6+ letter word containing {answer}", component=discord.ui.TextInput(placeholder="Answer", id=67, min_length=6, max_length=50)
                )
            )
        case "Legendary":
            raw_words = mrandom.choice(data.sentences).split()
            words = [re.sub(r"[^a-zA-Z]", "", w) for w in raw_words]
            words = [w for w in words if w][:4]
            shuffled = words.copy()
            mrandom.shuffle(shuffled)
            answer = " ".join(sorted(words, key=str.lower))
            modal.add_item(TextDisplay(f"## Put these words in alphabetical order\n\n{' '.join(shuffled)}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=100))
        case "Mythic":
            answer = mrandom.randint(15, 89)
            modal.add_item(TextDisplay(f"## What's the value of this roman numeral?\n\n{to_roman_numeral(answer)}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=3))
        case "8bit":
            powers = {"³": 2**3, "⁴": 2**4, "⁵": 2**5, "⁶": 2**6}
            power = mrandom.choice(list(powers.keys()))
            answer = powers[power]
            modal.add_item(discord.ui.Label(text=f"What's 2{power}?", component=discord.ui.TextInput(placeholder="Answer", id=67, min_length=1, max_length=3)))
        case "Corrupt":
            bin_string = "".join(mrandom.choice(["0", "1"]) for _ in range(50))
            to_count = mrandom.choice(["0", "1"])
            answer = bin_string.count(to_count)
            modal.add_item(TextDisplay(f"## How many {to_count}s are in this binary number?\n\n{bin_string}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=2))
        case "Professor":
            answer = mrandom.choice(cattypes)
            show = list(answer)
            mrandom.shuffle(show)
            show = "".join(show).upper()
            modal.add_item(TextDisplay(f"## Decode this cat type\n\n{show}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=20))
        case "Divine":
            letter_mappings = dict(data.letter_mapping)
            letter_mappings.update({v: k for k, v in letter_mappings.items()})  # reverse mappings
            sentence = mrandom.choice(data.sentences).upper()
            answer = mrandom.randint(2, 5)
            valid_indices = [i for i, c in enumerate(sentence) if c in letter_mappings]
            mrandom.shuffle(valid_indices)
            swap_indices = valid_indices[:answer]
            changed = list(sentence)
            for idx in swap_indices:
                changed[idx] = letter_mappings[sentence[idx]]
            changed = "".join(changed)
            modal.add_item(TextDisplay(f"## How many letters are different between the sentences?\n\n{sentence}\n\n{changed}"))
            modal.add_item(discord.ui.TextInput(label="Answer", id=67, min_length=1, max_length=2))
        case "Real":
            question_text = belated["trivia_answer"]["question_text"]
            correct_answer = belated["trivia_answer"]["correct_answer"]
            answers = belated["trivia_answer"]["answers"]

            options = []
            answer = correct_answer
            for answer_value in answers:
                options.append(discord.RadioGroupOption(label=answer_value[:100], value=answer_value[:100]))
            modal.add_item(TextDisplay(f"## {question_text}"))
            modal.add_item(discord.ui.Label(text="Answer", component=discord.ui.RadioGroup(options=options, id=67)))
        case "Ultimate":
            number = mrandom.randint(10, 150)
            answer = "Yes" if is_prime(number) else "No"
            options = [discord.RadioGroupOption(label="Yes", value="Yes"), discord.RadioGroupOption(label="No", value="No")]
            modal.add_item(discord.ui.Label(text=f"Is {number} a prime number?", component=discord.ui.RadioGroup(options=options, id=67)))
        case "eGirl":
            answer = "meow"
            modal.add_item(
                discord.ui.Label(
                    text="Meow agressively.",
                    component=discord.ui.TextInput(placeholder="meow mrrrp miau nyaa~ :3", min_length=69, max_length=2000, style=discord.TextStyle.long, id=67),
                )
            )
    start = time.time()
    end = int(start) + 45
    modal.add_item(TextDisplay(f"-# Time's up <t:{end}:R>"))

    async def check_minigame(interaction: discord.Interaction) -> None:
        nonlocal answer, start

        submitted_time = time.time()
        if submitted_time > end:
            await interaction.response.send_message("❌ You weren't fast enough!", ephemeral=True)
            log_stats("minigame_timeout")
            return
        answer_item = modal.find_item(67)
        if isinstance(answer_item, (discord.ui.TextInput, discord.ui.RadioGroup)):
            answer_raw = answer_item.value
        elif isinstance(answer_item, discord.ui.Select):
            answer_raw = answer_item.values[0]
        else:
            return

        assert answer_raw is not None

        def clean_answer_input(raw: str) -> str:
            return " ".join(re.sub(r"[^0-9A-Za-z \-]+", "", raw.replace(",", " ")).split())

        answer_clean = clean_answer_input(answer_raw)  # user answer
        answer = clean_answer_input(str(answer))  # correct answer

        correct = False
        match cattype:
            case "Trash" if answer in answer_clean.upper():
                try:
                    async with aiohttp.ClientSession() as session:
                        for attempt in [answer_clean.lower(), answer_clean.upper(), answer_clean.capitalize()]:
                            async with session.get(
                                f"https://api.wordnik.com/v4/word.json/{attempt}/definitions?api_key={config.WORDNIK_API_KEY}&useCanonical=true&includeTags=false&includeRelated=false&limit=1",
                                headers={"User-Agent": "CatBot/1.0 https://github.com/milenakos/cat-bot"},
                            ) as response:
                                response_text = await response.text()
                                correct = "from" in response_text
                                if correct:
                                    break
                except Exception:
                    # assume word is valid
                    correct = True
            case "Trash":
                correct = False
            case "eGirl":
                # need atleast 10 signals
                signals = 0
                answer_clean = answer_raw.lower()
                for word in ["meow", "purr", "nya", "miau", "mrrp", "www", "ppp", "uuu", "333", ":3", "~"]:
                    signals += answer_clean.count(word)
                correct = signals >= 10
                answer = "10+ meow signals"
                answer_clean = f"{signals} meow signals"
            case "Epic":
                correct = answer_clean == str(answer)
            case "Wild":
                correct = answer_clean != str(answer)
                answer = "not " + answer
            case _:
                correct = answer_clean.lower() == str(answer).lower()

        if correct:
            assert interaction.guild is not None
            profile = await Profile.get_or_create(user_id=interaction.user.id, guild_id=interaction.guild.id)
            profile.bonus_catches += 1
            profile[f"cat_{cattype}"] += 3
            new_count = profile[f"cat_{cattype}"]
            await profile.save()
            icon = get_aura_emoji(cattype, profile.cat_auras)
            await interaction.response.send_message(
                f"✅ {interaction.user.mention} got +3 {icon} {cattype} bonus cats. ({submitted_time - start:.2f}s, {new_count:,} total)"
            )
            await progress(interaction, profile, "bonus")
            log_stats("minigame_success", {"cattype": cattype})
            await achemb(interaction, "minigamer", "followup")
            if cattype == "Rare":
                await achemb(interaction, "math_jumpscare", "followup")
        else:
            await interaction.response.send_message(f"❌ Better luck next time!\nCorrect answer: `{answer}`\nYour answer: `{answer_clean}`", ephemeral=True)
            log_stats("minigame_fail", {"cattype": cattype})

    modal.on_submit = check_minigame
    await interaction.response.send_modal(modal)


async def belated_window_task(
    msg: discord.PartialMessage,
    window: float,
    chance: float,
    catch_confirm: discord.Message | None,
    is_rain: bool = False,
    entry: dict | None = None,
) -> None:
    belated_pre = entry if entry is not None else config.belated_catchers.get(msg.channel.id, {})
    if full_event := belated_pre.get("full_event"):
        try:
            await asyncio.wait_for(full_event.wait(), timeout=window)
        except TimeoutError:
            pass
    else:
        await asyncio.sleep(window)
    if not is_rain:
        try:
            await msg.delete()
        except Exception:
            pass

    belated = config.belated_catchers.get(msg.channel.id)
    if entry is not None:
        if belated is not entry:
            return
    elif not belated:
        return
    assert isinstance(belated, dict)
    eligible_catchers = belated["late_catchers"].copy()
    catchers = eligible_catchers[1:]

    log_stats("late_catchers", {"count": str(len(catchers))})

    icon = get_emoji(belated["cattype"].lower() + "cat")
    has_bonus = random.random() < chance

    async def reply_or_send(target: discord.Message | None, text: str, **kwargs) -> discord.Message:
        try:
            assert target is not None
            return await target.reply(text, **kwargs)
        except Exception:
            return await msg.channel.send(text, **kwargs)

    guild_id = get_guild_id(msg)
    profiles = [await Profile.get_or_create(user_id=catcher[0], guild_id=guild_id) for catcher in catchers]
    eligible_profiles = [await Profile.get_or_create(user_id=catcher[0], guild_id=guild_id) for catcher in eligible_catchers]

    def late_overview() -> str:
        build_string = f"{get_emoji('pointlaugh')} Late {belated['cattype']} catchers:\n"
        for profile, catcher in zip(profiles, catchers):
            build_string += f"{get_aura_emoji(belated['cattype'], profile.cat_auras)} {catcher[1]}\n"
        build_string += f"-# up to 3 late catchers within {window}s get +1 cat without boosts"
        return build_string

    # rain bonus: process rewards and combine with late-catchers message
    if has_bonus and belated["is_rain"]:
        log_stats("bonus_cat", {"rain": "true", "cattype": belated["cattype"]})
        for u in eligible_profiles:
            u[f"cat_{belated['cattype']}"] += 1
            await u.save()
            if msg.channel.id in config.cat_cought_rain:
                if belated["cattype"] not in config.cat_cought_rain[msg.channel.id]:
                    config.cat_cought_rain[msg.channel.id][belated["cattype"]] = []
                config.cat_cought_rain[msg.channel.id][belated["cattype"]].append(f"<@{u.user_id}>")
        parts = []
        if catchers:
            parts.append(late_overview())
        parts.append(f"🎁 Bonus {icon} {belated['cattype']} cat! Everyone who caught it gets +1 extra cat!")
        await reply_or_send(catch_confirm, "\n".join(parts))
        return

    if catchers:
        catch_confirm = await reply_or_send(catch_confirm, late_overview())

    # non-rain bonus: minigame button
    if has_bonus:
        log_stats("bonus_cat", {"rain": "false", "cattype": belated["cattype"]})
        view = View(timeout=10)
        button = Button(style=discord.ButtonStyle.green, label="Go!")
        view.add_item(button)
        pings = " ".join([f"<@{catcher[0]}>" for catcher in eligible_catchers])

        if belated["cattype"] == "Real":
            # pre-fetch the trivia question so it's consistent for all players
            try:
                async with (
                    aiohttp.ClientSession() as session,
                    session.get(
                        "https://the-trivia-api.com/v2/questions?limit=1&difficulties=easy",
                        headers={"User-Agent": "CatBot/1.0 https://github.com/milenakos/cat-bot"},
                    ) as response,
                ):
                    stuff = await response.json()
                    question = stuff[0]
                    question_text = question["question"]["text"]
                    correct_answer = question["correctAnswer"]
                    answers = question["incorrectAnswers"] + [correct_answer]
            except Exception:
                question_text = "Are cats awesome?"
                answers = ["Yes", "No", "Meh", "IDK"]
                correct_answer = "Yes"

            random.shuffle(answers)
            if msg.channel.id not in config.cat_cought_rain:
                config.cat_cought_rain[msg.channel.id] = {}

            belated["trivia_answer"] = {"question_text": question_text, "correct_answer": correct_answer, "answers": answers}

        minigame_entry = belated

        async def play_this_minigame(interaction: discord.Interaction) -> None:
            await play_minigame(interaction, minigame_entry)

        button.callback = play_this_minigame

        h = await reply_or_send(
            catch_confirm,
            f"""🎁 **BONUS {icon} {belated["cattype"].upper()} CAT!**
Anyone who cought this cat can play a minigame and potentially **get +3 more!**
-# {pings}""",
            view=view,
            allowed_mentions=discord.AllowedMentions(users=True),
        )
        await h.delete(delay=10)


async def on_raw_message_edit(payload: discord.RawMessageUpdateEvent) -> None:
    # spawn message edits fail if you edit a message too quickly after sending it
    # due to a race with image fetching on discord-side
    if payload.message_id in temp_message_storage:
        temp_message_storage.discard(payload.message_id)
        await temp_message_queue[payload.message_id].put("ok")


async def catch_cat(message: discord.Message) -> None:
    assert isinstance(message.channel, GuildMessageable)
    guild_id = get_guild_id(message)
    user, channel, server = await asyncio.gather(
        Profile.get_or_create(guild_id=guild_id, user_id=message.author.id),
        Channel.get_or_none(channel_id=message.channel.id),
        Server.get_or_create(server_id=guild_id),
    )
    if not server.name_style_set:
        try:
            # set the bot display name style
            await bot.http.request(
                discord.http.Route("PATCH", f"/guilds/{guild_id}/members/@me"),
                json={"display_name_font_id": 3, "display_name_effect_id": 5, "display_name_colors": [16738816]},
            )
            server.name_style_set = True
            await server.save()
        except Exception:
            pass
    if not channel or not channel.cattype:
        return
    if (
        not channel
        or not channel.cat
        or channel.cat in temp_catches_storage
        or user.timeout > time.time()
        or (server.anti_double_catch and user.last_catch_channel != message.channel.id and user.last_catch + 300 > time.time())
    ):
        # laugh at this user
        do_laugh = channel and channel.cat_rains == 0 and pointlaugh_ratelimit.get(message.channel.id, 0) < 10

        # belated catching
        if message.channel.id in config.belated_catchers:
            current_time = message.created_at.timestamp()
            belated = config.belated_catchers[message.channel.id]
            is_rain = belated.get("late_rain", belated.get("is_rain", False))
            catch_window = 3 if server.legacy_catching else (1 if is_rain else 5)
            if (
                channel
                and "users" in belated
                and "time" in belated
                and belated.get("timestamp", 0) + 5 > current_time
                and message.author.id not in belated["users"]
            ):
                belated["users"].append(message.author.id)
                if (
                    not server.legacy_catching
                    and channel.cattype
                    and user.timeout <= time.time()
                    and len(belated["late_catchers"]) < 4
                    and belated.get("timestamp", 0) + catch_window > current_time
                    and not (server.anti_double_catch and user.last_catch_channel != message.channel.id and user.last_catch + 300 > time.time())
                ):
                    do_laugh = False
                    user[f"cat_{channel.cattype}"] += 1
                    user.total_catches += 1
                    user.last_catch = int(time.time())
                    user.last_catch_channel = message.channel.id
                    icon = get_emoji(channel.cattype.lower() + "cat")
                    new_count = user[f"cat_{channel.cattype}"]
                    delay = abs(current_time - belated["timestamp"])
                    delay_str = f"+{round(delay, 3) if delay < 1 else round(delay, 2)}s"
                    belated["late_catchers"].append(
                        (message.author.id, f"{message.author.name.replace('_', '\\_')} ({delay_str}, {new_count:,} total)"),
                    )
                    if len(belated["late_catchers"]) >= 4 and "full_event" in belated:
                        belated["full_event"].set()
                    if channel.channel_id in config.cat_cought_rain:
                        if channel.cattype not in config.cat_cought_rain[channel.channel_id]:
                            config.cat_cought_rain[channel.channel_id][channel.cattype] = []
                        config.cat_cought_rain[channel.channel_id][channel.cattype].append(f"<@{user.user_id}>")
                    await user.save()
                if user.catnip_active >= time.time() or user.hibernation:
                    await bounty(message, user, channel.cattype)
                prism_counts = await _get_pool().fetchrow(
                    'SELECT count(*) AS total, count(*) FILTER (WHERE user_id = $2) AS mine FROM "prism" WHERE guild_id = $1;',
                    guild_id,
                    message.author.id,
                )
                total_count = prism_counts["total"]
                user_count = prism_counts["mine"]
                prism_boost = 0.06 * math.log(2 * total_count + 1) + 0.05 * math.log(2 * user_count + 1)
                time_proxy = belated.get("time", 10) + current_time - belated.get("timestamp", 0)
                await refresh_quests(user)
                quests = await build_catch_quests(user, channel.cattype, time_proxy, prism_boost > random.random())
                await multi_progress(message, user, quests, True)
                vote_time_user = await User.get_or_create(user_id=message.author.id)

                if vote_time_user.tutorial_state == 0:
                    text = f"👋 Welcome to Cat Bot! Check out the {get_command_mention('tutorial')} to get started (includes a free gift!)"
                    try:
                        await message.reply(text, allowed_mentions=discord.AllowedMentions(users=True))
                    except Exception:
                        await message.channel.send(f"{message.author.mention} {text}", allowed_mentions=discord.AllowedMentions(users=True))
                    vote_time_user.tutorial_state = 1
                    await vote_time_user.save()
                elif vote_time_user.tutorial_state == 2:
                    text = f"✅ Run {get_command_mention('tutorial')} to continue"
                    try:
                        await message.reply(text, allowed_mentions=discord.AllowedMentions(users=True))
                    except Exception:
                        await message.channel.send(f"{message.author.mention} {text}", allowed_mentions=discord.AllowedMentions(users=True))
                    vote_time_user.tutorial_state = 3
                    await vote_time_user.save()

        try:
            if do_laugh and await check_channel_setupped(server, message.channel):
                await message.add_reaction(get_emoji("pointlaugh"))
                pointlaugh_ratelimit[message.channel.id] = pointlaugh_ratelimit.get(message.channel.id, 0) + 1
        except Exception:
            pass
    else:
        pls_remove_me_later_k_thanks = channel.cat
        temp_catches_storage.add(channel.cat)
        decided_time = random.uniform(channel.spawn_times_min, channel.spawn_times_max)

        cat_rain_end = False
        if channel.cat_rains > 0:
            channel.cat_rains -= 1
            if channel.cat_rains == 0:
                cat_rain_end = True
            else:
                decided_time = random.uniform(1, 2)
                channel.rain_should_end = int(time.time() + decided_time)

        belated_entry = {
            "time": 0,
            "users": [message.author.id],
            "timestamp": message.created_at.timestamp(),
            "cattype": channel.cattype,
            "is_rain": cat_rain_end or channel.cat_rains > 0,
            "late_rain": cat_rain_end or channel.cat_rains > 0,
            "late_catchers": [(message.author.id, None)],
            "full_event": asyncio.Event(),
        }
        config.belated_catchers[message.channel.id] = belated_entry
        if channel.cat_rains > 0 and not cat_rain_end:
            await announce_rain_remaining(message.channel.id, channel.cat_rains)

        if channel.yet_to_spawn < time.time():
            # if there isnt already a scheduled spawn
            channel.yet_to_spawn = int(time.time() + decided_time + 10)
        else:
            channel.yet_to_spawn = 0
            decided_time = 0
        force_rain_summary = {}

        try:
            current_time = message.created_at.timestamp()
            channel.lastcatches = int(current_time)
            cat_temp = channel.cat
            channel.cat = 0
            le_emoji = None
            try:
                if channel.cattype != "":
                    catchtime = discord.utils.snowflake_time(cat_temp)
                    le_emoji = str(channel.cattype)
                else:
                    var = await message.channel.fetch_message(cat_temp)
                    catchtime = var.created_at
                    catchcontents = var.content
                    if not catchcontents:
                        for component in var.components:
                            if isinstance(component, discord.TextDisplay):
                                catchcontents = component.content
                                break

                    partial_type = None
                    for v in allowedemojis:
                        if v in catchcontents:
                            partial_type = v
                            break

                    if not partial_type:
                        if "thetrashcellcat" in catchcontents:
                            partial_type = "trashcat"
                            le_emoji = "Trash"
                        elif "babycat" in catchcontents:
                            partial_type = "gremlincat"
                            le_emoji = "Gremlin"
                    else:
                        for i in cattypes:
                            if i.lower() in partial_type:
                                le_emoji = i
                                break
                    assert le_emoji is not None
            except Exception:
                config.belated_catchers.pop(message.channel.id, None)
                try:
                    await message.channel.send(f"oopsie poopsie i cant access the original message but {message.author.mention} *did* catch a cat rn")
                except Exception:
                    pass
                return

            send_target = message.channel
            precatch_reads = asyncio.gather(
                _get_pool().fetchval("SELECT sum_blessing_minutes FROM user_sums_mv;"),
                _get_pool().fetchrow(
                    'SELECT count(*) AS total, count(*) FILTER (WHERE user_id = $2) AS mine FROM "prism" WHERE guild_id = $1;',
                    guild_id,
                    message.author.id,
                ),
                User.get_or_create(user_id=message.author.id),
                Prism.collect("guild_id = $1 AND user_id = $2 ORDER BY random() LIMIT 1", guild_id, message.author.id),
                Prism.collect("guild_id = $1 ORDER BY random() LIMIT 1", guild_id),
            )
            try:
                # some math to make time look cool
                then = catchtime.timestamp()
                time_caught = round(abs(current_time - then), 3)  # cry about it
                if time_caught >= 1:
                    time_caught = round(time_caught, 2)

                days, time_left = divmod(time_caught, 86400)
                hours, time_left = divmod(time_left, 3600)
                minutes, seconds = divmod(time_left, 60)

                caught_time = ""
                if days:
                    caught_time += str(int(days)) + " days "
                if hours:
                    caught_time += str(int(hours)) + " hours "
                if minutes:
                    caught_time += str(int(minutes)) + " minutes "
                if seconds:
                    pre_time = round(seconds, 3)
                    if pre_time % 1 == 0:
                        # replace .0 with .00 basically
                        pre_time = str(int(pre_time)) + ".00"
                    caught_time += str(pre_time) + " seconds "
                do_time = True
                if not caught_time:
                    caught_time = "0.000 seconds (woah) "
                if time_caught <= 0:
                    do_time = False
            except Exception:
                # if some of the above explodes just give up
                do_time = False
                caught_time = "undefined amounts of time "
                time_caught = 0
            belated_entry["time"] = time_caught

            if channel.cat_rains > 0 or cat_rain_end:
                do_time = False

            suffix_string = ""
            silly_amount = 1

            # perky!
            double_chance = 0
            triple_chance = 0
            single_chance = 100
            none_chance = 0
            double_boost_chance = 0
            rain_chance = 0
            purr_all_triple = False
            purr_all_hit = False
            packs = []
            double_boost = False
            double_first = 0
            timer_add_chance = 0
            packs_gained = []
            bonus_chance = 0.02 * math.log2(CAT_VALUES[channel.cattype] - 0.7)
            bonus_chance_increase = 0

            if user.perks:
                if user.catnip_active < time.time():
                    if user.catnip_active != 1:
                        user.catnip_active = 1
                        suffix_string += f"\n{get_emoji('catnip_disabled')} Your catnip expired! Run {get_command_mention('catnip')} to get more."
                    perks = []
                else:
                    perks = user.perks
                perks_info = catnip_list["perks"]

                if len(perks) > 0:
                    log_stats("catnip", {"perks": str(len(perks))})

                for perk in perks:
                    h = perk.split("_")
                    rarity = int(h[0])
                    type = int(h[1])
                    id = perks_info[type - 1]["id"]

                    match id:
                        case "double":
                            double_chance += perks_info[0]["values"][rarity]
                            single_chance -= perks_info[0]["values"][rarity]
                        case "triple_none":
                            triple_chance += perks_info[1]["values"][rarity]
                            none_chance += perks_info[1]["values"][rarity] / 2
                            single_chance -= perks_info[1]["values"][rarity] * (1.5)
                        case _ if "pack" in id:
                            for num, pack in enumerate(data.pack_data):
                                if pack["name"].lower() in id:
                                    packs.append((num, perks_info[type - 1]["values"][rarity]))
                                    break
                        case "double_boost":
                            double_boost_chance += perks_info[8]["values"][rarity]
                        case "triple_ach":
                            purr_all_triple = True
                        case "timer_add":
                            timer_add_chance += perks_info[10]["values"][rarity]
                        case "rain_boost":
                            rain_chance += perks_info[12]["values"][rarity]
                        case "double_first":
                            double_first += perks_info[13]["values"][rarity]
                        case "bonus_catcher":
                            bonus_chance_increase += perks_info[14]["values"][rarity]

                for i in packs:
                    chance = random.random() * 100
                    if chance <= i[1]:
                        pack_name = data.pack_data[i[0]]["name"]
                        packs_gained.append(pack_name)
                        user[f"pack_{pack_name.lower()}"] += 1
                        suffix_string += (
                            f"\n{get_emoji(pack_name.lower() + 'pack')} You got a {pack_name} pack! "
                            f"You now have {user[f'pack_{pack_name.lower()}']:,} packs of this type!"
                        )

                chance = random.random() * 100
                if chance <= double_boost_chance:
                    double_boost = True

                chance = random.random() * 100
                if chance <= timer_add_chance:
                    user.catnip_active += 300
                    suffix_string += f"\n⏰ You got +5 minutes on your catnip timer! It will now expire <t:{user.catnip_active}:R>"

                if double_first > user.catnip_total_cats:
                    user.catnip_total_cats += 1
                    double_chance = 100 - triple_chance
                    single_chance = 0
                    none_chance = 0

                if time_caught > 0 and time_caught == int(time_caught):
                    user.perfection_count += 1
                    if purr_all_triple:
                        purr_all_hit = True
                        triple_chance = 0
                        double_chance = 0
                        single_chance = 0
                        none_chance = 0

                if "undefined" not in caught_time and time_caught > 0:
                    raw_digits = "".join(char for char in caught_time[:-1] if char.isdigit())
                    if len(set(raw_digits)) == 1 and purr_all_triple:
                        purr_all_hit = True
                        triple_chance = 0
                        double_chance = 0
                        single_chance = 0
                        none_chance = 0

                if single_chance < 0:
                    single_chance = 0
                    double_chance = 100 - triple_chance - none_chance
                if double_chance < 0:
                    double_chance = 0
                    none_chance = 33
                    triple_chance = 67
                none_chance = max(none_chance, 0)
                if bonus_chance_increase > 0:
                    bonus_chance *= 1 + (bonus_chance_increase * 0.01)

                if random.random() * 100 < rain_chance and server.do_rain and channel.cat_rains == 0:
                    channel.cat_rains += 10
                    force_rain_summary = config.cat_cought_rain.get(channel.channel_id, {}).copy()
                    decided_time = random.uniform(1, 2)
                    channel.rain_should_end = int(time.time() + decided_time)
                    channel.yet_to_spawn = 0
                    suffix_string += f"\n☔{get_emoji('catnip')} Catnip started a short rain! 10 cats will spawn."
                    config.cat_cought_rain[channel.channel_id] = {}
                    config.rain_starter[channel.channel_id] = message.author.id
                    bot.loop.create_task(rain_recovery_loop(channel))

                chance = random.random() * 100
                if purr_all_hit:
                    silly_amount *= 4
                    suffix_string += f"\n{get_emoji('catnip')}{get_emoji('catnip')} catnip worked! your cat was QUADRUPLED by catnip!1!!1!"
                    user.catnip_activations += 3
                elif chance <= triple_chance:
                    silly_amount *= 3
                    suffix_string += f"\n{get_emoji('catnip')}{get_emoji('catnip')} catnip worked! your cat was TRIPLED by catnip!1!!1!"
                    user.catnip_activations += 2
                elif chance <= triple_chance + double_chance:
                    silly_amount *= 2
                    suffix_string += f"\n{get_emoji('catnip')} catnip worked! your cat was doubled by catnip!!1!"
                    user.catnip_activations += 1
                elif chance <= triple_chance + double_chance + single_chance:
                    silly_amount *= 1
                elif chance <= triple_chance + double_chance + single_chance + none_chance:
                    silly_amount *= 0
                    suffix_string += "\n🚫 catnip failed! your cat was uncought. tragic."

            blessing_minutes, prism_counts, vote_time_user, user_prisms, total_prisms = await precatch_reads
            total_count = prism_counts["total"]
            user_count = prism_counts["mine"]

            # blessings
            bless_chance = blessing_minutes * 0.0001 * 0.01
            if bless_chance > random.random():
                # woo we got blessed thats pretty cool
                if silly_amount == 0:
                    silly_amount += 1
                else:
                    silly_amount *= 2

                blesser_l = await User.collect("blessings_enabled = true AND rain_minutes_bought > 0 ORDER BY -ln(random()) / rain_minutes_bought LIMIT 1")
                blesser = blesser_l[0]
                blesser.cats_blessed += 1
                if not blesser.username:
                    blesser.username = (await bot.fetch_user(blesser.user_id)).name
                bot.loop.create_task(blesser.save())

                log_stats("bless")

                if blesser.blessings_anonymous:
                    blesser_text = "💫 Anonymous Supporter"
                else:
                    blesser_text = f"{blesser.emoji or '💫'} {blesser.username}"

                if silly_amount > 1:
                    suffix_string += f"\n{blesser_text} blessed your catch and it got doubled!"
                else:
                    suffix_string += f"\n{blesser_text} blessed your catch and it got saved!"

            # aura farming
            if random.random() < CAT_VALUES[channel.cattype] / 100000:
                type_idx = cattypes.index(channel.cattype)
                if user.cat_auras[type_idx] != "r":
                    new_auras = user.cat_auras.copy()
                    new_auras[type_idx] = "r"
                    user.cat_auras = new_auras
                    suffix_aura_emoji = get_emoji(f"{channel.cattype.lower()}cat_r")
                    suffix_string += f"\n{suffix_aura_emoji} Rainbow aura for {channel.cattype} cat unlocked!!!"
                    if channel.cat_rains > 0 or cat_rain_end:
                        auras = config.cat_cought_rain.setdefault(channel.channel_id, {}).setdefault("_auras", {})
                        auras.setdefault(f"<@{user.user_id}>", []).append(suffix_aura_emoji)

            # calculate prism boost
            was_raining = cat_rain_end or channel.cat_rains > 0
            global_boost = 0.06 * math.log(2 * total_count + 1)
            user_boost = global_boost + 0.05 * math.log(2 * user_count + 1)
            did_boost = False
            le_old_emoji = le_emoji
            if user_boost > random.random():
                # determine whodunnit
                if random.uniform(0, user_boost) > global_boost:
                    # boost from our own prism
                    prism_which_boosted = user_prisms[0] if user_prisms else total_prisms[0]
                else:
                    # boost from any prism
                    prism_which_boosted = total_prisms[0]

                if prism_which_boosted.user_id == message.author.id:
                    boost_applied_prism = "Your prism " + prism_which_boosted.name
                else:
                    boost_applied_prism = f"<@{prism_which_boosted.user_id}>'s prism " + prism_which_boosted.name

                did_boost = True
                rainboost = None
                user.boosted_catches += 1
                prism_which_boosted.catches_boosted += 1
                bot.loop.create_task(prism_which_boosted.save())
                log_stats("boost", {"from": le_emoji})
                idx_shift = 0
                try:
                    overflow = False
                    le_old_emoji = le_emoji
                    if double_boost:
                        idx_shift = cattypes.index(le_emoji) + 2
                    else:
                        idx_shift = cattypes.index(le_emoji) + 1
                    le_emoji = cattypes[idx_shift]
                except IndexError:
                    overflow = True
                    le_emoji = cattypes[-1]
                    if not channel.forcespawned and server.do_rain:
                        if idx_shift == len(cattypes) + 1:
                            rainboost = 600
                        else:
                            rainboost = 300
                        log_stats("boost_to_rain", {"length": str(rainboost)})
                        channel.cat_rains += int(rainboost / 60) * 22
                        force_rain_summary = config.cat_cought_rain.get(channel.channel_id, {}).copy()
                        decided_time = random.uniform(1, 2)
                        channel.rain_should_end = int(time.time() + decided_time)
                        channel.yet_to_spawn = 0
                        if channel.cat_rains > int(rainboost / 60) * 22:
                            await message.channel.send(f"# ‼️‼️ RAIN EXTENDED BY {int(rainboost / 60)} MINUTES ‼️‼️")
                            await message.channel.send(f"# ‼️‼️ RAIN EXTENDED BY {int(rainboost / 60)} MINUTES ‼️‼️")
                            await message.channel.send(f"# ‼️‼️ RAIN EXTENDED BY {int(rainboost / 60)} MINUTES ‼️‼️")
                            await announce_rain_remaining(message.channel.id, channel.cat_rains)
                        else:
                            await message.channel.send(f"# ‼️ PRISM BOOST STARTED {rainboost // 60}M RAIN ‼️")
                            config.cat_cought_rain[channel.channel_id] = {}
                            config.rain_starter[channel.channel_id] = message.author.id
                            if not server.legacy_catching and not was_raining:
                                # wait out the boosted catch's full late-catching window before the first rain cat spawns
                                decided_time = 6
                                channel.rain_should_end = int(time.time() + decided_time)
                                channel.yet_to_spawn = int(time.time() + decided_time + 10)
                            bot.loop.create_task(rain_recovery_loop(channel))

                boost_icon = get_aura_emoji(le_old_emoji, user.cat_auras)
                prism_icon = get_emoji("prism")
                if double_boost:
                    suffix_string += f"\n{prism_icon}{prism_icon} {boost_applied_prism} boosted this catch twice from a {boost_icon} {le_old_emoji} cat!"
                elif overflow:
                    suffix_string += f"\n{prism_icon} {boost_applied_prism} tried to boost this catch, but failed!"
                else:
                    suffix_string += f"\n{prism_icon} {boost_applied_prism} boosted this catch from a {boost_icon} {le_old_emoji} cat!"

                if rainboost:
                    suffix_string += f" A {rainboost // 60}m rain will start!"

            icon = get_aura_emoji(le_emoji, user.cat_auras)

            if channel.channel_id in config.cat_cought_rain:
                if le_emoji not in config.cat_cought_rain[channel.channel_id]:
                    config.cat_cought_rain[channel.channel_id][le_emoji] = []
                for _ in range(silly_amount):
                    config.cat_cought_rain[channel.channel_id][le_emoji].append(f"<@{user.user_id}>")
                for i in packs_gained:
                    if i not in config.cat_cought_rain[channel.channel_id]:
                        config.cat_cought_rain[channel.channel_id][i] = []
                    config.cat_cought_rain[channel.channel_id][i].append(f"<@{user.user_id}>")

            if random.randint(0, 7) == 0:
                # shill rains
                suffix_string += f"\n☔ get tons of cats and have fun: {get_command_mention('rain')}"
            if random.randint(1, 20) == 1:
                # diplay a hint/fun fact
                suffix_string += "\n💡 " + random.choice(data.hints)

            # sparkles
            sparkle_roll = random.random()
            sparkle_fired = False
            for sparkle in data.sparkle_messages:
                if sparkle_roll < sparkle["odds"]:
                    suffix_string += f"\n{get_emoji(sparkle['emoji'])} This message appears on {sparkle['percent']} of catches{sparkle['punct']}"
                    sparkle_fired = True
                    break

            if channel.cought:
                # custom spawn message
                coughstring = channel.cought
            elif le_emoji in data.custom_cough_strings:
                # custom type message
                coughstring = data.custom_cough_strings[le_emoji]
            else:
                # default
                coughstring = "{username} cought {emoji} {type} cat!!!!1!\nYou now have {count} {cats} of dat type!!!\nthis fella was cought in {time}!!!!"

            button = None

            async def dark_market_cutscene(interaction: discord.Interaction) -> None:
                nonlocal message
                if interaction.user != message.author:
                    await interaction.response.send_message(
                        "the shadow you saw runs away. perhaps you need to be the one to catch the cat.",
                        ephemeral=True,
                    )
                    return
                if user.dark_market_active:
                    await interaction.response.send_message("the shadowy figure is nowhere to be found.", ephemeral=True)
                    return
                user.dark_market_active = True
                await user.save()
                await interaction.response.send_message("is someone watching after you?", ephemeral=True)

                for phrase in data.dark_market_followups:
                    await asyncio.sleep(5)
                    await interaction.followup.send(phrase, ephemeral=True)

                await achemb(interaction, "dark_market", "followup")

            if random.randint(0, 10) == 0 and user.total_catches > 50 and not user.dark_market_active:
                button = Button(label="You see a shadow...", style=ButtonStyle.red)
                button.callback = dark_market_cutscene
            elif config.WEBHOOK_VERIFY and vote_time_user.vote_time_topgg + 43200 < time.time():
                button = Button(
                    emoji=get_emoji("topgg"),
                    label=random.choice(data.vote_button_texts),
                    url="https://top.gg/bot/966695034340663367/vote",
                )
            elif random.randint(0, 20) == 0:
                button = Button(label="Join our Discord!", url="https://discord.gg/staring")
            elif random.randint(0, 500) == 0:
                button = Button(label="John Discord 🤠", url="https://discord.gg/staring")
            elif random.randint(0, 50000) == 0:
                button = Button(
                    label="DAVE DISCORD 😀💀⚠️🥺",
                    url="https://discord.gg/staring",
                )
            elif random.randint(0, 5000000) == 0:
                button = Button(
                    label="JOHN AND DAVE HAD A SON 💀🤠😀⚠️🥺",
                    url="https://discord.gg/staring",
                )

            if vote_time_user.tutorial_state < 10 and vote_time_user.tutorial_state not in [0, 2]:
                suffix_string += f"\n👋 Check out the {get_command_mention('tutorial')} (includes a free gift!)"

            user[f"cat_{le_emoji}"] += silly_amount
            new_count = user[f"cat_{le_emoji}"]

            async def delete_cat() -> None:
                try:
                    cat_spawn = send_target.get_partial_message(cat_temp)
                    await cat_spawn.delete()
                except Exception:
                    pass

            is_rain_catch = cat_rain_end or channel.cat_rains > 0
            belated_entry["is_rain"] = is_rain_catch
            # a catch boosted into starting a rain still gets the full late-catching window
            belated_is_rain = is_rain_catch and was_raining
            belated_entry["late_rain"] = belated_is_rain

            async def send_confirm() -> discord.Message | None:
                nonlocal suffix_string
                try:
                    assert le_emoji is not None

                    suffix_string = suffix_string.rstrip().replace("\n", "\n-# ")

                    catch_text = (
                        coughstring.replace("{username}", message.author.name.replace("_", "\\_"))
                        .replace("{emoji}", str(icon))
                        .replace("{type}", le_emoji)
                        .replace("{count}", f"{new_count:,}")
                        .replace("{cats}", plural("cat", new_count))
                        .replace("{time}", caught_time[:-1])
                        + suffix_string
                    )

                    if is_rain_catch:
                        cat_spawn = send_target.get_partial_message(cat_temp)
                        view = LayoutView(timeout=1 if not button or button.url else VIEW_TIMEOUT)
                        view.add_item(TextDisplay(catch_text))
                        if button:
                            view.add_item(ActionRow(button))
                        try:
                            _ = await asyncio.wait_for(temp_message_queue[cat_temp].get(), timeout=0.5)
                        except TimeoutError:
                            pass
                        result = await cat_spawn.edit(view=view, allowed_mentions=discord.AllowedMentions.none())
                        return result

                    if button:
                        view = View(timeout=1 if button.url else VIEW_TIMEOUT)
                        view.add_item(button)
                        result = await send_target.send(catch_text, view=view)
                    else:
                        result = await send_target.send(catch_text)
                    return result

                except Exception:
                    pass

            user.total_catches += 1
            user.last_catch = int(time.time())
            user.last_catch_channel = message.channel.id
            if do_time:
                user.total_catch_time += int(time_caught)

            # handle fastest and slowest catches
            if do_time and time_caught < user.time:
                user.time = time_caught
            if do_time and time_caught > user.timeslow:
                user.timeslow = time_caught

            if channel.cat_rains > 0:
                user.rain_participations += 1

            await user.save()

            if server.legacy_catching:
                await asyncio.gather(delete_cat(), send_confirm())
            else:
                result = await send_confirm()
                bot.loop.create_task(
                    belated_window_task(
                        send_target.get_partial_message(cat_temp),
                        1 if belated_is_rain else 5,
                        bonus_chance,
                        result,
                        is_rain=is_rain_catch,
                        entry=belated_entry,
                    )
                )

            log_stats("precatch", {"amount": "1", "cattype": channel.cattype})
            log_stats("postcatch", {"amount": str(silly_amount), "cattype": le_emoji})

            if sparkle_fired and not user.lucky:
                await achemb(message, "lucky", "send")
            if message.content == "CAT" and not user.loud_cat:
                await achemb(message, "loud_cat", "send")
            if bot.user in message.mentions and message.reference and message.reference.message_id == cat_temp and not user.ping_reply:
                await achemb(message, "ping_reply", "send")
            if channel.cat_rains > 0 and not user.cat_rain:
                await achemb(message, "cat_rain", "send")

            if not user.first:
                await achemb(message, "first", "send")

            if user.time <= 5 and not user.fast_catcher:
                await achemb(message, "fast_catcher", "send")

            if user.timeslow >= 3600 and not user.slow_catcher:
                await achemb(message, "slow_catcher", "send")

            if time_caught in [3.14, 31.41, 31.42, 194.15, 194.16, 1901.59, 11655.92, 11655.93] and not user.pie:
                await achemb(message, "pie", "send")

            if time_caught > 0 and time_caught == int(time_caught) and not user.perfection:
                await achemb(message, "perfection", "send")

            if did_boost and not user.boosted:
                await achemb(message, "boosted", "send")

            if "undefined" not in caught_time and time_caught > 0 and not user.all_the_same:
                raw_digits = "".join(char for char in caught_time[:-1] if char.isdigit())
                if len(set(raw_digits)) == 1:
                    await achemb(message, "all_the_same", "send")

            if suffix_string.count("\n") >= 4 and not user.certified_yapper:
                await achemb(message, "certified_yapper", "send")

            # handle battlepass
            await refresh_quests(user)
            quests = await build_catch_quests(user, channel.cattype, time_caught, did_boost)

            # handle catnip bounties
            await bounty(message, user, channel.cattype)

            # handle quests
            await multi_progress(message, user, quests, False)

            if vote_time_user.tutorial_state == 0:
                text = f"👋 Welcome to Cat Bot! Check out the {get_command_mention('tutorial')} to get started (includes a free gift!)"
                try:
                    await message.reply(text, allowed_mentions=discord.AllowedMentions(users=True))
                except Exception:
                    await message.channel.send(f"{message.author.mention} {text}", allowed_mentions=discord.AllowedMentions(users=True))
                vote_time_user.tutorial_state = 1
                await vote_time_user.save()
            elif vote_time_user.tutorial_state == 2:
                text = f"✅ Run {get_command_mention('tutorial')} to continue"
                try:
                    await message.reply(text, allowed_mentions=discord.AllowedMentions(users=True))
                except Exception:
                    await message.channel.send(f"{message.author.mention} {text}", allowed_mentions=discord.AllowedMentions(users=True))
                vote_time_user.tutorial_state = 3
                await vote_time_user.save()
        finally:
            if cat_rain_end:
                await channel.save()
                bot.loop.create_task(rain_end(message, channel, force_rain_summary))
            if decided_time:
                # shift decided_time to reduce load
                if decided_time > 10:
                    # ignore cat rains
                    start_time = channel.yet_to_spawn
                    shifts = [0] + [x for n in range(1, 11) for x in (n, -n)]
                    for shift in shifts:
                        c = await Channel.count("yet_to_spawn = $1", start_time + shift)
                        if c < 5:
                            channel.yet_to_spawn = start_time + shift
                            decided_time += shift
                            break

                await channel.save()

                if random.randint(1, 20) == 7:
                    bot.loop.create_task(refresh_auras(message, channel.cattype))

                await asyncio.sleep(decided_time)
                temp_catches_storage.discard(pls_remove_me_later_k_thanks)
                await spawn_cat(message.channel.id)
            else:
                await channel.save()
                temp_catches_storage.discard(pls_remove_me_later_k_thanks)


# this is all the code which is ran on every message sent
# a lot of it is for easter eggs or achievements
async def on_message(message: discord.Message) -> None:
    global last_loop_time
    text = message.content
    if not bot.user or message.author.id == bot.user.id:
        return

    if time.time() > last_loop_time + 60:
        last_loop_time = time.time()
        bot.loop.create_task(background_loop())

    if isinstance(message.channel, discord.DMChannel):
        if message.author.bot:
            return
        try:
            user = await User.get_or_create(user_id=message.author.id)
            if text.startswith("disable"):
                # disable reminders
                try:
                    where = text.split(" ")[1]
                    user = await Profile.get_or_create(guild_id=int(where), user_id=message.author.id)
                    user.reminders_enabled = False
                    await user.save()
                    await message.reply("reminders disabled")
                except Exception:
                    await message.reply("failed. check if your guild id is correct")
                    return
            elif "discord.gg" in text or "invite" in text:
                view = View(timeout=1)
                view.add_item(Button(label="Invite", url=discord.utils.oauth_url(bot.user.id, scopes=None)))
                await message.reply("Click the button below to invite Cat Bot to your server!", view=view)
            elif text == "lol_i_have_dmed_the_cat_bot_and_got_an_ach":
                await message.reply('which part of "send in server" was unclear?')
            elif user.dms < 15:
                await message.reply("good job on dming me! please send `lol_i_have_dmed_the_cat_bot_and_got_an_ach` back in your server to finish the ach!")
                user.dms += 1
                await user.save()
            else:
                await message.reply(random.choice(fanhalo_list))
        except Exception:
            pass
        return

    if not isinstance(message.channel, GuildMessageable):
        return

    guild_id = get_guild_id(message)
    server: Server | None = None

    # here are some automation hooks for giving out purchases and similiar
    if config.RAIN_CHANNEL_ID and message.channel.id == config.RAIN_CHANNEL_ID and text.lower().startswith("cat!rain"):
        arguements = text.split(" ")
        user = await User.get_or_create(user_id=int(arguements[1]))
        rain_duration = arguements[2]
        if not user.rain_minutes:
            user.rain_minutes = 0

        user.rain_minutes += int(rain_duration)
        user.rain_minutes_bought += int(rain_duration)
        user.premium = True
        await user.save()

        await _get_pool().execute("REFRESH MATERIALIZED VIEW CONCURRENTLY user_sums_mv;")

        # try to dm the user the thanks msg
        try:
            person = await fetch_dm_channel(user)
            await person.send(
                f"""**You have recieved {rain_duration} minutes of Cat Rain!** ☔

Thanks for your support!
You can start a rain with `/rain`. By buying you also get access to `/supporter` commands as well as a role in [our Discord server](<https://discord.gg/staring>)!

Enjoy your goods!"""
            )
        except Exception:
            pass

        return

    if message.author.bot or message.webhook_id is not None:
        return

    react_count = 0

    async def ensure_server() -> Server:
        nonlocal server
        if not server:
            server = await Server.get_or_create(server_id=guild_id)
        return server

    async def react(emoji_name: str) -> None:
        nonlocal react_count
        assert isinstance(message.channel, GuildMessageable)
        srv = await ensure_server()
        if await check_channel_setupped(srv, message.channel):
            await message.add_reaction(get_emoji(emoji_name))
        react_count += 1
        reactions_ratelimit[guild_id] = reactions_ratelimit.get(guild_id, 0) + 1
        log_stats("reaction", {"reaction": emoji_name})

    # :staring_cat: reaction on some system messages
    if reactions_ratelimit.get(guild_id, 0) < 30 and message.type in [
        discord.MessageType.channel_follow_add,
        discord.MessageType.recipient_remove,
        discord.MessageType.guild_discovery_disqualified,
        discord.MessageType.guild_discovery_grace_period_initial_warning,
        discord.MessageType.guild_discovery_grace_period_final_warning,
        discord.MessageType.role_subscription_purchase,
        discord.MessageType.stage_end,
        discord.MessageType.guild_incident_report_false_alarm,
        discord.MessageType.purchase_notification,
    ]:
        await react("staring_cat")
        return
    elif message.type not in [discord.MessageType.default, discord.MessageType.reply]:
        return

    # :staring_cat: reaction on "bullshit"
    if " " not in text and len(text) > 7 and text.isalnum():
        s = text.lower()
        total_vow = 0
        total_illegal = 0
        for i in "aeuio":
            total_vow += s.count(i)
        for j in data.illegal:
            if j in s:
                total_illegal += 1
        vow_perc = total_vow / len(text)
        if (vow_perc >= 0.82) or total_illegal >= 2:
            try:
                if reactions_ratelimit.get(guild_id, 0) < 30:
                    await react("staring_cat")
            except Exception:
                pass

    for match_text, achievement_name in data.achs.items():
        if match_text == text.lower():
            await achemb(message, achievement_name, "reply")

    if text == "cat!n4lltvuCOKe2iuDCmc6JsU7Jmg4vmFBj8G8l5xvoDHmCoIJMcxkeXZObR6HbIV6":
        await achemb(message, "dataminer", "reply")

    if unidecode.unidecode(text).lower().strip() in data.cat_translations:
        await achemb(message, "multilingual", "reply")

    if str(bot.user.id) in message.content:
        await achemb(message, "who_ping", "reply")

    for reaction_prompt, reaction_name in data.reactions.items():
        if reaction_prompt in text.lower() and reactions_ratelimit.get(guild_id, 0) < 30:
            try:
                await react(reaction_name)
            except Exception:
                pass

    responses = {
        "cellua good": generate_ip(),
        "https://tenor.com/view/this-cat-i-have-hired-this-cat-to-stare-at-you-hired-cat-cat-stare-gif-26392360": "https://tenor.com/view/cat-staring-cat-gif-16983064494644320763",
    }
    for response_prompt, response_reply in responses.items():
        if response_prompt in text.lower():
            server = await ensure_server()
            if server.do_responses and await check_channel_setupped(server, message.channel):
                try:
                    await message.reply(response_reply)
                except Exception:
                    pass
                log_stats("response", {"type": response_reply})

    try:
        if message.author in message.mentions and message.type != discord.MessageType.poll_result and reactions_ratelimit.get(guild_id, 0) < 30:
            await react("staring_cat")
    except Exception:
        pass

    if react_count >= 3:
        await achemb(message, "silly", "reply")

    if (":place_of_worship:" in text or "🛐" in text) and (":cat:" in text or ":staring_cat:" in text or "🐱" in text):
        await achemb(message, "worship", "reply")

    if text.lower() in ["testing testing 1 2 3", "cat!ach"]:
        server = await ensure_server()
        if server.do_responses and await check_channel_setupped(server, message.channel):
            try:
                await message.reply("test success")
            except Exception:
                # test failure
                pass
            log_stats("response", {"type": "test success"})
        await achemb(message, "test_ach", "reply")

    if text.lower() == "please do not the cat":
        user = await Profile.get_or_create(guild_id=guild_id, user_id=message.author.id)
        user.cat_Fine -= 1
        await user.save()
        server = await ensure_server()
        if server.do_responses and await check_channel_setupped(server, message.channel):
            try:
                personname = message.author.name.replace("_", "\\_")
                await message.reply(f"ok then\n{personname} lost 1 fine cat!!!1!\nYou now have {user.cat_Fine:,} {plural('cat', user.cat_Fine)} of dat type!")
            except Exception:
                pass
            log_stats("response", {"type": "please do not the cat"})
        await achemb(message, "pleasedonotthecat", "reply")

    if text.lower() == "please do the cat":
        server = await ensure_server()
        if server.do_responses and await check_channel_setupped(server, message.channel):
            thing = discord.File("assets/images/socialcredit.png")
            try:
                await message.reply(file=thing)
            except Exception:
                pass
            log_stats("response", {"type": "please do the cat"})
        await achemb(message, "pleasedothecat", "reply")

    if text.lower() in ("car", "cart") and not await is_rain_active(message.channel.id):
        vehicle = text.lower()
        server = await ensure_server()
        if server.do_responses and await check_channel_setupped(server, message.channel):
            view = LayoutView(timeout=1)
            file = f"{config.GIT_REPO_LINK}/assets/images/{vehicle}.png"
            view.add_item(Container(f"## {vehicle}!", discord.ui.MediaGallery(discord.MediaGalleryItem(file))))
            try:
                await message.reply(view=view)
            except Exception:
                pass
            log_stats("response", {"type": vehicle})
        if vehicle == "car":
            await achemb(message, "car", "reply")

    try:
        if (
            any(word in text.lower() for word in ["sus", "amog", "among", "impost", "report"])
            and (channel := await Channel.get_or_none(channel_id=message.channel.id))
            and channel.cattype == "Sus"
        ):
            await achemb(message, "sussy", "reply")
    except Exception:
        pass

    # this is run whether someone says "cat" (very complex)
    if text.lower() == "cat":
        await catch_cat(message)

    # owner commands are real prefix commands now
    # (see the "owner commands" section near the end of the file, after the admin commands)
    if message.author.id == OWNER_ID:
        await bot.process_commands(message)


# the message when cat gets added to a new server
async def on_guild_join(guild: discord.Guild, user: discord.User) -> None:
    def verify(ch: discord.abc.GuildChannel | None) -> bool:
        return bool(ch) and isinstance(ch, discord.TextChannel) and ch.permissions_for(me).send_messages

    def find(patt: str, channels: list[discord.abc.GuildChannel]) -> discord.abc.GuildChannel | None:
        for i in channels:
            if patt in i.name:
                return i

    if not guild.self_role:
        source = "unknown"
    elif guild.self_role.permissions.use_external_emojis:
        source = "external"
    else:
        source = "discord"

    log_stats("guild_join", {"source": source})

    # first to try a good channel, then whenever we cat atleast chat
    found = False
    ch = None
    names = ["cat", "bot", "command", "welcome", "general"]

    assert bot.user is not None
    bot_id = bot.user.id

    async def fetch_join_context():
        for attempt in range(3):
            try:
                return await guild.fetch_member(bot_id), await guild.fetch_channels()
            except discord.NotFound as e:
                if e.code != 10004:
                    raise
                if attempt == 2:
                    return None
                await asyncio.sleep(1)
        return None

    loaded = await fetch_join_context()
    if loaded is None:
        return
    me, channels = loaded
    for name in names:
        ch = find(name, list(channels))
        if verify(ch):
            found = True
            break

    if not found:
        for ch in channels:
            if verify(ch):
                found = True
                break

    # you are free to change/remove this, its just a note for general user letting them know
    unofficial_note = "**NOTE: This is an unofficial Cat Bot instance.**\n\n"
    if not bot.user or bot.user.id == 966695034340663367:
        unofficial_note = ""

    msg = f"""{unofficial_note}
Thanks for adding me!
Use `/mod setup` to start (creating a new channel just for Cat Bot is recommended)!
Join the support server here: https://discord.gg/staring
Have a nice day :)"""

    try:
        if found:
            assert ch is not None
            assert isinstance(ch, discord.TextChannel)
            await ch.send(msg)
            log_stats("welcome_message")
    except Exception:
        pass

    try:
        if user:
            await user.send(msg)
            log_stats("welcome_dm")
    except Exception:
        pass

    server = await Server.get_or_create(server_id=guild.id)
    server.name = guild.name

    try:
        # set the bot display name style
        await bot.http.request(
            discord.http.Route("PATCH", f"/guilds/{guild.id}/members/@me"),
            json={"display_name_font_id": 3, "display_name_effect_id": 5, "display_name_colors": [16738816]},
        )
        server.name_style_set = True
    except Exception:
        pass

    await server.save()


# 0 - not started
# 1 - seen cta message on catch, /tutorial required
# 2 - seen first tutorial page, catch required
# 3 - catch done, /tutorial refresh required
# 4 - second tutorial page shown, /inventory required
# 5 - /inventory done, third tutorial page shown, /leaderboards required
# 6 - /leaderboards done, fourth tutorial page shown, /achievements required
# 7 - /achievements done, fifth tutorial page shown, /battlepass required
# 8 - /battlepass done, sixth tutorial page shown, pack open required
# 9 - pack open done, seventh page shown, rain given, /hub required
# 10 - last page shown
# 11 - tutorial complete
async def get_tutorial_view(user_id: int) -> LayoutView:
    user = await User.get_or_create(user_id=user_id)
    if user.tutorial_state == 0:
        user.tutorial_state = 1

    view = LayoutView(timeout=VIEW_TIMEOUT)
    match user.tutorial_state:
        case 1 | 2:
            user.tutorial_state = 2
            container = Container(
                f"## Welcome to {get_emoji('staring_cat')} Cat Bot!",
                (
                    "🐈 The main goal of the bot is to __catch cats__. You can do that by waiting for one to appear - it will look like on the image below "
                    "(there is usually one every couple of minutes), then simply saying `cat` in the chat. Be quick - after the first person catches the cat, "
                    "only the first *3 people* within *5 seconds* also get it."
                ),
                "**Go try it!**",
                discord.ui.MediaGallery(
                    discord.MediaGalleryItem("https://cdn.discordapp.com/attachments/967080927937323138/1509316534462578838/tutorial1.png")
                ),
                "===",
                f"-# Progress: {get_emoji('staring_square') * user.tutorial_state}{'⬛' * (10 - user.tutorial_state)} {get_emoji('2rain')}",
            )
            view.add_item(container)
        case 3 | 4:
            user.tutorial_state = 4
            container = Container(
                f"Well done! To see the cat you just caught, run {get_command_mention('inventory')}!",
                "===",
                f"-# Progress: {get_emoji('staring_square') * user.tutorial_state}{'⬛' * (10 - user.tutorial_state)} {get_emoji('2rain')}",
            )
            view.add_item(container)
        case 5:
            container = Container(
                (
                    "This is your inventory. It's the place you can see your cat collection and some basic stats. "
                    "You can also see anyone else's inventory by using `/inventory @username`."
                ),
                f"Lets run {get_command_mention('leaderboards')} to see the best cat catchers in your server!",
                discord.ui.MediaGallery(
                    discord.MediaGalleryItem("https://cdn.discordapp.com/attachments/967080927937323138/1509316535108243608/tutorial2.png")
                ),
                "===",
                f"-# Progress: {get_emoji('staring_square') * user.tutorial_state}{'⬛' * (10 - user.tutorial_state)} {get_emoji('2rain')}",
            )
            view.add_item(container)
        case 6:
            container = Container(
                "Nice! Interacting with others is a big part of Cat Bot - don't be afraid to `/trade` with them or ask for advice!",
                f"Speaking about important things, let's check out {get_command_mention('achievements')}!",
                "===",
                f"-# Progress: {get_emoji('staring_square') * user.tutorial_state}{'⬛' * (10 - user.tutorial_state)} {get_emoji('2rain')}",
            )
            view.add_item(container)
        case 7:
            container = Container(
                (
                    f"Cat Bot has *a bunch* of {get_emoji('ach')} achievements, from very simple ones to {get_emoji('demonic_ach')} "
                    "__ones which take months to complete__. If you ever feel unsure what to do, try completing some! "
                    "You will also be able to discover a bunch of Cat Bot this way."
                ),
                f"Okay, the last important thing - run {get_command_mention('battlepass')}.",
                "===",
                f"-# Progress: {get_emoji('staring_square') * user.tutorial_state}{'⬛' * (10 - user.tutorial_state)} {get_emoji('2rain')}",
            )
            view.add_item(container)
        case 8:
            container = Container(
                "⬆️ Cat Bot's Battlepass *(or Cattlepass)* is the main non-catching way of getting cats.",
                (
                    f"There are 3 quests which give you XP, and every couple hundred XP you will get some {get_emoji('goldpack')} __Packs__, "
                    f"which you can open via {get_command_mention('packs')} to get some cats! Quests refresh 12 hours after completing them."
                ),
                "**Try completing some quests and opening a pack!**",
                "===",
                f"-# Progress: {get_emoji('staring_square') * user.tutorial_state}{'⬛' * (10 - user.tutorial_state)} {get_emoji('2rain')}",
            )
            view.add_item(container)
        case 9:
            if not user.claimed_free_rain:
                user.claimed_free_rain = True
                user.rain_minutes += 2
            user.tutorial_state = 10
            container = Container(
                "Nice! One last thing - catching gets __a lot more fun__ if you use the various *power-ups* inside Cat Bot!",
                (
                    f"These include {get_emoji('prism')} {get_command_mention('prism')}s, {get_emoji('catnip')} {get_command_mention('catnip')}, "
                    f"💫 blessings, and ☔ {get_command_mention('rain')}."
                ),
                f"Speaking of the latter, for completing the tutorial you get **+2 free ☔ Rain Minutes**! You can use them via {get_command_mention('rain')}.",
                "===",
                '-# ✅ Tutorial Complete! Go catch cats, do some achievements like saying "i read help", or discover the power-ups! Have fun!',
            )
            view.add_item(container)
        case 10 | 11:
            button = Button(label="Restart Tutorial")
            button.callback = restart_tutorial
            view.add_item(
                TextDisplay(
                    '✅ Tutorial Complete! Go catch cats, do some achievements like saying "i read help", or discover the power-ups! Have fun!',
                )
            )
            view.add_item(ActionRow(button))
    log_stats("tutorial_state_update", {"state": str(user.tutorial_state)})
    await user.save()
    return view


async def restart_tutorial(interaction: discord.Interaction) -> None:
    user = await User.get_or_create(user_id=interaction.user.id)
    user.tutorial_state = 1
    user.claimed_free_rain = True
    await user.save()
    await interaction.response.edit_message(view=await get_tutorial_view(interaction.user.id))


@bot.tree.command(description="A guide to help you get started with Cat Bot!")
async def tutorial(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)
    await message.response.send_message(view=await get_tutorial_view(message.user.id), ephemeral=True)


@bot.tree.command(description="View Cat Bot info, credits, ping; wiki, invite, store, vote links")
async def info(message: discord.Interaction):
    assert message.guild is not None
    guild = message.guild

    async def gen_info_text() -> str:
        try:
            assert COMMIT != "unknown"
            proc = await asyncio.create_subprocess_exec(
                "git", "show", "-s", "--format=%ct", COMMIT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            stdout, _ = await proc.communicate()
            git_timestamp = int(stdout.decode("utf-8").strip())
        except Exception:
            git_timestamp = 0

        try:
            latency = round(bot.latency * 1000)
        except Exception:
            latency = "infinite"

        db_counts = {}
        for table in ["profile", "user", "channel", "prism", "server"]:
            res = await _get_pool().fetchval(f"SELECT reltuples::bigint FROM pg_class WHERE oid = 'public.{table}'::regclass;")
            db_counts[table] = res

        return f"""
OS: `{platform.system()} {platform.release()}`
Python: `{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}`, discord.py: `{discord.__version__}`
CPU: `{psutil.cpu_percent():.1f}%`, RAM: `{psutil.virtual_memory().percent:.1f}%`
Hard restart: <t:{int(config.HARD_RESTART_TIME)}:R>, soft restart: <t:{int(config.SOFT_RESTART_TIME)}:R> ({loop_count + 1:,} loops)
Commit: `{COMMIT[:7]}`, {f"<t:{int(git_timestamp)}:R>" if git_timestamp else "N/A"}
Ping: `{latency}ms`
Guild shard: `{guild.shard_id:,}`, cluster: `{int(guild.shard_id / len(bot.shards)) if config.CLUSTERING else "N/A"}`
Guilds: `{server_count}`, in cluster: `{format(len(bot.guilds), ",") if config.CLUSTERING else "N/A"}`
Profiles: `{db_counts["profile"]:,}`, Users: `{db_counts["user"]:,}`, Channels: `{db_counts["channel"]:,}`, Servers: `{db_counts["server"]:,}`
"""

    def make_tab_button(label: str, tab: str, current_tab: str) -> Button:
        async def switch_tab(interaction: discord.Interaction) -> None:
            if interaction.user.id != message.user.id:
                await do_funny(interaction)
                return
            await interaction.response.edit_message(view=await gen_view(tab))

        is_current = tab == current_tab
        button = Button(label=label, style=ButtonStyle.blurple if is_current else ButtonStyle.gray)
        button.callback = switch_tab
        return button

    async def gen_view(tab: str) -> LayoutView:
        assert bot.user is not None
        if tab == "credits":
            content = gen_credits or "credits not yet ready! this is a very rare error, congrats."
        else:
            content = await gen_info_text()

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(
            Container(
                "## Cat Bot",
                ActionRow(make_tab_button("Info", "info", tab), make_tab_button("Credits", "credits", tab)),
                "===",
                content,
            )
        )
        view.add_item(
            ActionRow(
                Button(label="Invite", emoji="➕", url=discord.utils.oauth_url(bot.user.id, scopes=None)),
                Button(label="Vote", emoji=get_emoji("topgg"), url="https://top.gg/bot/966695034340663367/vote"),
                Button(label="Store", emoji="🛒", url="https://catbot.shop"),
                Button(label="Wiki", emoji="📚", url="https://catbot.wiki"),
            )
        )
        return view

    await message.response.send_message(view=await gen_view("info"))


@bot.tree.command(description="Read The Cat Bot Times™️")
async def news(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)
    user = await User.get_or_create(user_id=message.user.id)
    buttons = []
    current_state = user.news_state.strip()

    async def send_news(interaction: discord.Interaction) -> None:
        if not interaction.custom_id or interaction.user != message.user:
            await do_funny(interaction)
            return

        news_id = int(interaction.custom_id)

        async def go_back(interaction: discord.Interaction) -> None:
            if interaction.user != message.user:
                await do_funny(interaction)
                return
            await regen_buttons()
            await interaction.response.edit_message(view=await generate_page(current_page))

        current_state = user.news_state.strip()
        if current_state[news_id] not in "123456789":
            user.news_state = current_state[:news_id] + "1" + current_state[news_id + 1 :]
            await user.save()

        view = LayoutView(timeout=VIEW_TIMEOUT)
        back_button = Button(emoji="⬅️", label="Back")
        back_button.callback = go_back
        back_row = ActionRow(back_button)

        log_stats("news", {"id": str(news_id)})

        match news_id:
            case 0:
                embed = Container(
                    "## 📜 Cat Bot Survey (ended)",
                    """Hello and welcome to The Cat Bot Times:tm:! I kind of want to learn more about your time with Cat Bot because I barely know about it lmao

This should only take a couple of minutes.
Good high-quality responses will win FREE cat rain prizes.

Survey is closed!""",
                    "-# <t:1731168230>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 1:
                embed = Container(
                    "## ✨ New Cat Rains perks!",
                    """Hey there! Buying Cat Rains now gives you access to `/editprofile` command!
You can add an image, change profile color, and add an emoji next to your name. Additionally, you will now get a special role in our [discord server](https://discord.gg/staring).

Everyone who ever bought rains and all future buyers will get it.
Anyone who bought these abilities separately in the past (known as 'Cat Bot Supporter') have received 10 minutes of Rains as compensation.

This is a really cool perk and I hope you like it!""",
                    Button(label="Cat Bot Store", url="https://catbot.shop"),
                    "-# <t:1732377932>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 2:
                embed = Container(
                    "## ☃️ Cat Bot Christmas",
                    f"""⚡ **Cat Bot Wrapped 2024**
In 2024 Cat Bot got...
- 🖥️ *45777* new servers!
- 👋 *286607* new profiles!
- {get_emoji("staring_cat")} okay so funny story due to the new 2.1 billion per cattype limit i added a few months ago 4 with 832 zeros cats were deleted... oopsie... there are currently *64105220101255* cats among the entire bot rn though
- {get_emoji("cat_throphy")} *1518096* achievements get!
See last year's Wrapped [here](<https://discord.com/channels/966586000417619998/1021844042654417017/1188573593408385074>).

❓ **New Year Update**
Something is coming...""",  # noqa: E501
                    "-# <t:1734458962>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 3:
                embed = Container(
                    "## Cattlepass is getting an update!",
                    """### qhar?
- Huge stuff!
- Cattlepass will now reset every month
- You will have 3 quests, including voting
- They refresh 12 hours after completing
- Quest reward is XP which goes towards progressing
- There are 30 cattlepass levels with much better rewards (even Ultimate cats and Rain minutes!)
- Prism crafting/true ending no longer require cattlepass progress.
- More fun stuff to do each day and better rewards!

### oh no what if i hate grinding?
Don't worry, quests are very easy and to complete the cattlepass you will need to complete less than 3 easy quests a day.

### will you sell paid cattlepass? its joever
There are currently no plans to sell a paid cattlepass.""",
                    "-# <t:1735689601>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 4:
                embed = Container(
                    f"## {get_emoji('goldpack')} Packs!",
                    f"""you want more gambling? we heard you!
instead of predetermined cat rewards you now unlock Packs! packs have different rarities and have a 30% chance to upgrade a rarity when opening, then 30% for one more upgrade and so on. this means even the most common packs have a small chance to upgrade to the rarest one!
the rarities are - Wooden {get_emoji("woodenpack")}, Stone {get_emoji("stonepack")}, Bronze {get_emoji("bronzepack")}, Silver {get_emoji("silverpack")}, Gold {get_emoji("goldpack")}, Platinum {get_emoji("platinumpack")}, Diamond {get_emoji("diamondpack")} and Celestial {get_emoji("celestialpack")}!
the extra reward is now a stone pack instead of 5 random cats too!
*LETS GO GAMBLING*""",  # noqa: E501
                    "-# <t:1740787200>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 5:
                embed = Container(
                    "## Important Message from CEO of Cat Bot",
                    """(April Fools 2025)

Dear Cat Bot users,

I hope this message finds you well. I want to take a moment to address some recent developments within our organization that are crucial for our continued success.

Our latest update has had a significant impact on our financial resources, resulting in an unexpected budget shortfall. In light of this situation, we have made the difficult decision to implement advertising on our platform to help offset these costs. We believe this strategy will not only stabilize our finances but also create new opportunities for growth.

Additionally, in our efforts to manage expenses more effectively, we have replaced all cat emojis with just the "Fine Cat" branding. This change will help us save on copyright fees while maintaining an acceptable user experience.

We are committed to resolving these challenges and aim to have everything back on track by **April 2nd**. Thank you for your understanding and continued dedication during this time. Together, we will navigate these changes and emerge stronger.

Best regards,
[Your Name]""",  # noqa: E501
                    "-# <t:1743454803>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 6:
                embed = Container(
                    "## 🥳 Cat Bot Turns 3",
                    """april 21st is a special day for cat bot! on this day is its birthday, and in 2025 its turning three!
happy birthda~~
...
hold on...
im recieving some news cats are starting to get caught with puzzle pieces in their teeth!
the puzzle pieces say something about having to collect a million of them...
how interesting!

update: the puzzle piece event has concluded""",
                    "-# <t:1745242856>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 7:
                embed = Container(
                    "## 🎉 100,000 SERVERS WHAT",
                    """wow! cat bot has reached 100,000 servers! this beyond insane i never thought this would happen thanks everyone
giving away a whole bunch of rain as celebration!

1. cat stand giveaway (ENDED)
[join our discord server](<https://discord.gg/FBkXDxjqSz>) and click the first reaction under the latest newspost to join in!
there will be a total of 10 winners who will get 40 minutes each! giveaway ends july 5th.

2. art contest (ENDED)
again in our [discord server](<https://discord.gg/zrYstPe3W6>) a new channel has opened for art submissions!
top 5 people who get the most community votes will get 250, 150, 100, 50 and 50 rain minutes respectively!

3. cat bot event (ENDED)
starting june 30th, for the next 5 days you will get points randomly on every catch! if you manage to collect 1,000 points before the time runs out you will get 2 minutes of rain!!

4. sale (ENDED)
starting june 30th, [catbot.shop](<https://catbot.shop>) will have a sale for the next 5 days! if everything above wasnt enough rain for your fancy you can buy some more with a discount!

aaaaaaaaaaaaaaa""",  # noqa: E501
                    ActionRow(
                        Button(label="Join our Server", url="https://discord.gg/staring"),
                        Button(label="Cat Bot Store", url="https://catbot.shop"),
                    ),
                    "-# <t:1751252181>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 8:
                embed = Container(
                    "## Regarding recent instabilities",
                    """hello!

stuff has been kinda broken the past few days, and the past 24 hours in paricular.

it was mostly my fault, but i worked hard to fix everything and i think its mostly working now.

as a compensation i will give everyone who voted in the past 3 days 2 free gold packs! you can press the button below to claim them. (note you can only claim it in 1 server, choose wisely)

thanks for using cat bot!""",  # noqa: E501
                    Button(label="Expired!", disabled=True),
                    "-# <t:1752689941>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 9:
                # we hijack the cookie system to store the yippee count
                assert bot.user is not None
                cookie_user = await Profile.get_or_create(guild_id=9, user_id=bot.user.id)

                async def add_yippee(interaction: discord.Interaction) -> None:
                    nonlocal cookie_user
                    assert bot.user is not None
                    cookie_user = await Profile.get(["cookies"], guild_id=9, user_id=bot.user.id)
                    cookie_user.cookies += 1
                    await cookie_user.save()
                    await send_yippee(interaction)

                async def send_yippee(interaction: discord.Interaction) -> None:
                    view = LayoutView(timeout=VIEW_TIMEOUT)
                    btn = Button(label=f"yippee! ({cookie_user.cookies:,})", emoji=get_emoji("yippee"), style=ButtonStyle.primary)
                    btn.callback = add_yippee
                    embed = Container(
                        "## cat bot is now top 5 on top.gg",
                        "thanks for voting",
                        discord.ui.MediaGallery(discord.MediaGalleryItem("https://i.imgur.com/MSZF3ly.png")),
                        "also pls still [go vote](https://top.gg/bot/966695034340663367/vote) incase OwO will rebeat us!!",
                        "===",
                        btn,
                        "-# <t:1757794211>",
                    )
                    view.add_item(embed)
                    view.add_item(back_row)
                    await interaction.response.edit_message(view=view)

                await send_yippee(interaction)
            case 10:
                embed = Container(
                    "## 🏆 nominate cat bot for top.gg awards (outdated)",
                    "holy cat top.gg is doing annual awards now",
                    "you know [what to do](https://top.gg/bot/966695034340663367)...\nyou can also leave a review while you are there if you havent yet :3",
                    discord.ui.MediaGallery(discord.MediaGalleryItem("https://i.imgur.com/YgQ0flQ.png")),
                    Button(label="Vote for Cat Bot", url="https://nominations.top.gg/", emoji="🏆"),
                    "-# <t:1759513848>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 11:
                embed = Container(
                    f"## {get_emoji('catnip')} Welcome to the Cat Mafia",
                    f"""after the dog mafia got arrested, cats got inspired and started their own mafia!

- the dark market is being replaced by {get_emoji("catnip")} catnip
- the biggest update ever (probably)
- this is a new late-game complex mechanic with *leveling, bounties and perks*
- it can be accessed and managed via /catnip
- discover **10 new cats** - the members of the mafia who have tough challenges for you
- getting through all of it is a very tough challenge, **the hardest thing in cat bot**
- the old system is completely gone, all process you had in it will be reset

👉 okay now let me explain:
at each level you will have some bounties you have to complete within a time frame. if you complete the bounties and pay the price, you will be able to choose one of 3 different perks of random rarities {get_emoji("common")}{get_emoji("uncommon")}{get_emoji("rare")}{get_emoji("epic")}{get_emoji("legendary")}. the perks will stack while catnip is active! failing to complete the bounties will bring you one level down and you will lose your last perk. higher levels are harder but give you better perks!""",  # noqa: E501
                    "-# <t:1761325200>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 12:
                embed = Container(
                    "## ❤️ vote for cat bot in top.gg awards (outdated)",
                    'cat bot is finalist in "Labor of Love" category on top.gg awards!',
                    "make sure to [vote for it](https://nominations.top.gg/) and perhaps attend the awards ceremony on january 3rd",
                    discord.ui.MediaGallery(discord.MediaGalleryItem("https://i.imgur.com/7EW2I4P.png")),
                    Button(label="Vote for Cat Bot", url="https://nominations.top.gg/", emoji="🏆"),
                    "-# <t:1765747278>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 13:
                embed = Container(
                    f"## {get_emoji('christmaspack')} Cat Bot Christmas 2025 (event over)",
                    f"""Merry Christmas!

{get_emoji("christmaspack")} **Christmas Packs**
Christmas packs are a new pack type with a twist: when opening them the upgrade chances are 70% instead of 30%!
They start below Wooden with base value of 30. Their average value is ~225.
You can trade, gift, and open them as usual even after the event ends.
You will be able to collect them until <t:1767297600> using 2 methods:
- You get 1 when completing the Vote quest, or
- You get 1 for every 500 snowflakes you earn.

❄️ **Snowflakes**
You can get them by catching cats. The amount will be determined by the value of the catch (excluding all boosts), where 1 value = 1 ❄️.
This means catching an eGirl cat will give you 4 Christmas packs!

🎅 **Christmas Sale**
-20% sale starts now on the Cat Bot Store!
:point_right: **[catbot.shop](<https://catbot.shop>)**""",
                    ActionRow(
                        Button(label="Cat Bot Store", url="https://catbot.shop"),
                    ),
                    "-# <t:1766433600>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 14:
                embed = Container(
                    "## 💝 Valentine's Day!",
                    f"""💞 **Pick a Valentine** (event over)
Use `/valentine` to pick a valentine - your progress and rewards will be shared with them for the duration of the event.
You can't change this after you picked someone, so choose wisely!

{get_emoji("valentinepack")} **Valentine Packs**
Valentine packs are the new event pack type, with the upgrade chances being 70% instead of 30%!
Just like Christmas packs, they start below Wooden with base value of 30 and have average value of ~225.
You can trade, gift, and open them as usual even after the event ends.
You will be able to collect them until <t:1771437600> using 2 methods:
- You and your valentine both get 1 when either of you completes the Vote quest, and
- You and your valentine both get 1 for every 50 cats you collectively catch.

🥰 **Valentine's Sale** (over)
-20% sale starts now on the Cat Bot Store and will end on <t:1771437600>!
:point_right: **[catbot.shop](<https://catbot.shop>)**""",
                    ActionRow(
                        Button(label="Cat Bot Store", url="https://catbot.shop"),
                    ),
                    "-# <t:1771005600>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 15:
                embed = Container(
                    "## 📈 Welcome to the Stock Market",
                    """this was removed.""",
                    "-# <t:1772308800>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 16:
                embed = Container(
                    "## PackOrRain Event (ended)",
                    (
                        "everyone *who votes below* will earn a prize! the prize type will be **whatever option gets most votes**, "
                        "and the prize amount will be **how many millions of catches** everyone does until the event ends!"
                    ),
                    "-# the prize will be given to everyone who votes, even if their vote wasn't the winning option.",
                    "===",
                    "**Final Prize**: 2 ☔ Rain Minutes",
                    "**Event ended** <t:1773856800>",
                    "===",
                    "-# <t:1773424800>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 17:
                embed = Container(
                    f"## {get_emoji('insane')} cat bot has reached 200k servers!",
                    "wow big number!!",
                    "to celebrate im ~~doing a 200 rain minute giveaway~~ ended!! in our [discord server](https://discord.com/channels/966586000417619998/1021844042654417017/1492510874458394655)",
                    ActionRow(
                        Button(label="Join the server", url="https://discord.gg/staring"),
                    ),
                    "-# <t:1775913490>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 18:
                embed = Container(
                    f"## {get_emoji('b_gremlincat')} It's Cat Bot's 4th birthday!!",
                    Section(
                        f"### {get_emoji('b_gremlincat')} Baby cat becomes an adult 🥳 [ended]",
                        "Help decide Baby cat's new name via a poll in our [Discord server](https://discord.com/channels/966586000417619998/1021844042654417017)!",
                        Button(label="Vote!", url="https://discord.com/channels/966586000417619998/1021844042654417017"),
                    ),
                    f"### {get_emoji('birthdaypack')} Birthday Packs [ended]",
                    f"""For the next 5 days, you will get a {get_emoji("birthdaypack")} Birthday Pack for every {get_emoji("b_gremlincat")} Baby cat you catch!
Collect 10 of them to get ☔ **2 free Rain Minutes**!""",
                    Section(
                        "### 🎨 Birthday Art Contest [ended]",
                        "Join our Discord server to participate in the Birthday Art Contest! 3 winners will get ☔ **100 Rain Minutes** each.",
                        Button(label="Join the server", url="https://discord.gg/staring"),
                    ),
                    Section(
                        f"### {get_emoji('insane')} -50% off Sale [ended]",
                        "This is **much higher** than normal sale amounts!!",
                        Button(label="catbot.shop", emoji="☔", url="https://catbot.shop"),
                    ),
                    "-# <t:1776778856>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 19:
                view.add_item(
                    Container(
                        "## Cat Bot Plush [ended]",
                        "~~[Pre-order now for $2!](https://www.makeship.com/petitions/cat-bot-plush)~~",
                        "Everyone who pre-ordered will also get ☔ **60 Rain Minutes** and a badge! [Join our Discord](https://discord.gg/staring) to redeem.",
                        "===",
                        "-# <t:1777921200>",
                    )
                )
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 20:
                view.add_item(
                    Container(
                        "## 🎖️ Badges!",
                        "have you ever wanted to flex that *you were there* but had no proof? well now you can! here are the badges i retroactively added:",
                        f"""- {get_emoji("og_badge")} *OG Badge* - Interact with Cat Bot before it got verified (71 people)
- {get_emoji("cataine_badge")} *Cataine Badge* - Defeat the Dog Mafia prior to Oct 13 2025 (4200 people)
- {get_emoji("second_birthday_badge")} *Second Birthday Badge* - Join the Cat Bot Birthday Server on Apr 21 2024 (1708 people)
- {get_emoji("puzzle_badge")} *Puzzle Badge* - Collect at least 25 puzzle pieces during 2025 Birthday event (8893 people)
- {get_emoji("plush_badge")} *Plush Badge* - Pre-order the Cat Bot Plush ([join our Discord](https://discord.gg/staring) to redeem)""",
                        "we hit the petition goal! i will give everyone who pre-orders (or already did) ☔ **60 Rain Minutes** as well! so",
                        "-# june update will be hype, sry for all the shilling",
                        "===",
                        "-# <t:1778544574>",
                    )
                )
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 21:
                view.add_item(
                    Container(
                        "## 🐈 CATCHING UPDATE",
                        f"1. {get_emoji('pointlaugh')} late catching",
                        """now __the first 3 people to catch within 5 seconds__ of the original catcher will also get the cat, although **without any boosts**! "first-wins-all" was one of the most popular complaints on that one survey i did back in 2024.
here is a helpful table of what works and what doesnt when you are late:
- ✅ Progress of catnip bounties, cattlepass quests and /tutorial all trigger within 5s, even outside of 3 people limit
- ❌ Achievements; activations of catnip perks, prisms, blessings, etc (up to 3 late people will only get +1 unboosted cat)""",  # noqa: E501
                        "2. 🎁 bonus cats",
                        """there is a small chance (around 6.5% on average, *chance is higher for rarer cats*) that a cat is a __bonus cat__. such a cat will have *a minigame* after its caught, in which you can get **+3 more of it** if you succeed. only people who caught the cat can play this minigame (this includes the initial catcher + late catchers, so max of 4 people).
each of 22 cats has a unique minigame associated with it.
there is also a new catnip perk which makes these bonus cats more likely (only activates from initial catcher)""",  # noqa: E501
                        'both of the updates above can be rolled back via "Legacy Catching" toggle in /settings',
                        "3. ☔ rain",
                        """heres how these mechanics work during rain:
- the late catching window is reduced to 1 second
- bonus cats give +1 cat to everyone eligible instead of a minigame
- both are reflected in rain summaries
these changes were made to not slow down rains. like, i pinky promise they arent slower
unrelated, cat rains were also increased from ~21.818 to a nice round 22 cats per minute. this results in all rains having atleast +1 more cat, and then approx. +1 more for every 5 minute of length.""",  # noqa: E501
                        "===",
                        "-# <t:1782500400>",
                    )
                )
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)
            case 22:
                embed = Container(
                    "## 😻 250k/Cat Day Event",
                    "-# quarter million lets go! and happy international cat day!",
                    (
                        "A new catching event, ending <t:1786651200:R>! For every *unique cat type* you catch, you will get a pack! "
                        "The pack type will be determined by *how many catches everyone globally does*. See below for current event state!"
                    ),
                    f"*Final reward:* {get_emoji('silverpack')} Silver Pack",
                    "===",
                    "## 🔥 Cat Day Sale!",
                    "Also ending <t:1786651200:R>, there is a -20% sale over on [catbot.shop](https://catbot.shop)! Yippee!",
                    ActionRow(
                        Button(label="Cat Bot Shop", url="https://catbot.shop"),
                    ),
                    "-# <t:1786132800>",
                )
                view.add_item(embed)
                view.add_item(back_row)
                await interaction.response.edit_message(view=view)

    async def regen_buttons() -> None:
        nonlocal buttons
        await user.refresh_from_db()
        buttons = []
        active_buttons = []
        current_state = user.news_state.strip()
        for num, article in enumerate(data.news_list[::-1]):
            num = len(data.news_list) - num - 1
            try:
                have_read_this = current_state[num] != "0"
            except Exception:
                have_read_this = False
            button = Button(
                label=article["title"],
                emoji=get_emoji(article["emoji"]),
                custom_id=str(num),
                style=ButtonStyle.green if not have_read_this else ButtonStyle.gray,
            )
            button.callback = send_news
            if article["active"] and len(active_buttons) <= 3:
                active_buttons.append(button)
            else:
                buttons.append(button)
        active_buttons.extend(buttons)
        buttons = active_buttons.copy()

    await regen_buttons()

    if len(data.news_list) > len(current_state):
        user.news_state = current_state + "0" * (len(data.news_list) - len(current_state))
        await user.save()

    current_page = 0

    async def prev_page(interaction: discord.Interaction) -> None:
        nonlocal current_page
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return
        current_page -= 1
        await interaction.response.edit_message(view=await generate_page(current_page))

    async def next_page(interaction: discord.Interaction) -> None:
        nonlocal current_page
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return
        current_page += 1
        await interaction.response.edit_message(view=await generate_page(current_page))

    async def mark_all_as_read(interaction: discord.Interaction) -> None:
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return
        user.news_state = "1" * len(data.news_list)
        await user.save()
        await regen_buttons()
        await interaction.response.edit_message(view=await generate_page(current_page))

    async def generate_page(number: int) -> LayoutView:
        assert message.guild is not None
        view = LayoutView(timeout=VIEW_TIMEOUT)
        profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
        view.add_item(await nav_row(profile, "📰"))
        view.add_item(TextDisplay("Choose an article:"))

        # article buttons
        if current_page == 0:
            end = (number + 1) * 4
            row = None
        else:
            end = len(buttons)
            row = ActionRow()
        for num, button in enumerate(buttons[number * 4 : end]):
            if not row:
                view.add_item(ActionRow(button))
            else:
                if len(row.children) == 5:
                    view.add_item(row)
                    row = ActionRow()
                row.add_item(button)

        if row and len(row.children) > 0:
            view.add_item(row)

        last_row = ActionRow()

        # pages buttons
        if current_page != 0:
            button = Button(label="Back")
            button.callback = prev_page
            last_row.add_item(button)

        button = Button(label="Mark all as read")
        button.callback = mark_all_as_read
        last_row.add_item(button)

        if current_page == 0:
            button = Button(label="Archive")
            button.callback = next_page
            last_row.add_item(button)

        view.add_item(Separator())
        view.add_item(last_row)

        return view

    await send_or_edit(message, view=await generate_page(current_page))
    await achemb(message, "news", "followup")


@bot.tree.command(description="Read text as TikTok TTS woman")
@discord.app_commands.describe(text="The text to be read! (300 characters max)")
async def tiktok(message: discord.Interaction, text: str):
    # detect n-words
    for i in NONOWORDS:
        if i in text.lower():
            await message.response.send_message("Do not.", ephemeral=True)
            return

    if text == "bwomp":
        file = discord.File("assets/bwomp.mp3")
        await message.response.send_message(file=file)
        await achemb(message, "bwomp", "followup")
        return

    if len(text) > 300:
        await message.response.send_message("must be 300 characters or less", ephemeral=True)
        return

    await message.response.defer()

    try:
        async with (
            aiohttp.ClientSession() as session,
            session.post(
                "https://tiktok-tts.weilnet.workers.dev/api/generation",
                json={"text": text, "voice": "en_us_001"},
                headers={"User-Agent": "CatBot/1.0 https://github.com/milenakos/cat-bot"},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as response,
        ):
            stuff = await response.json()
            with io.BytesIO() as f:
                ba = "data:audio/mpeg;base64," + stuff["data"]
                f.write(base64.b64decode(ba))
                f.seek(0)
                await message.followup.send(file=discord.File(fp=f, filename="output.mp3"))
    except Exception:
        await message.followup.send("error. try removing non-english characters, or shortening the message")

    await achemb(message, "tiktoker", "followup")


@mod_group.command(description="Prevent someone from catching cats for a certain time period")
@discord.app_commands.describe(person="A person to timeout!", timeout="How many seconds? (0 to reset, -1 for infinity)")
async def preventcatch(message: discord.Interaction, person: discord.User, timeout: int):
    assert message.guild is not None
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=person.id)
    if person == bot.user:
        await message.response.send_message("i hate you")
        return
    if timeout == 0:
        timestamp = 0
        suffix = " can now catch cats again."
    elif timeout == -1:
        timestamp = 9223372036854775806  # :wyphsmall:
        suffix = " can't catch cats until the year 292277026596"
        # You finally wake up from your coma. It's the year 292,277,026,596.
        # After the events of the World War 239, 99% of the humanity was wiped.
        # Only a few people are preserved in cryogenic sleep.
        # The AIs are waking them up to let them know of a high likelihood of a catastrophic failure
        # caused by the 64 bit integer limit for unix timestamps.
        # You realize it is out of your control, and decide to spend your last moments in a fun way.
        # You open a completely random app using your brainchip - it lands on Discord.
        # Due to the technological breakthroughs of the 22nd century all computers can run without electricity,
        # and the internet connection can't break due to quantum entanglement, which means abandoned apps can work forever.
        # No one has touched this app in thousands of milleniums, and it was abandoned by the developers back in 2126.
        # You open a random server your account happens to be in.
        # "A Fine cat has appeared. Type "cat" to catch it!". You do as instructed.
        # The catch fails, but seconds later you get a notification that your /preventcatch expired.
        # All the memories come back. You break down crying.
        # "this fella was caught in 292277024570 years 69 days 21 hours 42 minutes 6.7 seconds"
        # This gotta be a record.
    else:
        timestamp = round(time.time()) + timeout
        suffix = f" can't catch cats until <t:{timestamp}:R>"
    user.timeout = timestamp
    await user.save()
    await message.response.send_message(person.name.replace("_", r"\_") + suffix)


@mod_group.command(description="Change Cat Bot avatar")
@discord.app_commands.describe(avatar="The avatar to use (leave empty to reset)")
async def changeavatar(message: discord.Interaction, avatar: discord.Attachment | None = None):
    if avatar and avatar.content_type not in ["image/png", "image/jpeg", "image/gif", "image/webp"]:
        await message.response.send_message("Invalid file type! Please upload a PNG, JPEG, GIF, or WebP image.", ephemeral=True)
        return

    if avatar:
        try:
            avatar_value = await avatar.read()
        except Exception:
            await message.response.send_message("your image is too weird", ephemeral=True)
            return
    else:
        avatar_value = None

    try:
        assert message.guild is not None
        await message.guild.me.edit(avatar=avatar_value)
        await message.response.send_message("Avatar changed successfully!")
    except Exception:
        await message.response.send_message("Failed to change avatar! Your image is too big or you are changing avatars too quickly.", ephemeral=True)
        return


@mod_group.command(description="Change the cat spawn/appear times")
@discord.app_commands.describe(
    minimum_time="In seconds, minimum possible time between spawns (leave both empty to reset)",
    maximum_time="In seconds, maximum possible time between spawns (leave both empty to reset)",
)
async def changetimings(
    message: discord.Interaction,
    minimum_time: int | None = None,
    maximum_time: int | None = None,
):
    assert isinstance(message.channel, GuildMessageable)
    if not (channel := await Channel.get_or_none(channel_id=message.channel.id)):
        await message.response.send_message("This channel isnt setupped. Please select a valid channel.", ephemeral=True)
        return

    if not minimum_time and not maximum_time:
        # reset
        channel.spawn_times_min = 60
        channel.spawn_times_max = 600
        await channel.save()
        await message.response.send_message("Success! This channel is now reset back to usual spawning intervals.")
    elif minimum_time and maximum_time:
        if minimum_time < 20:
            await message.response.send_message("Sorry, but minimum time must be above 20 seconds.", ephemeral=True)
            return
        if maximum_time < minimum_time:
            await message.response.send_message(
                "Sorry, but maximum time must not be less than minimum time.",
                ephemeral=True,
            )
            return

        async def confirm(interaction: discord.Interaction) -> None:
            if interaction.user != message.user:
                return await do_funny(interaction)
            await channel.refresh_from_db()
            channel.spawn_times_min = minimum_time
            channel.spawn_times_max = maximum_time
            await channel.save()

            await interaction.response.edit_message(
                content=f"Success! The spawn times are now {minimum_time} to {maximum_time} seconds. Note: the changes will only apply after the next spawn.",
                view=None,
            )

        button = Button(label="Confirm")
        button.callback = confirm
        view = View(timeout=VIEW_TIMEOUT)
        view.add_item(button)
        await message.response.send_message(
            "For optimal gameplay experience, it's recommended to not change the default spawn timings. Do you still wish to continue?", view=view
        )
    else:
        await message.response.send_message("Please input all times.", ephemeral=True)


@mod_group.command(description="Change the cat appear and cought message texts")
async def changemessage(message: discord.Interaction):
    assert isinstance(message.channel, GuildMessageable)
    if not (channel := await Channel.get_or_none(channel_id=message.channel.id)):
        await message.response.send_message("pls setup this channel first", ephemeral=True)
        return

    appear_default = channel.appear or '{emoji} {type} cat has appeared! Type "cat" to catch it!'
    cought_default = channel.cought or (
        "{username} cought {emoji} {type} cat!!!!1!\nYou now have {count} {cats} of dat type!!!\nthis fella was cought in {time}!!!!"
    )

    async def update_messages(interaction: discord.Interaction) -> None:
        appear_input = modal.find_item(1)
        cought_input = modal.find_item(2)
        assert isinstance(appear_input, TextInput)
        assert isinstance(cought_input, TextInput)

        await channel.refresh_from_db()
        if not channel:
            await interaction.response.send_message("this channel is not /mod setup-ed", ephemeral=True)
            return

        values = [
            ("Appear", appear_input.value, ["{emoji}", "{type}"]),
            ("Cought", cought_input.value, ["{emoji}", "{type}", "{username}", "{count}", "{time}"]),
        ]
        for name, input_value, placeholders in values:
            if input_value == "":
                continue
            for placeholder in placeholders:
                if placeholder not in input_value:
                    await interaction.response.send_message(
                        f"""nuh uh! {name.lower()} message is missing `{placeholder}`.
you must include the placeholders exactly like they are shown, the values will be replaced by cat bot when it uses them.""",
                        ephemeral=True,
                    )
                    return
                if input_value.count(placeholder) > 10:
                    await interaction.response.send_message(f"nuh uh! you are using too much of `{placeholder}`.", ephemeral=True)
                    return

            for forbidden_emoji in allowedemojis:
                if forbidden_emoji in input_value:
                    await interaction.response.send_message(f"nuh uh! you cant use `{forbidden_emoji}`. sorry!", ephemeral=True)
                    return

        channel.appear = appear_input.value
        channel.cought = cought_input.value
        await channel.save()

        icon = get_emoji("finecat")

        def preview(input_value: str) -> str:
            return (
                input_value.replace("{emoji}", str(icon))
                .replace("{type}", "Fine")
                .replace("{username}", "Cat Bot")
                .replace("{count}", "1")
                .replace("{cats}", plural("cat", 1))
                .replace("{time}", "69 years 420 days")
            )

        await interaction.response.send_message(
            "Appear message:\n"
            + (preview(appear_input.value) if appear_input.value else "Reset to defaults.")
            + "\n\nCatch message:\n"
            + (preview(cought_input.value) if cought_input.value else "Reset to defaults.")
        )

    modal = Modal(title="Change Cat Messages", timeout=VIEW_TIMEOUT)
    modal.add_item(
        TextDisplay(
            """You must include all `{}` placeholders in your message exactly as they are.
To mention a user or role, run `/getid` on it.
Leave blank to reset."""
        )
    )
    modal.add_item(
        TextInput(
            min_length=0,
            max_length=1000,
            label="Appear Message",
            placeholder="Required: {emoji}, {type}",
            style=discord.TextStyle.long,
            required=False,
            default=appear_default,
            id=1,
        )
    )
    modal.add_item(
        TextInput(
            min_length=0,
            max_length=1000,
            label="Catch Message",
            placeholder="Required: {emoji}, {type}, {username}, {count}, {time}; optional: {cats}",
            style=discord.TextStyle.long,
            required=False,
            default=cought_default,
            id=2,
        )
    )
    modal.on_submit = update_messages

    await message.response.send_modal(modal)


@mod_group.command(description="Get ID of a thing")
async def getid(message: discord.Interaction, thing: discord.User | discord.Role):
    await message.response.send_message(f"The ID of {thing.mention} is {thing.id}\nyou can use it in /changemessage like this: `{thing.mention}`")


@mod_group.command(description="tune various cat bot things")
async def settings(message: discord.Interaction):
    assert message.guild is not None
    server = await Server.get_or_create(server_id=message.guild.id)

    def settings_modal() -> Modal:
        assert message.guild is not None

        async def update_settings(interaction: discord.Interaction) -> None:
            basic_settings = modal.find_item(67)
            advanced_settings = modal.find_item(69)
            assert isinstance(basic_settings, discord.ui.CheckboxGroup)
            assert isinstance(advanced_settings, discord.ui.CheckboxGroup)

            await server.refresh_from_db()

            enabled = basic_settings.values + advanced_settings.values

            for i in ["do_responses", "do_rain", "anti_double_catch", "legacy_catching", "only_setupped_channels"]:
                server[i] = i in enabled
            await server.save()

            async def change_again(interaction: discord.Interaction) -> None:
                await server.refresh_from_db()
                await interaction.response.send_modal(settings_modal())

            view = View(timeout=VIEW_TIMEOUT)
            button = Button(label="Change Again")
            button.callback = change_again
            view.add_item(button)
            await interaction.response.send_message("Settings saved!", view=view, ephemeral=True)

        modal = Modal(title="Cat Bot Settings")

        options2 = [
            discord.CheckboxGroupOption(
                label="Only in Setupped Channels",
                description="Disables reactions/responses/achs/etc outside of setupped channels",
                value="only_setupped_channels",
                default=server.only_setupped_channels,
            ),
            discord.CheckboxGroupOption(
                label="Easter Egg Responses",
                description="Controls easter egg replies like car/cart/etc",
                value="do_responses",
                default=server.do_responses,
            ),
        ]
        modal.add_item(
            discord.ui.Label(
                text="Visibility Settings",
                description="Control whether various Cat Bot things are visible",
                component=discord.ui.CheckboxGroup(options=options2, id=67, min_values=0, max_values=len(options2), required=False),
            )
        )

        options = [
            discord.CheckboxGroupOption(
                label="Enable Cat Rains",
                description="Cat Rains are spammy but an important gameplay feature",
                value="do_rain",
                default=server.do_rain,
            ),
            discord.CheckboxGroupOption(
                label="Anti-Double Catch",
                description="If enabled, users must wait 5 minutes after catching in one channel to catch in another",
                value="anti_double_catch",
                default=server.anti_double_catch,
            ),
            discord.CheckboxGroupOption(
                label="Legacy Catching",
                description="If enabled, reverts to old catching (first catcher only, no bonus minigames)",
                value="legacy_catching",
                default=server.legacy_catching,
            ),
        ]
        modal.add_item(
            discord.ui.Label(
                text="Advanced Settings",
                description="It's recommended to not change these unless you know what you're doing.",
                component=discord.ui.CheckboxGroup(options=options, id=69, min_values=0, max_values=len(options), required=False),
            )
        )

        modal.on_submit = update_settings

        return modal

    await message.response.send_modal(settings_modal())


@bot.tree.command(description="Get Daily cats")
async def daily(message: discord.Interaction):
    await message.response.send_message("there is no daily cats why did you even try this")
    await achemb(message, "daily", "followup")


@bot.tree.command(description="View the last cat in this channel, when the next one might spawn, and your last catch")
async def last(message: discord.Interaction):
    assert message.guild is not None
    assert isinstance(message.channel, GuildMessageable)

    view = View(timeout=VIEW_TIMEOUT)
    button = Button(emoji="🔄", label="Refresh", custom_id="refresh:last")
    button.callback = as_button_callback(last.callback)
    view.add_item(button)

    kwargs = {"ephemeral": True} if message.type == discord.InteractionType.application_command else {}
    await send_or_edit(message, content=await build_last_text(message), view=view, **kwargs)


async def build_last_text(message: discord.Interaction) -> str:
    assert message.guild is not None
    assert message.channel is not None
    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    server = await Server.get_or_create(server_id=message.guild.id)
    channel = await Channel.get_or_none(channel_id=message.channel.id)

    lasttime = channel.lastcatches if channel else 0
    displayedtime = f"<t:{lasttime}:R>" if lasttime else "forever ago"
    lines = [f"the last cat in this channel was caught {displayedtime}."]

    if channel:
        if not channel.cat:
            lines.append(f"the next cat will spawn between <t:{lasttime + channel.spawn_times_min}:R> and <t:{lasttime + channel.spawn_times_max}:R>")
        if channel.cat_rains:
            lines.append(f"cat rain! {channel.cat_rains} {plural('cat', channel.cat_rains)} remaining...")

    if profile.last_catch_channel and profile.last_catch:
        lines.append(f"your last catch was in <#{profile.last_catch_channel}> <t:{profile.last_catch}:R>")
    else:
        lines.append("you haven't caught anything in a while...")
    if server.anti_double_catch and profile.last_catch + 300 > time.time():
        lines.append(f"you will be able to catch in other chnanels <t:{profile.last_catch + 300}:R>")
    if profile.timeout > time.time():
        lines.append(f"you are currently timed out until <t:{profile.timeout}:R>")

    return "\n".join(lines)


@bot.tree.command(description="View all the juicy numbers and info behind cat types")
async def catalogue(message: discord.Interaction):
    assert message.guild is not None
    sums = await _get_pool().fetchrow(
        "SELECT " + ", ".join(f'SUM("cat_{t}") FILTER (WHERE "cat_{t}" > 0) AS "{t}"' for t in cattypes) + ' FROM "profile" WHERE guild_id = $1;',
        message.guild.id,
    )
    desc = ""
    for cat_type in cattypes:
        in_server = sums[cat_type] or 0
        title = f"{get_emoji(cat_type.lower() + 'cat')} {cat_type}" if in_server else f"{get_emoji('mysterycat')} ???"
        desc += f"**{title}** ({data.type_dict[cat_type] / TOTAL_CAT_WEIGHT * 100:,.2f}%, {CAT_VALUES[cat_type]:,.2f} value) - {in_server:,} in server\n"

    view = LayoutView(timeout=1)
    view.add_item(Container(f"## {get_emoji('staring_cat')} The Catalogue", desc))
    await message.response.send_message(view=view)


async def gen_stats(profile: Profile, star: str) -> list[list[str]]:
    stats = []
    user = await User.get_or_create(user_id=profile.user_id)

    profile_value = 0
    for i in cattypes:
        profile_value += CAT_VALUES[i] * profile[f"cat_{i}"]

    # catching
    stats.append([get_emoji("staring_cat"), "Catching"])
    stats.append(["catches", "🐈", f"Catches: {profile.total_catches:,}{star}"])
    catch_time = "---" if profile.time >= 99999999999999 else round(profile.time, 3)
    slow_time = "---" if profile.timeslow == 0 else round(profile.timeslow / 3600, 2)
    stats.append(["time_records", "⏱️", f"Fastest: {catch_time}s, Slowest: {slow_time}h"])
    if profile.total_catches - profile.rain_participations != 0:
        stats.append(
            ["average_time", "⏱️", f"Average catch time: {profile.total_catch_time / (profile.total_catches - profile.rain_participations):,.2f}s{star}"]
        )
    else:
        stats.append(["average_time", "⏱️", f"Average catch time: N/A{star}"])
    stats.append(["purrfect_catches", "✨", f"Purrfect catches: {profile.perfection_count:,}{star}"])
    stats.append(["bonus_catches", "🎁", f"Successful bonus catches: {profile.bonus_catches:,}{star}"])

    # catching boosts
    stats.append([get_emoji("prism"), "Prisms & Catnip"])
    prisms_crafted = await Prism.count("guild_id = $1 AND creator = $2", profile.guild_id, profile.user_id)
    prisms_owned = await Prism.collect_limit(["name"], "guild_id = $1 AND user_id = $2", profile.guild_id, profile.user_id)
    total_count = await Prism.count("guild_id = $1", profile.guild_id)
    user_count = len(prisms_owned)
    profile_value += user_count * PRISM_VALUE
    global_boost = 0.06 * math.log(2 * total_count + 1)
    prism_boost = round((global_boost + 0.05 * math.log(2 * user_count + 1)) * 100, 3)
    boosts_done = await Prism.sum("catches_boosted", "guild_id = $1 AND user_id = $2", profile.guild_id, profile.user_id)
    stats.append(["prism_owned", get_emoji("prism"), f"Prisms owned: {user_count:,} ({prism_boost}%)"])
    stats.append(["prism_crafted", get_emoji("prism"), f"Prisms crafted: {prisms_crafted:,}"])
    stats.append(["boosts_done", get_emoji("prism"), f"Boosts by owned prisms: {boosts_done:,}{star}"])
    stats.append(["boosted_catches", get_emoji("prism"), f"Prism-boosted catches: {profile.boosted_catches:,}{star}"])
    stats.append(["catnip_activations", get_emoji("catnip"), f"Cats gained from catnip: {profile.catnip_activations:,}"])
    stats.append(["catnip_bought", get_emoji("catnip"), f"Catnip levels reached: {profile.catnip_bought:,}"])
    stats.append(["highest_catnip_level", "⬆️", f"Highest catnip level: {profile.highest_catnip_level:,}"])
    stats.append(["bounties_complete", "🎯", f"Mafia bounties completed: {profile.bounties_complete:,}"])

    # battlepass
    stats.append(["⬆️", "Cattlepass & Voting"])
    seasons_complete = 0
    levels_complete = 0
    max_level = 0
    total_xp = 0
    # past seasons
    for season in profile.bp_history.split(";"):
        if not season:
            break
        season_num, season_lvl, season_progress = map(int, season.split(","))
        if season_num == 0:
            continue
        levels_complete += season_lvl
        total_xp += season_progress
        if season_lvl > 30:
            seasons_complete += 1
            extra_xp = 1500 if season_num <= 18 else 2000
            total_xp += extra_xp * (season_lvl - 31)
        max_level = max(max_level, season_lvl)

        for num, level in enumerate(config.battle["seasons"][str(season_num)]):
            if num >= season_lvl:
                break
            total_xp += level["xp"]
    # current season
    if profile.season != 0:
        levels_complete += profile.battlepass
        total_xp += profile.progress
        if profile.battlepass > 30:
            seasons_complete += 1
            extra_xp = 1500 if profile.season <= 18 else 2000
            total_xp += extra_xp * (profile.battlepass - 31)
        max_level = max(max_level, profile.battlepass)

        for num, level in enumerate(config.battle["seasons"][str(profile.season)]):
            if num >= profile.battlepass:
                break
            total_xp += level["xp"]
    current_packs = 0
    for pack in data.pack_data:
        amount = profile[f"pack_{pack['name'].lower()}"]
        current_packs += amount
        profile_value += amount * pack["totalvalue"]
    try:
        needed_xp = config.battle["seasons"][str(profile.season)][profile.battlepass]["xp"]
    except (KeyError, IndexError):
        needed_xp = 2000
    stats.append(["bp_current", "⬆️", f"Cattlepass Level {profile.battlepass} ({profile.progress}/{needed_xp} XP)"])
    stats.append(["total_votes", get_emoji("topgg"), f"Total votes: {user.total_votes:,}{star}"])
    stats.append(["current_vote_streak", "🔥", f"Current vote streak: {user.vote_streak} (max {max(user.vote_streak, user.max_vote_streak):,}){star}"])
    stats.append(["quests_completed", "✅", f"Quests completed: {profile.quests_completed:,}{star}"])
    stats.append(["seasons_completed", "🏅", f"Cattlepass seasons completed: {seasons_complete:,}"])
    stats.append(["levels_completed", "✅", f"Cattlepass levels completed: {levels_complete:,}"])
    stats.append(["packs_in_inventory", get_emoji("woodenpack"), f"Packs in inventory: {current_packs:,}"])
    stats.append(["packs_opened", get_emoji("goldpack"), f"Packs opened: {profile.packs_opened:,}"])
    stats.append(["pack_upgrades", get_emoji("diamondpack"), f"Pack upgrades: {profile.pack_upgrades:,}"])
    stats.append(["highest_ever_level", "🏆", f"Highest ever Cattlepass level: {max_level:,}"])
    stats.append(["total_xp_earned", "🧮", f"Total Cattlepass XP earned: {total_xp:,}"])

    # rains & supporter
    stats.append(["☔", "Rains & Blessings"])
    stats.append(["current_rain_minutes", "☔", f"Current rain minutes: {user.rain_minutes:,}"])
    stats.append(["rain_minutes_bought", "☔", f"Rain minutes bought: {user.rain_minutes_bought:,}"])
    stats.append(["cats_caught_during_rains", "☔", f"Cats caught during rains: {profile.rain_participations:,}{star}"])
    stats.append(["rain_minutes_started", "☔", f"Rain minutes started: {profile.rain_minutes_started:,}{star}"])
    stats.append(["rain_thanks", "💖", f"Rain thanks received: {profile.rain_thanks:,}"])
    stats.append(["cats_blessed", "🌠", f"Cats blessed: {user.cats_blessed:,}"])

    # misc
    stats.append(["❓", "Misc"])
    if profile.rarest_fish.strip():
        rarest_fish = f"{get_emoji(profile.rarest_fish.lower() + 'fish')} {profile.rarest_fish}"
    else:
        rarest_fish = "N/A"
    stats.append(["profile_value", "🧮", f"Profile Value: {round(profile_value):,}"])
    if profile.ttt_played != 0:
        stats.append(
            ["ttc_win_rate", "⭕", f"Tic Tac Toe wins: {profile.ttt_won:,} (winrate: {(profile.ttt_won + profile.ttt_draws) / profile.ttt_played * 100:.2f}%)"]
        )
    else:
        stats.append(["ttc_win_rate", "⭕", "Tic Tac Toe wins: 0 (winrate: 0%)"])
    stats.append(["blackcat", "🃏", f"Blackcat games: {profile.blackjacks:,}, wins: {profile.blackjack_wins:,}"])
    stats.append(["slot_spins", "🎰", f"Slot spins: {profile.slot_spins:,}, wins: {profile.slot_wins:,}, big wins: {profile.slot_big_wins:,}"])
    stats.append(["roulette_spins", "💰", f"Roulette spins: {profile.roulette_spins:,}, wins: {profile.roulette_wins:,}"])
    stats.append(["cookies", "🍪", f"Cookies clicked: {profile.cookies:,}"])
    stats.append(["coffees", "☕", f"Coffees brewed: {profile.coffees:,}"])
    stats.append(["catfishing", "🎣", f"Fish caught: {profile.fish_caught:,}, rarest: {rarest_fish}"])
    stats.append(["pig_high_score", "🎲", f"Pig high score: {profile.best_pig_score:,}"])
    stats.append(["cats_gifted", "🎁", f"Cats gifted: {profile.cats_gifted:,}{star}"])
    stats.append(["cats_received_as_gift", "🎁", f"Cats received as gift: {profile.cat_gifts_recieved:,}{star}"])
    stats.append(["trades_completed", "💱", f"Trades completed: {profile.trades_completed}{star}"])
    stats.append(["cats_traded", "💱", f"Cats traded: {profile.cats_traded:,}{star}"])
    if profile.user_id == 553093932012011520:
        stats.append(["owner", get_emoji("neocat"), "a cute catgirl :3"])
    return stats


@bot.tree.command(name="stats", description="View some advanced stats")
@discord.app_commands.rename(person_id="user")
@discord.app_commands.describe(person_id="Person to view the stats of!", page="No description defnied.")  # sic
async def stats_command(
    message: discord.Interaction,
    person_id: discord.User | discord.Member | None = None,
    page: Literal["Catching", "Prisms & Catnip", "Cattlepass & Voting", "Rains & Blessings", "Misc"] | None = None,
):
    if not person_id:
        person_id = message.user
    if not page:
        page = "Catching"

    async def gen_page(person: discord.User | discord.Member, page: str) -> LayoutView:
        assert message.guild is not None
        profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=person.id)
        star = "*" if not profile.new_user else ""

        stats = await gen_stats(profile, star)

        async def change_page(interaction: discord.Interaction) -> None:
            view = await gen_page(person, page_select.values[0])
            await interaction.response.edit_message(view=view)

        async def change_user(interaction: discord.Interaction) -> None:
            view = await gen_page(user_select.values[0], page)
            await interaction.response.edit_message(view=view)

        view = LayoutView(timeout=VIEW_TIMEOUT)
        user_select = discord.ui.UserSelect(placeholder="Filter by user...", min_values=1, max_values=1, default_values=[person])
        user_select.callback = change_user
        page_options = [discord.SelectOption(label=i[1], emoji=i[0], default=page == i[1]) for i in stats if len(i) == 2]
        page_select = discord.ui.Select(placeholder="Choose Page", min_values=1, max_values=1, options=page_options)
        page_select.callback = change_page

        track = False
        lines = []

        for stat in stats:
            if len(stat) == 2:
                track = stat[1] == page
            elif len(stat) == 3 and track:
                lines.append(stat[1] + " " + stat[2])

        embedVar = Container(
            ActionRow(user_select),
            ActionRow(page_select),
            "\n".join(lines),
        )

        if person == bot.user:
            embedVar.add_item(TextDisplay("-# dont believe the lies i every stat maxxed"))
        elif star:
            embedVar.add_item(TextDisplay("-# \\*this stat is only tracked since February 2025"))

        view.add_item(embedVar)
        return view

    await message.response.send_message(view=await gen_page(person_id, page))


def format_looking_for(value: str) -> str:
    if value.startswith("cat:"):
        cat = value.removeprefix("cat:")
        return f"{get_emoji(cat.lower() + 'cat')} {cat}"
    if value.startswith("pack:"):
        pack = value.removeprefix("pack:")
        return f"{get_emoji(pack.lower() + 'pack')} {pack}"
    if value == "prisms":
        return f"{get_emoji('prism')} Prisms"
    if value == "rain":
        return "☔ Rain"
    return value


def get_highlights(person: Profile, stats: list[list[str]]) -> list[str]:
    assert bot.user is not None

    def find_stat(key: str) -> list[str] | None:
        return next((stat for stat in stats if stat[0] == key), None)

    things = []
    defaults = ["time_records", "bp_current", "profile_value"]
    for num, stat in enumerate([person.highlighted_stat, person.highlighted_stat_two, person.highlighted_stat_three]):
        if person.user_id == bot.user.id and num == 0:
            things.append("😎 Style points: 1000")
            continue
        highlighted_stat = find_stat(stat) or find_stat(defaults[num])
        assert highlighted_stat is not None
        things.append(f"{highlighted_stat[1]} {highlighted_stat[2]}")
    return things


async def gen_inventory(
    guild_id: int, inv_user: discord.User | discord.Member, me_msg: discord.Interaction | None = None
) -> tuple[discord.ui.Container, list[str]]:
    person = await Profile.get_or_create(guild_id=guild_id, user_id=inv_user.id)
    user = await User.get_or_create(user_id=inv_user.id)

    emoji_prefix = str(user.emoji) + " " if user.emoji else ""

    if user.color:
        color = user.color
    else:
        color = "#6E593C"

    await refresh_quests(person)

    stats = await gen_stats(person, "")
    stats.append(["🔎", "Looking For"])
    looking_for = format_looking_for(person.looking_for) if person.looking_for else "Not set"
    stats.append(["looking_for", "🔎", f"*Looking for:* {looking_for}"])
    things = get_highlights(person, stats)

    # around here we count aches
    unlocked, total = count_achievements(person)
    highlighted_ach = person.highlighted_ach.strip() if person.highlighted_ach else None
    if highlighted_ach and highlighted_ach in ach_list and person[highlighted_ach] and ach_list[highlighted_ach]["parent"] not in data.muted_ach_categories:
        # highlighted ach
        things.append(f"{get_emoji('ach')} **{ach_list[highlighted_ach]['title']}** ({unlocked}/{total})")
    else:
        # no highlighted ach
        things.append(f"{get_emoji('ach')} Achievements: {unlocked}/{total}")

    debt = any(person[f"cat_{i}"] < 0 for i in cattypes)
    give_collector = all(person[f"cat_{i}"] > 0 for i in cattypes)
    total = 0

    # for every cat
    cat_elements = []
    for i in cattypes:
        icon = get_aura_emoji(i, person.cat_auras)
        cat_num = person[f"cat_{i}"]
        if cat_num == 0:
            continue
        total += cat_num
        cat_elements.append(f"{icon} **{i}** {cat_num:,}")

    if user.custom:
        key = str(user.user_id) + "cat"
        if key in emojis:
            icon = get_emoji(key)
        else:
            # restore emoji
            icon = None
            try:
                async with aiohttp.ClientSession() as session, session.get(user.custom_image) as response:
                    icon = str(await bot.create_application_emoji(name=key, image=await response.read()))
                    emojis[key] = icon
                async with await anyio.open_file("config/emojis_cache.json", "w", encoding="utf-8") as f:
                    await f.write(json.dumps(emojis))
            except Exception:
                pass
        if icon:
            cat_elements.append(f"{icon} **{user.custom}** {user.custom_num:,}")

    if len(cat_elements) == 0:
        cat_desc = f"u hav no cats {get_emoji('cat_cry')}"
    elif len(cat_elements) <= 10 or not person.compact_inventory:
        cat_desc = "\n".join(cat_elements)
    else:
        # second column render
        cat_desc = ""
        mid = (len(cat_elements) + 1) // 2
        odds, evens = cat_elements[:mid], cat_elements[mid:]

        def closest_sum(increase):
            # yes this works by using whitespace chracters
            shift_values = {"　": 32, " ": 18, " ": 16, " ": 10, " ": 8, " ": 7, " ": 6, " ": 5, " ": 2}
            nums = list(shift_values.values())
            num_to_key = {v: k for k, v in shift_values.items()}

            dp: dict[int, tuple[int, int | None, int | None]] = {0: (0, None, None)}

            for s in range(1, 1000):
                best = None
                for n in nums:
                    prev = s - n
                    if prev in dp:
                        count = dp[prev][0] + 1
                        if best is None or count < best[0]:
                            best = (count, prev, n)
                if best is not None:
                    dp[s] = best

            best_sum = None
            best_dist = None
            best_count = None

            for s, (count, _, _) in dp.items():
                dist = abs(s - increase)
                if best_sum is None or dist < best_dist or (dist == best_dist and best_count is not None and count < best_count):
                    best_sum = s
                    best_dist = dist
                    best_count = count

            used_keys = []
            s = best_sum
            while s != 0 and s is not None:
                _, prev, n = dp[s]
                assert n is not None
                used_keys.append(num_to_key[n])
                s = prev

            return "".join(used_keys)

        def markdown_width(text: str) -> int:
            return sum(msg2img._measure(chunk, msg2img.body_fonts[style]) for style, chunk in msg2img._parse_markdown(text))

        lens = {i: markdown_width(i) for i in odds}
        goal = max(lens.values()) + 50
        for idx, elem in enumerate(odds):
            try:
                even = evens[idx]
            except IndexError:
                cat_desc += "\n" + elem
                break
            cat_desc += "\n" + elem + closest_sum(goal - lens[elem]) + even

    # compose final line
    count_segments = []
    if total != 0:
        # cats
        count_segments.append(f"{get_emoji('nicecat')} {total:,}")
    if (pack_count := sum([person[f"pack_{pack['name'].lower()}"] for pack in data.pack_data])) != 0:
        # packs
        count_segments.append(f"{get_emoji('goldpack')} {pack_count:,}")
    if user.rain_minutes != 0 or person.rain_minutes != 0:
        # rain
        bonus_amount = "" if person.rain_minutes == 0 else f"+{person.rain_minutes:,}"
        count_segments.append(f"☔ {user.rain_minutes:,}{bonus_amount}")
    if (prism_count := await Prism.count("guild_id = $1 AND user_id = $2", guild_id, inv_user.id)) != 0:
        # prisms
        count_segments.append(f"{get_emoji('prism')} {prism_count:,}")
    if not count_segments:
        count_segments.append("*This profile is empty.*")

    things.append(", ".join(count_segments))
    things = "\n".join(things)

    uname = inv_user.name
    username = f"## {emoji_prefix}{uname.replace('_', r'\_')}"

    badges = ""
    for badge in data.badge_list:
        if user[badge]:
            badges += f"{get_emoji(badge)} "

    badges = f"### {badges}" if badges else None

    row = None
    if me_msg:
        stats_button = Button(label="Stats")
        stats_button.callback = as_button_callback(stats_command.callback)
        lb_button = Button(label="Leaderboards")
        lb_button.callback = as_button_callback(leaderboards.callback)
        row = ActionRow(stats_button, lb_button)

    if "discordapp" in user.image:
        embedVar = Container(
            Section(username, badges, things, Thumbnail(user.image)),
            cat_desc,
            row,
            accent_color=discord.Colour.from_str(color),
        )
    else:
        embedVar = Container(
            username,
            badges,
            things,
            cat_desc,
            row,
            accent_color=discord.Colour.from_str(color),
        )

    give_achs: list[str] = []
    if me_msg:
        # give some aches if we are vieweing our own inventory
        if give_collector:
            give_achs.append("collecter")

        if person.time <= 5:
            give_achs.append("fast_catcher")
        if person.timeslow >= 3600:
            give_achs.append("slow_catcher")

        if total >= 100:
            give_achs.append("second")
        if total >= 1000:
            give_achs.append("third")
        if total >= 10000:
            give_achs.append("fourth")

        if debt:
            bot.loop.create_task(debt_cutscene(me_msg, person))

    user.last_inventory_view = int(time.time())
    bot.loop.create_task(user.save())

    return embedVar, give_achs


@bot.tree.command(description="Your 2026 Cat Bot Wrapped™. no idc spotify already trademarked that.")
async def wrapped(message: discord.Interaction):
    assert message.guild is not None
    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    wrapped_profile = await WrappedProfile.get_or_none(id=profile.id)
    profile_stats: dict = {
        "total_cats": sum(profile[f"cat_{cat}"] for cat in cattypes),
        "total_catches": profile.total_catches,
        "perfection_count": profile.perfection_count,
        "rain_minutes_started": profile.rain_minutes_started,
        "cats_gifted": profile.cats_gifted,
        "cats_traded": profile.cats_traded,
        "packs_opened": profile.packs_opened,
        "pack_upgrades": profile.pack_upgrades,
        **{f"cat_{cat}": profile[f"cat_{cat}"] for cat in cattypes},
    }
    if not wrapped_profile:
        wrapped_profile = await WrappedProfile.create(
            id=profile.id,
            guild_id=message.guild.id,
            user_id=message.user.id,
            **profile_stats,
        )
        opener = "Your first year with Cat Bot!"
    else:
        if wrapped_profile.total_catches == 0:
            for field, value in profile_stats.items():
                wrapped_profile[field] = value
            await wrapped_profile.save()
        if profile.new_user:
            opener = "Yet Another Cat Bot year!"
        else:
            opener = "Thanks for still sticking around!"

    top_badge = False

    def pretty_round(x: float) -> str:
        if x == 0:
            return "0"
        places = max(0, -math.floor(math.log10(abs(x))))
        return f"{x:.{places}f}"

    async def top_perc_raw(stat: str) -> str:
        nonlocal top_badge
        result = await _get_pool().fetchval(
            f"""SELECT COALESCE(
                100.0 * COUNT(*) FILTER (WHERE "{stat}" > $1)
                / NULLIF(COUNT(*) FILTER (WHERE "{stat}" > 0), 0),
                0
            ) AS top_percent
            FROM wrappedprofile""",
            wrapped_profile[stat],
        )
        result = pretty_round(result)
        if float(result) <= 0.01 and not top_badge:
            top_badge = True
            user = await User.get_or_create(user_id=message.user.id)
            user.top_percent_badge = True
            await user.save()
        return result

    async def top_perc(stat: str) -> str:
        return f"-# top {await top_perc_raw(stat)}%"

    async def page_one(interaction: discord.Interaction):
        container = Container(
            f"## {opener}",
            accent_color=Colors.orange,
        )

        top_total_cats, top_total_catches, top_packs_opened, top_perfection = await asyncio.gather(
            top_perc("total_cats"),
            top_perc("total_catches"),
            top_perc("packs_opened"),
            top_perc("perfection_count"),
        )
        edit_components: list[discord.ui.Item] = [
            TextDisplay(i)
            for i in [
                "Let's start with some quick numbers. In 2026, here is what you got up to:",
                f"### {get_emoji('nicecat')} {wrapped_profile.total_cats:,}\ncats gained\n{top_total_cats}",
                f"### {get_emoji('staring_cat')} {wrapped_profile.total_catches:,}\ncatches done\n{top_total_catches}",
                f"### {get_emoji('goldpack')} {wrapped_profile.packs_opened:,}\npacks opened\n{top_packs_opened}",
                f"### ✨ {wrapped_profile.perfection_count:,}\npurrfect catches\n{top_perfection}",
            ]
        ]

        button = Button(label="Continue", style=ButtonStyle.blurple)
        button.callback = page_two
        edit_components.append(ActionRow(button))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)
        if interaction.response.is_done():
            await interaction.edit_original_response(view=view)
        else:
            await interaction.response.edit_message(view=view)
        for i in edit_components:
            await asyncio.sleep(3)
            container.add_item(i)
            await interaction.edit_original_response(view=view)

    async def page_two(interaction: discord.Interaction):
        container = Container(
            "## The Cattlepass:tm:",
            accent_color=Colors.green,
        )

        total_xp = 0
        levels_complete = 0
        seasons_complete = 0
        season_xp = [0] * 12
        for season in profile.bp_history.split(";"):
            if not season:
                break
            season_num, season_lvl, season_progress = map(int, season.split(","))
            if season_num < 13:
                continue
            levels = config.battle["seasons"].get(str(season_num))
            if levels is None:
                continue
            levels_complete += season_lvl
            season_xp_earned = season_progress
            if season_lvl > 30:
                seasons_complete += 1
                extra_xp = 1500 if season_num <= 18 else 2000
                season_xp_earned += extra_xp * (season_lvl - 31)
            for num, level in enumerate(levels):
                if num >= season_lvl:
                    break
                season_xp_earned += level["xp"]
            total_xp += season_xp_earned
            if 13 <= season_num <= 24:
                season_xp[season_num - 13] += season_xp_earned
        if profile.season != 0:
            levels = config.battle["seasons"].get(str(profile.season))
            if levels is not None:
                levels_complete += profile.battlepass
                season_xp_earned = profile.progress
                if profile.battlepass > 30:
                    seasons_complete += 1
                    extra_xp = 1500 if profile.season <= 18 else 2000
                    season_xp_earned += extra_xp * (profile.battlepass - 31)
                for num, level in enumerate(levels):
                    if num >= profile.battlepass:
                        break
                    season_xp_earned += level["xp"]
                total_xp += season_xp_earned
                if 13 <= profile.season <= 24:
                    season_xp[profile.season - 13] += season_xp_earned
        best_season = max(range(12), key=season_xp.__getitem__)
        months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
        best_month = months[best_season]

        graph_file = discord.File(
            msg2img.bar_graph(season_xp, list("JFMAMJJASOND")),
            filename="xp_graph.png",
        )
        edit_components: list[discord.ui.Item] = [
            TextDisplay(f"### 🧮 {total_xp:,} XP gained\nQuite a big number."),
            TextDisplay(f"### ⬆️ {levels_complete:,} levels complete\nThat's {levels_complete - seasons_complete:,} packs."),
            TextDisplay(f"### 🗓️ {best_month} was your best month\nWith {season_xp[best_season]:,} XP."),
            discord.ui.MediaGallery(discord.MediaGalleryItem(graph_file)),
        ]

        button = Button(label="Continue", style=ButtonStyle.blurple)
        button.callback = page_three
        edit_components.append(ActionRow(button))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)
        await interaction.response.edit_message(view=view)
        for i in edit_components:
            await asyncio.sleep(3)
            container.add_item(i)
            if isinstance(i, discord.ui.MediaGallery):
                await interaction.edit_original_response(view=view, attachments=[graph_file])
            else:
                await interaction.edit_original_response(view=view)

    async def page_three(interaction: discord.Interaction):
        container = Container(
            "## Events!",
            accent_color=Colors.yellow,
        )

        birthday_packs = profile.birthday_rain_progress
        if birthday_packs == 10:
            birthday_packs = "10+"

        valentine = profile.valentine_user
        if not valentine:
            valentine_string = "No valentine picked.\nSo lonely!"
        else:
            valentine_wrapped = await WrappedProfile.get_or_none(guild_id=profile.guild_id, user_id=valentine)
            if valentine_wrapped:
                valentine_string = f"Your Valentine: <@{valentine}>\nThey caught **{valentine_wrapped.total_catches:,}** cats this year."
            else:
                valentine_string = f"Your Valentine: <@{valentine}>\nThey didn't catch any cats this year."

        edit_components: list[discord.ui.Item] = [
            TextDisplay(i)
            for i in [
                "You've had some amazing performances in Cat Bot events this year!",
                f"-# October\n### 👻 {profile.ghosts_caught:,} ghost cats caught\nVery spooky!",
                f"-# April\n### {get_emoji('birthdaypack')} {birthday_packs} Birthday Packs obtained\nHappy birthday, {get_emoji('b_gremlincat')}!",
                f"-# February\n### 💞 {valentine_string}",
            ]
        ]

        button = Button(label="Continue", style=ButtonStyle.blurple)
        button.callback = page_four
        edit_components.append(ActionRow(button))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)
        await interaction.response.edit_message(view=view, attachments=[])
        for i in edit_components:
            await asyncio.sleep(3)
            container.add_item(i)
            await interaction.edit_original_response(view=view)

    async def page_four(interaction: discord.Interaction):
        container = Container(
            "## Your Fav Cat",
            accent_color=Colors.maroon,
        )

        best_cat = max(cattypes, key=lambda cat: wrapped_profile[f"cat_{cat}"] * CAT_VALUES[cat])
        best_cat_emoji = get_emoji(f"{best_cat.lower()}cat")

        contents = [
            f"# {get_emoji('mysteryfinecat')}",
            f"# {get_emoji('mysterycat')}",
            f"# {get_emoji('mysteryfinecat')}",
            f"# {get_emoji('mysterycat')}",
            f"# {get_emoji('mysteryfinecat')}",
        ]
        emoji_display = TextDisplay(f"# {get_emoji('mysterycat')}")
        container.add_item(emoji_display)
        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)

        await interaction.response.edit_message(view=view)
        for num, i in enumerate(contents):
            await asyncio.sleep((num + 1) ** 2 * 0.1)
            emoji_display.content = i
            await interaction.edit_original_response(view=view)

        emoji_display.content = f"# {best_cat_emoji}"
        container.add_item(TextDisplay(f"## {best_cat}"))
        await interaction.edit_original_response(view=view)
        await asyncio.sleep(3)

        best_perc = await top_perc_raw(f"cat_{best_cat}")
        container.add_item(TextDisplay(f"You are in the top **{best_perc}%** of {best_cat} fans."))
        await interaction.edit_original_response(view=view)
        await asyncio.sleep(3)

        button = Button(label="Continue", style=ButtonStyle.blurple)
        button.callback = page_five
        container.add_item(ActionRow(button))
        await interaction.edit_original_response(view=view)

    async def page_five(interaction: discord.Interaction):
        container = Container(
            "## More Stats",
            accent_color=Colors.gray,
        )

        top_cats_gifted, top_cats_traded, top_pack_upgrades, top_rain_minutes_started = await asyncio.gather(
            top_perc("cats_gifted"),
            top_perc("cats_traded"),
            top_perc("pack_upgrades"),
            top_perc("rain_minutes_started"),
        )
        edit_components: list[discord.ui.Item] = [
            TextDisplay(i)
            for i in [
                "Throwing more numbers at you!",
                f"### 🎁 {wrapped_profile.cats_gifted:,}\ncats gifted\n{top_cats_gifted}",
                f"### 💱 {wrapped_profile.cats_traded:,}\ncats traded\n{top_cats_traded}",
                f"### 📈 {wrapped_profile.pack_upgrades:,}\npack upgrades\n{top_pack_upgrades}",
                f"### ☔ {wrapped_profile.rain_minutes_started:,}m\nrain started\n{top_rain_minutes_started}",
            ]
        ]

        button = Button(label="Continue", style=ButtonStyle.blurple)
        button.callback = page_six
        edit_components.append(ActionRow(button))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)
        await interaction.response.edit_message(view=view)
        for i in edit_components:
            await asyncio.sleep(1)
            container.add_item(i)
            await interaction.edit_original_response(view=view)

    async def page_six(interaction: discord.Interaction):
        container = Container(
            "## Global Stats",
            accent_color=Colors.brown,
        )

        server_catches, server_cats, server_packs, server_trades = await asyncio.gather(
            WrappedProfile.sum("total_catches", "guild_id = $1", profile.guild_id),
            WrappedProfile.sum("total_cats", "guild_id = $1", profile.guild_id),
            WrappedProfile.sum("packs_opened", "guild_id = $1", profile.guild_id),
            WrappedProfile.sum("cats_traded", "guild_id = $1", profile.guild_id),
        )
        edit_components: list[discord.ui.Item] = [
            TextDisplay(i)
            for i in [
                "### Your Server",
                f"- {get_emoji('staring_cat')} **{server_catches:,}** catches",
                f"- {get_emoji('nicecat')} **{server_cats:,}** cats obtained",
                f"- {get_emoji('goldpack')} **{server_packs:,}** packs opened",
                f"- 💱 **{server_trades:,}** cats traded",
                "### Cat Bot Globally",
                "- 💻 **230,000** new servers",
                "- 👋 **1,900,000** new users",
                f"- {get_emoji('insane')} **40,500,000** catches",
                f"- {get_emoji('celestialpack')} **2,400,000** pack opens",
            ]
        ]

        button = Button(label="Continue", style=ButtonStyle.blurple)
        button.callback = page_final
        edit_components.append(ActionRow(button))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)
        await interaction.response.edit_message(view=view)
        for i in edit_components:
            await asyncio.sleep(0.5)
            container.add_item(i)
            await interaction.edit_original_response(view=view)

    async def page_final(interaction: discord.Interaction):
        container = Container(
            "## And that's that!",
            accent_color=Colors.black,
        )

        edit_components: list[discord.ui.Item] = [
            TextDisplay(i)
            for i in [
                "Use this link to share your Cat Bot Wrapped:",
                f"## <https://catbot.link/wrapped/{wrapped_profile.id}>",
                f"You can view your Wrapped again using {get_command_mention('wrapped')} or the button below.",
            ]
        ]

        button = Button(label="Restart", style=ButtonStyle.blurple)
        button.callback = page_one
        edit_components.append(ActionRow(button))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(container)
        await interaction.response.edit_message(view=view)
        for i in edit_components:
            await asyncio.sleep(1.5)
            container.add_item(i)
            await interaction.edit_original_response(view=view)

        await profile.refresh_from_db()
        profile.read_wrapped = True
        await profile.save()

    view = LayoutView(timeout=1)
    view.add_item(TextDisplay("Loading..."))
    await message.response.send_message(view=view, ephemeral=True)
    await page_one(message)


@bot.tree.command(description="View your inventory")
@discord.app_commands.rename(person_id="user")
@discord.app_commands.describe(person_id="Person to view the inventory of!")
async def inventory(message: discord.Interaction, person_id: discord.User | discord.Member | None = None):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)
    if not person_id:
        person_id = message.user
    assert isinstance(person_id, discord.User | discord.Member)
    person = await Profile.get_or_create(guild_id=message.guild.id, user_id=person_id.id)
    user = await User.get_or_create(user_id=message.user.id)
    view_user = await User.get_or_create(user_id=person_id.id)
    stats = await gen_stats(person, "")
    stats.append(["🔎", "Looking For"])
    looking_for = format_looking_for(person.looking_for) if person.looking_for else "Not set"
    stats.append(["looking_for", "🔎", f"Looking for: {looking_for}"])

    async def confirm_report(interaction: discord.Interaction) -> None:
        try:
            ch = bot.get_partial_messageable(config.REPORT_CHANNEL_ID)
            assert isinstance(person_id, discord.User | discord.Member)
            await ch.send(f"⚠️ {person_id.id} has been reported.")
        except Exception:
            pass
        await interaction.response.edit_message(content="Thanks for your report.", view=None)

    async def report_profile(interaction: discord.Interaction) -> None:
        assert bot.user is not None
        assert isinstance(person_id, discord.User | discord.Member)
        if person_id.id == bot.user.id:
            await interaction.response.send_message("do you really hate me that much", ephemeral=True)
            return
        view = View(timeout=VIEW_TIMEOUT)
        btn = Button(label="Confirm Report")
        btn.callback = confirm_report
        view.add_item(btn)
        await interaction.response.send_message(
            f"⚠️ Are you sure you want to report {person_id} for having an inappropriate inventory image / custom cat?", view=view, ephemeral=True
        )

    async def edit_profile(interaction: discord.Interaction, edit: bool | None = None) -> None:
        assert isinstance(person_id, discord.User | discord.Member)
        if interaction.user.id != person_id.id:
            await do_funny(interaction)
            return

        column = ""

        async def edit_looking_for(interaction: discord.Interaction, target_column: str) -> None:
            other_columns = [c for c in ("highlighted_stat", "highlighted_stat_two", "highlighted_stat_three") if c != target_column]
            if any(person[c] == "looking_for" for c in other_columns):
                await interaction.response.send_message("You can only have one Looking for stat!", ephemeral=True)
                return

            async def on_submit(interaction: discord.Interaction) -> None:
                cat_item = modal.find_item(67)
                other_item = modal.find_item(68)
                assert isinstance(cat_item, discord.ui.Select)
                assert isinstance(other_item, discord.ui.Select)
                values = list(cat_item.values) + list(other_item.values)
                if len(values) != 1:
                    await interaction.response.send_message("Select exactly one item to look for!", ephemeral=True)
                    return
                person.looking_for = values[0]
                person[target_column] = "looking_for"
                await person.save()
                for stat in stats:
                    if len(stat) == 3 and stat[0] == "looking_for":
                        stat[2] = f"Looking for: {format_looking_for(person.looking_for)}"
                await edit_profile(interaction, True)

            modal = Modal(title="Looking For...")
            cat_options = [discord.SelectOption(label=cat, emoji=get_emoji(cat.lower() + "cat"), value=f"cat:{cat}") for cat in cattypes]
            other_options = [
                discord.SelectOption(
                    label=pack["name"],
                    emoji=get_emoji(pack["name"].lower() + "pack"),
                    value=f"pack:{pack['name']}",
                )
                for pack in sorted(data.pack_data, key=lambda pack: pack["special"])
            ]
            other_options.extend(
                [
                    discord.SelectOption(label="Prisms", emoji=get_emoji("prism"), value="prisms"),
                    discord.SelectOption(label="Rain", emoji="☔", value="rain"),
                ]
            )
            modal.add_item(TextDisplay("Pick one item you are looking for (leave one of the selects empty)"))
            modal.add_item(
                discord.ui.Label(
                    text="Cat Types",
                    component=discord.ui.Select(options=cat_options, id=67, min_values=0, max_values=1, required=False),
                )
            )
            modal.add_item(
                discord.ui.Label(
                    text="Packs / Other",
                    component=discord.ui.Select(options=other_options, id=68, min_values=0, max_values=1, required=False),
                )
            )
            modal.on_submit = on_submit
            await interaction.response.send_modal(modal)

        def stat_select(category) -> None:
            if "ach" in column:
                ach_ids = get_category_achs(category)
                options = [
                    discord.SelectOption(
                        value=key,
                        emoji=get_emoji("ach"),
                        label=ach["title"],
                    )
                    for key, ach in ach_list.items()
                    if key in ach_ids
                ]
            else:
                options = []
                track = False
                for stat in stats:
                    if len(stat) == 2:
                        track = bool(stat[1] == category)
                    if len(stat) == 3 and track:
                        options.append(discord.SelectOption(value=stat[0], emoji=stat[1], label=stat[2]))

            options.insert(0, discord.SelectOption(emoji="⬅️", label="Back", value="back"))

            async def select_callback(interaction: discord.Interaction) -> None:
                if select.values[0] == "back":
                    category_select()
                    await interaction.response.edit_message(view=view)
                else:
                    selected = select.values[0]
                    if selected == "looking_for" and "ach" not in column:
                        await edit_looking_for(interaction, column)
                        return
                    # update the stat
                    person[column] = selected
                    await person.save()
                    await edit_profile(interaction, True)

            select.options = options
            select.placeholder = "Edit highlights... (3/3)"
            select.callback = select_callback

        def category_select() -> None:
            if "ach" in column:
                options = [discord.SelectOption(emoji=get_emoji(v), label=k) for k, v in data.ach_categories.items() if k not in data.muted_ach_categories]
                options.insert(0, discord.SelectOption(label="None", emoji="❌", description="No featured achievement."))
            else:
                options = [discord.SelectOption(emoji=stat[0], label=stat[1]) for stat in stats if len(stat) == 2]

            options.insert(0, discord.SelectOption(emoji="⬅️", label="Back", value="back"))

            async def select_callback(interaction: discord.Interaction) -> None:
                if select.values[0] == "back":
                    line_select()
                    await interaction.response.edit_message(view=view)
                    return
                if select.values[0] == "None":
                    person.highlighted_ach = ""
                    await person.save()
                    await edit_profile(interaction, True)
                    return
                if select.values[0] == "Looking For" and "ach" not in column:
                    await edit_looking_for(interaction, column)
                    return
                stat_select(select.values[0])
                await interaction.response.edit_message(view=view)

            select.options = options
            select.placeholder = "Edit highlights... (2/3)"
            select.callback = select_callback

        def line_select() -> None:
            options = []
            mappings = ["highlighted_stat", "highlighted_stat_two", "highlighted_stat_three"]
            for num, (col, stat) in enumerate(zip(mappings, highlights)):
                emoji_char = stat.split(" ")[0]
                rest = stat.removeprefix(emoji_char + " ")
                label = re.sub(r"<a?:[A-Za-z0-9_]+:[0-9]+>", "", rest)
                options.append(discord.SelectOption(emoji=emoji_char, label=label, description=f"Line {num + 1}", value=col))

            options.append(
                discord.SelectOption(
                    emoji=get_emoji("ach"),
                    label="Achievement" if highlighted_ach_title == "None" else highlighted_ach_title,
                    description="Choose an unlocked achievement to highlight",
                    value="highlighted_ach",
                )
            )

            async def select_callback(interaction: discord.Interaction) -> None:
                nonlocal column
                column = select.values[0]
                category_select()
                await interaction.response.edit_message(view=view)

            select.options = options
            select.placeholder = "Edit highlights... (1/3)"
            select.callback = select_callback

        async def toggle_compact_inventory(interaction: discord.Interaction) -> None:
            person.compact_inventory = not person.compact_inventory
            await person.save()
            await edit_profile(interaction, True)

        highlights = get_highlights(person, stats)
        highlighted_ach = person.highlighted_ach.strip() if person.highlighted_ach else None
        if not highlighted_ach or highlighted_ach not in ach_list or ach_list[highlighted_ach]["parent"] in data.muted_ach_categories:
            highlighted_ach_title = "None"
        else:
            highlighted_ach_title = ach_list[highlighted_ach]["title"]

        view = LayoutView(timeout=VIEW_TIMEOUT)
        button = Button(style=discord.ButtonStyle.blurple, label="Compact Inventory", emoji="✅" if person.compact_inventory else "❌")
        button.callback = toggle_compact_inventory

        highlights_section = f"""__Highlights__
{"\n".join(highlights)}
{get_emoji("ach")} {highlighted_ach_title}"""

        select = discord.ui.Select()
        line_select()

        elements = [f"## {(user.emoji + ' ') if user.emoji else ''}Edit Profile"]
        custom_cat = "*Not set*"
        if user.custom:
            key = str(user.user_id) + "cat"
            if key in emojis:
                custom_cat = f"{get_emoji(key)} **{user.custom}** {user.custom_num:,}"
        if user.premium:
            elements.append(f"""👑 __Supporter Settings__
Global, change with `/supporter` commands.
**Color**: {user.color.lower() if user.color.upper() not in ["", "#6E593C"] else "Default"}
**Emoji**: {user.emoji if user.emoji else "None"}
**Image**: {"Yes" if "/attachments" in user.image else "No"}
**Custom Cat**: {custom_cat}""")
        else:
            elements.append("""👑 __Supporter Settings__
Global, buy anything from [the store](https://catbot.shop) to unlock.
👑 **Color**
👑 **Emoji**
👑 **Image**
👑 **Custom Cat**""")

        embed = Container(
            *(elements if "discordapp" not in user.image else [Section(*elements, Thumbnail(user.image))]),
            highlights_section,
            select,
            "===",
            ActionRow(button),
            accent_color=discord.Colour.from_str(user.color) if user.color else Colors.brown,
        )
        view.add_item(embed)

        if not edit:
            await interaction.response.send_message(view=view, ephemeral=True)
        else:
            await interaction.response.edit_message(view=view)

    async def render_inventory(interaction: discord.Interaction) -> None:
        assert message.guild is not None
        assert isinstance(person_id, discord.User | discord.Member)
        embed_view, give_achs = await gen_inventory(message.guild.id, person_id, interaction if person_id == message.user else None)

        view = LayoutView(timeout=VIEW_TIMEOUT)
        if person_id == message.user:
            view.add_item(await nav_row(person, "🎒"))
            view.add_item(await inventory_row(person, "nicecat"))
        view.add_item(embed_view)

        refresh_btn = Button(emoji="🔄", label="Refresh", style=ButtonStyle.blurple)
        refresh_btn.callback = render_inventory
        buttons = [refresh_btn]

        if person_id == message.user:
            btn = Button(emoji="📝", label="Edit", style=ButtonStyle.blurple)
            btn.callback = edit_profile
            buttons.append(btn)
        elif config.REPORT_CHANNEL_ID and ("discordapp" in view_user.image or view_user.custom):
            btn = Button(emoji="⚠️", label="Report")
            btn.callback = report_profile
            buttons.append(btn)

        view.add_item(ActionRow(*buttons))

        await send_or_edit(interaction, view=view)

        if interaction.user.id == message.user.id:
            for ach in give_achs:
                await achemb(interaction, ach, "followup")

    await render_inventory(message)

    if user.tutorial_state == 4:
        user.tutorial_state = 5
        await user.save()
        await message.followup.send(view=await get_tutorial_view(message.user.id), ephemeral=True)
    elif not person.aura_tutorial_seen and any(a != " " for a in person.cat_auras):
        await message.followup.send(
            f"""{get_emoji("nicecat_r")} __You unlocked a Cat Aura!__
Your cats gain cosmetic auras once you collect a bunch of them, to be specific:
- {get_emoji("yellow")} Yellow aura: have atleast 2% of all cats of that type in the server
- {get_emoji("cyan")} Cyan aura: atleast 4% of cats of type
- {get_emoji("pink")} Pink aura: atleast 7% of cats of type
- {get_emoji("red")} Red aura: have the most of that cat out of anyone in the server
- {get_emoji("rainbow")} Rainbow aura: *very* small chance to unlock when catching that cat
For example, if there is a total of 100,000 Fine cats in your server, you will need to own atleast 2,000 for Yellow, 4,000 for Cyan, and 7,000 for Pink auras.
""",
            ephemeral=True,
        )
        person.aura_tutorial_seen = True
        await person.save()


@bot.tree.command(description="Get a link which embeds to your Cat Bot profile in any server!")
async def shareprofile(message: discord.Interaction):
    assert message.guild is not None
    profile = await Profile.get_or_create(user_id=message.user.id, guild_id=message.guild.id)
    profile.sharing_enabled = True
    await profile.save()
    await message.response.send_message(f"https://catbot.link/{profile.id}", ephemeral=True)


async def rain_recovery_loop(channel: Channel) -> None:
    log_stats("rain_start", {"cats": str(channel.cat_rains)})
    while True:
        await asyncio.sleep(5)
        await channel.refresh_from_db()
        if channel.cat_rains <= 0:
            break
        if channel.cat_rains and not channel.cat and time.time() - channel.rain_should_end > 5:
            await spawn_cat(channel.channel_id)
            channel.cat_rains -= 1
            await channel.save()
            await announce_rain_remaining(channel.channel_id, channel.cat_rains)


def build_rain_summary_view(text: str, starter_id: int, guild_id: int, thankable: bool) -> LayoutView:
    view = LayoutView(timeout=VIEW_TIMEOUT if thankable else 1)
    view.add_item(TextDisplay(text))
    if not thankable:
        return view

    thanked: set[int] = set()
    button = Button(label="Thanks! (0)", style=ButtonStyle.blurple, emoji="💖")

    async def thank(interaction: discord.Interaction) -> None:
        if starter_id and interaction.user.id == starter_id:
            await interaction.response.send_message("you can't thank yourself!", ephemeral=True)
            return
        if interaction.user.id in thanked:
            await interaction.response.send_message("you already said thanks!", ephemeral=True)
            return
        thanked.add(interaction.user.id)
        button.label = f"Thanks! ({len(thanked)})"
        await interaction.response.edit_message(view=view)

        if not starter_id:
            return
        try:
            u = await Profile.get_or_create(user_id=starter_id, guild_id=guild_id)
            u.rain_thanks += 1
            await u.save()
        except Exception:
            pass

    button.callback = thank
    view.add_item(ActionRow(button))
    return view


async def rain_end(message: discord.Message, channel: Channel, force_summary: dict) -> None:
    assert isinstance(message.channel, GuildMessageable)
    try:
        for _ in range(3):
            await message.channel.send("# :bangbang: cat rain has ended")
            await asyncio.sleep(0.3)
    except Exception:
        pass

    guild = await bot.fetch_guild(get_guild_id(message))

    lock_success = False
    unlock_info = None
    if not isinstance(message.channel, discord.Thread):
        try:
            assert bot.user is not None
            api_channel = await guild.fetch_channel(message.channel.id)
            me = await guild.fetch_member(bot.user.id)
            default_role = await guild.fetch_role(guild.id)

            assert not isinstance(api_channel, discord.Thread)
            current_perm = api_channel.overwrites_for(bot.user).send_messages

            await asyncio.gather(
                api_channel.set_permissions(default_role, send_messages=False),
                api_channel.set_permissions(me, send_messages=True),
            )

            lock_success = True
            unlock_info = (api_channel, default_role, current_perm)
        except Exception:
            pass

    def schedule_unlock(delay: float) -> None:
        if unlock_info is None:
            return
        api_channel, default_role, current_perm = unlock_info

        async def wait_and_unlock():
            await asyncio.sleep(delay)
            await api_channel.set_permissions(default_role, send_messages=current_perm)

        bot.loop.create_task(wait_and_unlock())

    # rain summary
    try:
        if not (rain_server := force_summary):
            if channel.channel_id not in config.rain_starter or channel.channel_id not in config.cat_cought_rain:
                schedule_unlock(10)
                return
            rain_server = config.cat_cought_rain[channel.channel_id]

        pack_names = ["Wooden", "Stone", "Bronze", "Silver", "Gold", "Platinum", "Diamond", "Celestial"]
        thing_values = CAT_VALUES | {p["name"]: p["totalvalue"] for p in data.pack_data if p["name"] in pack_names}
        rain_packs = []
        rain_cats = []

        for key in rain_server:
            if key in cattypes:
                rain_cats.append(key)
            if key in pack_names:
                rain_packs.append(key)

        funny_cat_emojis = {k: get_short_emoji(k.lower() + "cat") for k in rain_cats}
        funny_pack_emojis = {k: get_short_emoji(k.lower() + "pack") for k in rain_packs}
        funny_aura_emojis = (
            {k + "y": get_short_emoji(k.lower() + "cat_y") for k in rain_cats}
            | {k + "c": get_short_emoji(k.lower() + "cat_c") for k in rain_cats}
            | {k + "p": get_short_emoji(k.lower() + "cat_p") for k in rain_cats}
            | {k + "r": get_short_emoji(k.lower() + "cat_r") for k in rain_cats}
            | {k + "a": get_short_emoji(k.lower() + "cat_a") for k in rain_cats}
        )

        funny_emojis = funny_cat_emojis | funny_pack_emojis | funny_aura_emojis

        reverse_mapping = {}

        for thing_type, user_ids in rain_server.items():
            if thing_type == "_auras":
                continue
            for user_id in user_ids:
                if user_id not in reverse_mapping:
                    reverse_mapping[user_id] = []
                reverse_mapping[user_id].append(thing_type)

        schedule_unlock(max(10, len(reverse_mapping) * 2))

        starter_id = config.rain_starter.get(channel.channel_id, 0)
        rainbow_unlocks = rain_server.get("_auras", {})
        evil_types = []
        epic_fail = False
        thingtypes = sorted(cattypes + pack_names, key=lambda t: thing_values[t])
        for cat_type in thingtypes:
            part_one = "## Rain Summary\n"

            for user_id, cat_types in sorted(reverse_mapping.items(), key=lambda item: len(item[1]), reverse=True):
                uid = "".join(ch for ch in str(user_id) if ch.isdigit())
                profile = await Profile.get_or_create(user_id=int(uid), guild_id=guild.id)
                aura_suffixes = {cattypes[k]: v.strip() for k, v in enumerate(profile.cat_auras)}
                show_cats = ""
                shortened_types = False
                cat_types.sort(key=lambda x: thing_values[x])
                pack_amount = 0
                for cat_type_two in cat_types:
                    if cat_type_two in pack_names:
                        pack_amount += 1
                    if cat_type_two in evil_types:
                        shortened_types = True
                        continue
                    show_cats += funny_emojis[cat_type_two + aura_suffixes.get(cat_type_two, "")]
                if show_cats != "":
                    if shortened_types:
                        show_cats = ": ..." + show_cats
                    else:
                        show_cats = ": " + show_cats
                starter = str(config.rain_starter[channel.channel_id]).strip()
                if len(starter) > 10 and starter in str(user_id).strip():
                    part_one += "☔ "
                disambig = f"({len(cat_types)})"
                if pack_amount:
                    disambig = f"({len(cat_types) - pack_amount} {get_emoji('finecat')}, {pack_amount} {get_emoji('woodenpack')})"
                if rainbow_unlocks.get(user_id, []):
                    aura_note = f"; 🔓{''.join(rainbow_unlocks[user_id])}"
                else:
                    aura_note = ""
                part_one += f"{user_id} {disambig}{show_cats}{aura_note}\n"

            if not lock_success and not epic_fail:
                part_one += "-# 💡 Cat Bot will automatically lock the channel for a few seconds after a rain if you give it `Manage Permissions`"

            if len(part_one) > 4000:
                evil_types.append(cat_type)
                epic_fail = True
                continue

            parts = [part_one]

            if epic_fail:
                part_two = ""
                for cat_type in cattypes + pack_names:
                    if cat_type not in rain_server or len(rain_server[cat_type]) == 0:
                        continue
                    if len(rain_server[cat_type]) > 5:
                        part_two += f"{funny_emojis[cat_type]} *{len(rain_server[cat_type])} catches*\n"
                    else:
                        part_two += f"{funny_emojis[cat_type]} {' '.join(rain_server[cat_type])}\n"

                if not lock_success:
                    part_two += "-# 💡 Cat Bot will automatically lock the channel for a few seconds after a rain if you give it `Manage Permissions`"

                parts.append(part_two)

            parts = [rain_msg for rain_msg in parts if ":i:" in rain_msg]
            for i, rain_msg in enumerate(parts):
                # this is to bypass character limit up to 4k
                v = build_rain_summary_view(rain_msg, starter_id, guild.id, i == len(parts) - 1)
                try:
                    await message.channel.send(view=v)
                except Exception:
                    pass

            break

        del config.cat_cought_rain[channel.channel_id]
        del config.rain_starter[channel.channel_id]
    except discord.Forbidden:
        pass


@bot.tree.command(description="its raining cats")
@discord.app_commands.describe(minutes="If specified, starts a rain, skipping the embed")
async def rain(message: discord.Interaction, minutes: int | None = None):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)
    user = await User.get_or_create(user_id=message.user.id)
    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    server = await Server.get_or_create(server_id=message.guild.id)

    # this is the silly popup when you click the button
    class RainModal(Modal):
        def __init__(self):
            super().__init__(
                title="Start a Cat Rain!",
                timeout=VIEW_TIMEOUT,
            )

            self.input = TextInput(
                min_length=1,
                max_length=5,
                label="Duration in minutes",
                style=discord.TextStyle.short,
                required=True,
                placeholder="2",
            )
            self.add_item(self.input)

        async def on_submit(self, interaction: discord.Interaction) -> None:
            try:
                duration = int(self.input.value)
            except Exception:
                await interaction.response.send_message("number pls", ephemeral=True)
                return
            await do_rain(interaction, duration, False)

    async def do_rain(interaction: discord.Interaction, rain_length: int, anon: bool) -> None:
        # i LOOOOVE checks
        assert interaction.guild is not None
        assert isinstance(interaction.channel, GuildMessageable)
        await server.refresh_from_db()

        if not server.do_rain:
            await interaction.response.send_message("rain is disabled in this server.", ephemeral=True)
            return

        if rain_length < 1:
            await interaction.response.send_message("last time i checked weather can not change for a negative amount of time", ephemeral=True)
            return

        async with transaction() as conn:
            user = await User.get_or_create(conn, user_id=interaction.user.id)
            profile = await Profile.get_or_create(conn, guild_id=interaction.guild.id, user_id=interaction.user.id)

            if not user.rain_minutes:
                user.rain_minutes = 0

            if rain_length > user.rain_minutes + profile.rain_minutes or user.rain_minutes < 0:
                await interaction.response.send_message(
                    "you dont have enough rain! buy some more [here](<https://catbot.shop>)",
                    ephemeral=True,
                )
                return

            channel_row = await conn.fetchrow("SELECT * FROM channel WHERE channel_id = $1 FOR UPDATE", interaction.channel.id)
            if not channel_row:
                await interaction.response.send_message("please run this in a setupped channel.", ephemeral=True)
                return
            channel = Channel(channel_row, connection=conn)

            if channel.cat:
                await interaction.response.send_message("please catch the cat in this channel first.", ephemeral=True)
                return

            if channel.cat_rains > 0:
                await interaction.response.send_message("there is already a rain running!", ephemeral=True)
                return

            profile.rain_minutes_started += rain_length
            channel.cat_rains = rain_length * 22
            channel.yet_to_spawn = 0
            if profile.rain_minutes:
                if rain_length > profile.rain_minutes:
                    user.rain_minutes -= rain_length - profile.rain_minutes
                    profile.rain_minutes = 0
                else:
                    profile.rain_minutes -= rain_length
            else:
                user.rain_minutes -= rain_length
            await channel.save()
            await user.save()
            await profile.save()

        try:
            starter = interaction.user.mention if not anon else "Anonymous"
            await interaction.response.send_message(f"{rain_length:,}m cat rain was started by {starter}!")
            ch = bot.get_partial_messageable(config.RAIN_CHANNEL_ID)
            await ch.send(f"{interaction.user.id} started {rain_length}m rain in {interaction.channel.id} ({user.rain_minutes} left)")
        except Exception:
            pass

        config.cat_cought_rain[channel.channel_id] = {}
        config.rain_starter[channel.channel_id] = interaction.user.id if not anon else 0
        await spawn_cat(interaction.channel.id)
        await rain_recovery_loop(channel)

    async def rain_modal(interaction: discord.Interaction) -> None:
        modal = RainModal()
        await interaction.response.send_modal(modal)

    button = Button(
        emoji="☔",
        label="Rain!" + (" (disabled by server)" if not server.do_rain else ""),
        style=ButtonStyle.blurple,
        disabled=not server.do_rain,
    )

    server_rains = ""
    server_minutes = profile.rain_minutes
    if server_minutes > 0:
        server_rains = f" (+**{server_minutes:,}** bonus {plural('minute', server_minutes)})"
    balance_line = f"You currently have **{user.rain_minutes:,}** {plural('minute', user.rain_minutes)} of rains!{server_rains}"

    if minutes is not None:
        try:
            minutes = int(minutes)
        except Exception:
            await message.response.send_message("number pls", ephemeral=True)
            return

        button2 = Button(label="Rain Anonymously", disabled=not server.do_rain)

        async def confirm_rain(interaction: discord.Interaction) -> None:
            await message.delete_original_response()
            await do_rain(interaction, minutes, False)

        async def confirm_anon(interaction: discord.Interaction) -> None:
            await message.delete_original_response()
            await do_rain(interaction, minutes, True)

        view = View(timeout=VIEW_TIMEOUT)
        button.callback = confirm_rain
        button2.callback = confirm_anon
        view.add_item(button)
        view.add_item(button2)
        await message.response.send_message(f"Are you sure you want to start a {minutes}m Cat Rain?\n-# {balance_line}", view=view, ephemeral=True)
        return

    button.callback = rain_modal

    shopbutton = Button(emoji="🛒", label="Store", url="https://catbot.shop")

    view = LayoutView(timeout=VIEW_TIMEOUT)
    embed = Container(
        "## ☔ Cat Rains",
        "Cat Rains are power-ups which spawn cats super fast for a limited amounts of time in a channel of your choice.",
        """You can get those by buying them at our [store](<https://catbot.shop>) or by winning them in an event.
This bot is developed by a single person so buying one would be very appreciated.
As a bonus, you will get access to `/supporter` commands!
- 1 Rain Minute = 22 cats
- Fastest times are not saved during rains.
- Late catching time is reduced to 1 second.
- Bonus cats are +1 instead of minigame.""",
        "===",
        balance_line,
        ActionRow(button, shopbutton),
    )

    if message.type == discord.InteractionType.application_command:
        view.add_item(embed)
        await message.response.send_message(view=view)
    else:
        view.add_item(await nav_row(profile, "🎒"))
        view.add_item(await inventory_row(profile, "☔"))
        view.add_item(embed)
        await message.response.edit_message(view=view)


if config.DONOR_CHANNEL_ID:

    @supporter_group.command(description="Get a cosmetic custom cat! (non-tradeable, doesn't count towards anything)")
    @discord.app_commands.describe(
        name='The name of your custom cat. ("None" to remove)',
        image="Static/animated GIF, PNG, JPEG, WEBP, AVIF below 256 KB. Static images will be auto-compressed.",
        amount="The amount of your custom cat you want.",
    )
    async def customcat(message: discord.Interaction, name: str | None = None, image: discord.Attachment | None = None, amount: int | None = None):
        global emojis
        assert message.guild is not None
        user = await User.get_or_create(user_id=message.user.id)
        if not user.premium:
            await message.response.send_message(
                "👑 This feature is supporter-only!\nBuy anything from Cat Bot Store to unlock custom cats!\n<https://catbot.shop>",
                ephemeral=True,
            )
            return

        if image and image.content_type not in ["image/png", "image/jpeg", "image/gif", "image/webp", "image/avif"]:
            await message.response.send_message("Invalid file type! Please upload a PNG, JPEG, GIF, WebP, or AVIF image.", ephemeral=True)
            return

        if name and len(name) > 20:
            await message.response.send_message("Name must be 20 characters or less.", ephemeral=True)
            return

        log_stats("custom_cat_change")

        em_name = str(user.user_id) + "cat"

        if name:
            user.custom = name if name.lower() != "none" else ""
        if amount:
            user.custom_num = amount
        if image:
            if message.user.id in customcatcooldown:
                await message.response.send_message("You can only upload a new custom cat image every 5 minutes.", ephemeral=True)
                return
            customcatcooldown.add(message.user.id)
            try:
                emojiss = {emoji.name: emoji for emoji in await bot.fetch_application_emojis()}
                if em_name in emojiss:
                    await emojiss[em_name].delete()
                data = await image.read()

                if image.content_type != "image/gif":
                    # resize
                    img = Image.open(io.BytesIO(data))
                    img.thumbnail((128, 128))
                    with io.BytesIO() as image_binary:
                        img.save(image_binary, format="PNG")
                        image_binary.seek(0)
                        data = image_binary.getvalue()

                # upload emoji
                new_em = await bot.create_application_emoji(name=em_name, image=data)
                emojiss[em_name] = new_em

                # delete older emoji
                if len(emojiss) > 1950:
                    cut_count = len(emojiss) - 1950
                    async for emo_user in User.limit(["user_id"], "custom_image != '' ORDER BY last_inventory_view ASC"):
                        uid = emo_user.user_id
                        if uid == user.user_id or f"{uid}cat" not in emojiss:
                            continue
                        await emojiss[f"{uid}cat"].delete()
                        del emojiss[f"{uid}cat"]
                        cut_count -= 1
                        if cut_count <= 0:
                            break

                # reupload image
                channeley = bot.get_partial_messageable(config.DONOR_CHANNEL_ID)
                file = discord.File(io.BytesIO(data))
                if "." in image.filename:
                    ext = image.filename[image.filename.rfind(".") :]
                    file.filename = "i" + ext
                else:
                    file.filename = "i"
                msg = await channeley.send(file=file)
                user.custom_image = msg.attachments[0].url
                user.last_inventory_view = int(time.time())

                # update emojis list
                emojis = {k: str(v) for k, v in emojiss.items()}
                try:
                    async with await anyio.open_file("config/emojis_cache.json", "w", encoding="utf-8") as f:
                        await f.write(json.dumps(emojis))
                except Exception:
                    pass
            except Exception:
                await message.response.send_message("Error creating emoji. Make sure your image is valid and below 256KB.", ephemeral=True)
                return
        await user.save()
        embedVar, _ = await gen_inventory(message.guild.id, message.user, None)
        view = LayoutView(timeout=1)
        view.add_item(TextDisplay("Success! Here is a preview:"))
        view.add_item(embedVar)
        await message.response.send_message(view=view, ephemeral=True)

    @supporter_group.command(description="Bless random Cat Bot users with doubled cats!")
    async def bless(message: discord.Interaction):
        user = await User.get_or_create(user_id=message.user.id)
        do_edit = False

        if user.blessings_enabled and user.username != message.user.name:
            user.username = message.user.name
            await user.save()

        async def toggle_bless(interaction: discord.Interaction) -> None:
            if interaction.user.id != message.user.id:
                await do_funny(interaction)
                return
            nonlocal do_edit, user
            do_edit = True
            await user.refresh_from_db()
            if not user.premium:
                return
            user.blessings_enabled = not user.blessings_enabled
            user.username = message.user.name
            await user.save()
            await _get_pool().execute("REFRESH MATERIALIZED VIEW CONCURRENTLY user_sums_mv;")
            await regen(interaction)

        async def toggle_anon(interaction: discord.Interaction) -> None:
            if interaction.user.id != message.user.id:
                await do_funny(interaction)
                return
            nonlocal do_edit, user
            do_edit = True
            await user.refresh_from_db()
            user.blessings_anonymous = not user.blessings_anonymous
            await user.save()
            await regen(interaction)

        async def regen(interaction: discord.Interaction) -> None:
            if user.blessings_anonymous:
                blesser = "💫 Anonymous Supporter"
            else:
                blesser = f"{user.emoji or '💫'} {message.user.name}"

            user_bless_chance = user.rain_minutes_bought * 0.0001
            global_bless_chance = await _get_pool().fetchval("SELECT sum_blessing_minutes FROM user_sums_mv;") * 0.0001

            view = View(timeout=VIEW_TIMEOUT)
            if not user.premium:
                bbutton = Button(label="Supporter Required!", url="https://catbot.shop", emoji="👑")
            else:
                bbutton = Button(
                    emoji="🌟",
                    label=f"{'Disable' if user.blessings_enabled else 'Enable'} Blessings",
                    style=ButtonStyle.red if user.blessings_enabled else ButtonStyle.green,
                )
                bbutton.callback = toggle_bless

            view = LayoutView(timeout=VIEW_TIMEOUT)
            container = Container(
                "## :stars: Cat Blessings",
                (
                    "When enabled, random Cat Bot users will have their cats blessed by you - and their catches will be doubled! "
                    "Your bless chance increases by *0.0001%* per minute of rain bought."
                ),
                "===",
                f"""Cats you blessed: **{user.cats_blessed:,}**
Your bless chance is **{user_bless_chance:.4f}%**
Global bless chance is **{global_bless_chance:.4f}%**""",
                "===",
                Section(bbutton, f"Your blessings are currently **{'enabled' if user.blessings_enabled else 'disabled'}**."),
            )

            if user.premium:
                abutton = Button(
                    emoji="🕵️",
                    label=f"{'Disable' if user.blessings_anonymous else 'Enable'} Anonymity",
                    style=ButtonStyle.red if user.blessings_anonymous else ButtonStyle.green,
                )
                abutton.callback = toggle_anon

                container.add_item(Section(abutton, f"{'' if user.blessings_enabled else '*(disabled)* '}{blesser} blessed your catch and it got doubled!"))

            view.add_item(container)

            if do_edit:
                await interaction.response.edit_message(view=view)
            else:
                await interaction.response.send_message(view=view)

        await regen(message)

    @supporter_group.command(description="Customize your profile!")
    @discord.app_commands.rename(provided_emoji="emoji")
    @discord.app_commands.describe(
        color="Color for your profile in hex form (e.g. #6E593C)",
        provided_emoji="A default Discord emoji to show near your username.",
        image="A square image to show in top-right corner of your profile.",
    )
    async def editprofile(
        message: discord.Interaction,
        color: str | None = None,
        provided_emoji: str | None = None,
        image: discord.Attachment | None = None,
    ):
        assert message.guild is not None
        if not config.DONOR_CHANNEL_ID:
            return

        user = await User.get_or_create(user_id=message.user.id)
        if not user.premium:
            await message.response.send_message(
                "👑 This feature is supporter-only!\nBuy anything from Cat Bot Store to unlock profile customization!\n<https://catbot.shop>"
            )
            return

        if provided_emoji and discord_emoji.to_discord(provided_emoji.strip(), get_all=False, put_colons=False):
            user.emoji = provided_emoji.strip()

        if color and (match := re.search(r"^#(?:[0-9a-fA-F]{3}){1,2}$", color)):
            user.color = match.group(0)
        if image and image.content_type in ["image/png", "image/jpeg", "image/gif", "image/webp"]:
            # reupload image
            channeley = bot.get_partial_messageable(config.DONOR_CHANNEL_ID)
            file = await image.to_file()
            if "." in file.filename:
                ext = file.filename[file.filename.rfind(".") :]
                file.filename = "i" + ext
            else:
                file.filename = "i"
            msg = await channeley.send(file=file)
            user.image = msg.attachments[0].url
        await user.save()
        embedVar, _ = await gen_inventory(message.guild.id, message.user, None)
        view = LayoutView(timeout=1)
        view.add_item(TextDisplay("Success! Here is a preview:"))
        view.add_item(embedVar)
        await message.response.send_message(view=view)


PACK_INDEX = {pack["name"]: i for i, pack in enumerate(data.pack_data)}


def apply_pack_rewards(profile: Profile, cats: dict[str, int], extras: dict[str, int], upgrades: int, opened: int) -> None:
    for cat_type, cat_amount in cats.items():
        if cat_amount:
            profile[f"cat_{cat_type}"] += cat_amount
    for key, amount in extras.items():
        profile[key] += amount
    profile.pack_upgrades += upgrades
    profile.packs_opened += opened


async def grant_pack_aches(interaction: discord.Interaction, profile: Profile, *, upgrades: int = 0, has_fail: bool = False) -> None:
    await achemb(interaction, "packer", "followup")
    if has_fail:
        await achemb(interaction, "failed", "followup")
    if profile.packs_opened >= 25:
        await achemb(interaction, "super_packer", "followup")
    if upgrades >= 5:
        await achemb(interaction, "lucky_packy", "followup")


def scratch_emoji(item: str) -> str:
    return get_emoji("1rain" if item == "1m Rain" else f"{item.lower()}pack")


async def start_scratch_game(
    interaction: discord.Interaction,
    user: Profile,
    owner: discord.abc.User | discord.Member,
    *,
    finish_view: Callable[[LayoutView, Profile], Awaitable[None]] | None = None,
    on_complete: Callable[[discord.Interaction], Awaitable[None]] | None = None,
) -> bool:
    async with transaction() as conn:
        profile = await Profile.get_or_create(conn, guild_id=user.guild_id, user_id=user.user_id)
        if profile.pack_lucky < 1 or "Lucky" in profile.locked_packs:
            return False

        log_stats("pack_open", {"pack": "Lucky"})

        opts = data.scratch_opts.copy()
        random.shuffle(opts)

        # the entire minigame is actually a lie whoopsie daisy!!!
        # this is solely so people who fall asleep midgame wont lose on rewards
        picks = opts[:10]
        winnings = ["Winnings:"]
        profile.pack_lucky -= 1
        profile.packs_opened += 1
        for opt in set(opts):
            amount = picks.count(opt) // 2
            if amount == 0:
                continue
            winnings.append(f"{scratch_emoji(opt)} x{amount}")
            if opt == "1m Rain":
                profile.rain_minutes += amount
            else:
                profile[pack_field(opt)] += amount
        await profile.save()
    await user.refresh_from_db()

    positions: dict[str, list[int]] = {}
    for i, x in enumerate(picks):
        positions.setdefault(x, []).append(i)

    pairs = {}
    for idxs in positions.values():
        for i in range(0, len(idxs) - 1, 2):
            a, b = idxs[i], idxs[i + 1]
            pairs[a] = b
            pairs[b] = a

    move_spaces: list[int] = []

    async def scratch_spot(interaction: discord.Interaction) -> None:
        if not interaction.custom_id or interaction.user != owner:
            await do_funny(interaction)
            return
        spot = int(interaction.custom_id)
        if len(move_spaces) < 10 and spot not in move_spaces:
            move_spaces.append(spot)
        await refresh_board(interaction)

    async def refresh_board(interaction: discord.Interaction) -> None:
        nonlocal move_spaces
        view = LayoutView(timeout=VIEW_TIMEOUT)
        buttons = []
        empty_idx = 10
        if len(move_spaces) > 10:
            move_spaces = move_spaces[:10]
        done = len(move_spaces) == 10
        for i in range(25):
            if i in move_spaces:
                move_number = move_spaces.index(i)
                matched = move_number in pairs and len(move_spaces) > pairs[move_number]
                buttons.append(
                    Button(
                        emoji=scratch_emoji(picks[move_number]),
                        style=ButtonStyle.green if matched else ButtonStyle.blurple,
                        disabled=True,
                    )
                )
                continue
            if done:
                buttons.append(Button(emoji=scratch_emoji(opts[empty_idx]), disabled=True, style=ButtonStyle.gray))
                empty_idx += 1
            else:
                button = Button(emoji=get_emoji("empty"), custom_id=str(i), style=ButtonStyle.gray)
                button.callback = scratch_spot
                buttons.append(button)

        view.add_item(TextDisplay("\n".join(winnings) if done else f"Clicks remaining: {10 - len(move_spaces)}"))
        for i in range(0, 25, 5):
            view.add_item(ActionRow(*buttons[i : i + 5]))

        if done:
            await user.refresh_from_db()
            if finish_view:
                await finish_view(view, user)
            else:
                again = Button(
                    label=f"Scratch! ({user.pack_lucky})",
                    style=ButtonStyle.green,
                    disabled=user.pack_lucky == 0,
                )

                async def scratch_again(interaction: discord.Interaction) -> None:
                    if interaction.user != owner:
                        await do_funny(interaction)
                        return
                    if not await start_scratch_game(interaction, user, owner):
                        await interaction.response.send_message("You have no unlocked Lucky packs!", ephemeral=True)

                again.callback = scratch_again
                view.add_item(ActionRow(again))

        await interaction.response.edit_message(view=view)

        if done:
            await grant_pack_aches(interaction, user)
            if on_complete:
                await on_complete(interaction)

    await refresh_board(interaction)
    return True


@bot.tree.command(description="View and open packs")
async def packs(message: discord.Interaction):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)

    open_at_once = 1
    packs_message: discord.Message | None = None
    guild_id = message.guild.id
    user_id = message.user.id
    user = await Profile.get_or_create(guild_id=guild_id, user_id=user_id)
    global_user = await User.get_or_create(user_id=user_id)

    # lucky pack is interactive, so it is excluded from bulk open
    interactive_packs = {"Lucky"}

    pack_emojis = "".join(get_emoji(i["name"].lower() + "pack") for i in data.pack_data if not i["special"])
    description = (
        f"There are 8 types of packs: {pack_emojis}. When opening a pack, there is a **30% chance** it upgrades to the next tier, "
        f"then another 30% for another upgrade... That means even a {get_emoji('woodenpack')} can upgrade all the way to "
        f"{get_emoji('celestialpack')} if you get lucky enough."
    )

    async def process_pack_opening(pack_types: set[str] | None = None, max_packs: int | None = None) -> tuple[Container | None, int, bool]:
        async with transaction() as conn:
            profile = await Profile.get_or_create(conn, guild_id=guild_id, user_id=user_id)
            locked_packs = set(profile.locked_packs)

            total_packs = sum(
                profile[pack_field(pack["name"])]
                for pack in data.pack_data
                if pack["name"] not in interactive_packs and pack["name"] not in locked_packs and (pack_types is None or pack["name"] in pack_types)
            )
            if max_packs is not None:
                total_packs = min(total_packs, max_packs)
            if total_packs < 1:
                return None, 0, False

            pack_results: list[str] = []
            reward_results: list[str] = []
            cats_received = {cat: 0 for cat in cattypes}
            extras_received: dict[str, int] = {}
            total_upgrades = 0
            opened_packs = 0
            highest_upgrades = 0
            has_fails = False

            for level, pack_data in enumerate(data.pack_data):
                if opened_packs >= total_packs:
                    break
                pack_name = pack_data["name"]
                if pack_name in interactive_packs or pack_name in locked_packs or (pack_types is not None and pack_name not in pack_types):
                    continue
                pack_id = pack_field(pack_name)
                amount_to_open = min(profile[pack_id], total_packs - opened_packs)
                if amount_to_open < 1:
                    continue

                log_stats("pack_open", {"pack": pack_name})
                pack_results.append(f"{amount_to_open:,}x {get_short_emoji(pack_name.lower() + 'pack')}")
                for _ in range(amount_to_open):
                    chosen_type, cat_amount, ups, reward, extras = get_pack_rewards(level, is_single=False)
                    assert isinstance(reward, str)
                    for key, amount in extras.items():
                        extras_received[key] = extras_received.get(key, 0) + amount
                    total_upgrades += ups
                    highest_upgrades = max(highest_upgrades, ups)
                    reward_results.append(reward)
                    cats_received[chosen_type] += cat_amount
                    has_fails = has_fails or (chosen_type == "Fine" and cat_amount == 1)

                profile[pack_id] -= amount_to_open
                opened_packs += amount_to_open

            apply_pack_rewards(profile, cats_received, extras_received, total_upgrades, opened_packs)
            await profile.save()

        await user.refresh_from_db()

        pack_list = "**" + ", ".join(pack_results) + "**"
        reward_list = "\n".join(reward_results)
        title = f"## Opened {opened_packs:,} {plural('pack', opened_packs)}!"
        if len(reward_list) > 3995 - len(title) - len(pack_list):
            summary_lines = [f"{get_emoji(cat.lower() + 'cat')} x{cats_received[cat]:,}" for cat in cattypes if cats_received[cat] > 0]
            if extras_received.get("pack_lucky"):
                summary_lines.append(f"{get_emoji('luckypack')} x{extras_received['pack_lucky']:,}")
            if extras_received.get("rain_minutes"):
                summary_lines.append(f"☔ {extras_received['rain_minutes']:,}m")
            reward_list = "\n".join(summary_lines)

        return Container(title, f"{pack_list}\n\n{reward_list}"), highest_upgrades, has_fails

    async def ask_bulk(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        async def do_it(interaction: discord.Interaction) -> None:
            item = modal.find_item(67)
            assert isinstance(item, discord.ui.Select)
            await open_all_packs(interaction, set(item.values))

        await user.refresh_from_db()
        modal = Modal(title="Bulk Open Packs")
        options = []
        for pack in sorted(data.pack_data, key=lambda pack: pack["special"]):
            pack_name = pack["name"]
            if pack_name in interactive_packs or pack_name in user.locked_packs:
                continue
            pack_count = user[pack_field(pack_name)]
            if pack_count < 1:
                continue

            options.append(
                discord.SelectOption(
                    emoji=get_emoji(pack_name.lower() + "pack"),
                    label=f"{pack_name} ({pack_count:,})",
                    default=not pack["special"],
                    value=pack_name,
                )
            )
        if not options:
            await interaction.response.send_message("u have no packs", ephemeral=True)
            return
        modal.add_item(
            discord.ui.Label(
                text="Choose pack types to open",
                description="This will open *all* packs of the selected types.",
                component=discord.ui.Select(options=options, id=67, min_values=1, max_values=len(options)),
            )
        )
        modal.on_submit = do_it
        await interaction.response.send_modal(modal)

    def gen_buttons(profile: Profile) -> tuple[list[ActionRow], int]:
        buttons = []
        total_packs = 0
        bulkable_packs = 0
        available_packs = [pack for pack in data.pack_data if profile[pack_field(pack["name"])] >= 1]
        available_packs.sort(key=lambda pack: pack["name"] in profile.locked_packs)
        for pack in available_packs:
            pack_name = pack["name"]
            pack_count = profile[pack_field(pack_name)]

            locked = pack_name in profile.locked_packs
            if locked:
                style = ButtonStyle.gray
            elif is_exclusive_pack(pack):
                style = ButtonStyle.red
            elif pack["special"]:
                style = ButtonStyle.green
            else:
                style = ButtonStyle.blurple
            button = Button(
                emoji=get_emoji(pack_name.lower() + "pack"),
                label=f"{pack_name} ({pack_count:,})",
                style=style,
                custom_id=pack_name,
                disabled=locked,
            )
            button.callback = open_pack
            buttons.append(button)
            total_packs += pack_count
            if pack_name not in interactive_packs and not locked:
                bulkable_packs += pack_count
        if total_packs == 0:
            buttons.append(Button(label="No packs left!", disabled=True))
        if bulkable_packs >= 5:
            button = Button(label="Bulk Open", style=ButtonStyle.gray)
            button.callback = ask_bulk
            buttons.append(button)

        rows = [ActionRow(*buttons[i : i + 4]) for i in range(0, len(buttons), 4)]
        return rows, total_packs

    async def pack_result_view(container: Container, *, force_back: bool = False) -> LayoutView:
        buttons, total_packs = gen_buttons(user)
        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(await nav_row(user, "🎒"))
        view.add_item(await inventory_row(user, "goldpack"))
        container.add_item(Separator())
        for row in buttons:
            container.add_item(row)
        view.add_item(container)
        if force_back or total_packs:
            back_button = Button(label="Back", style=ButtonStyle.primary, emoji="⬅️")
            back_button.callback = go_back
            view.add_item(ActionRow(back_button))
        return view

    def get_pack_rewards(level: int, is_single: bool = True) -> tuple[str, int, int, str | list[str], dict[str, int]]:
        # roll outcome first, then format single-open frames or a bulk one-liner
        path: list[str] = [data.pack_data[level]["name"]]
        upgrades = 0
        extras: dict[str, int] = {}
        pumpkin_face: str | None = None

        if path[0] == "Pumpkin":
            is_trick = random.random() < 0.5
            pumpkin_face = "😈 Trick" if is_trick else "😋 Treat"
            table = data.pumpkin_trick if is_trick else data.pumpkin_treat
            reward_kind, reward_value, _ = random.choices(table, weights=[row[2] for row in table], k=1)[0]

            if reward_kind != "pack":
                fine_emoji = get_aura_emoji("Fine", user.cat_auras, short=True)
                if reward_kind == "cats":
                    cat_amount, short_text, long_text = 5, f"{fine_emoji} 5", f"{fine_emoji} 5 Fine cats"
                elif reward_kind == "pack_lucky":
                    extras["pack_lucky"] = 1
                    cat_amount, short_text, long_text = 0, f"{get_emoji('luckypack')} 1", f"a {get_emoji('luckypack')} Lucky pack"
                else:
                    extras["rain_minutes"] = 1
                    cat_amount, short_text, long_text = 0, "☔ 1m", "☔ 1 minute of rain"

                pumpkin_emoji = get_short_emoji("pumpkinpack")
                if is_single:
                    frames = [f"{pumpkin_emoji} Pumpkin\n"]
                    spin_start = random.randint(0, 1)
                    faces = ["😈 Trick", "😋 Treat"]
                    for i in range(5):
                        frames.append(f"{faces[(spin_start + i) % 2]}\nOpening {pumpkin_emoji} Pumpkin...")
                    frames.append(f"{pumpkin_face}!\nOpening {pumpkin_emoji} Pumpkin...\n\nYou got {long_text}!")
                    return "Fine", cat_amount, 0, frames, extras
                return "Fine", cat_amount, 0, f"{pumpkin_emoji} -> {pumpkin_face.split()[0]} -> {short_text}", extras

            level = PACK_INDEX[reward_value]
            path.append(reward_value)
            upgrades = 1

        first_boost = 1
        if data.pack_data[level]["special"]:
            upgrade_chance = 70
            while data.pack_data[level + first_boost]["special"]:
                first_boost += 1
        elif data.pack_data[level]["name"] == "Celestial":
            upgrade_chance = 0
        else:
            upgrade_chance = 30

        while random.uniform(1, 100) <= upgrade_chance:
            level += first_boost
            first_boost = 1
            upgrades += 1
            path.append(data.pack_data[level]["name"])
            if path[-1] == "Celestial":
                break

        rolled_type = random.choice(cattypes)
        rolled_emoji = get_aura_emoji(rolled_type, user.cat_auras, short=True)
        pre_cat_amount: float = data.pack_data[level]["value"] / CAT_VALUES[rolled_type]
        cat_amount = math.ceil(pre_cat_amount) if pre_cat_amount % 1 > random.random() else math.floor(pre_cat_amount)
        chance_pct = round(pre_cat_amount * 100, 2) if pre_cat_amount < 1 else None

        chosen_type, cat_emoji = rolled_type, rolled_emoji
        won_chance = chance_pct is not None and cat_amount == 1
        if chance_pct is not None and not won_chance:
            chosen_type = "Fine"
            cat_amount = 1
            cat_emoji = get_aura_emoji("Fine", user.cat_auras, short=True)

        def pe(name: str) -> str:
            return get_short_emoji(name.lower() + "pack")

        if not is_single:
            parts = [pe(path[0])]
            if pumpkin_face:
                parts.append(pumpkin_face.split()[0])
            parts.extend(pe(name) for name in path[1:])
            line = " -> ".join(parts)
            if chance_pct is not None:
                line += f" {chance_pct}% {rolled_emoji}? {'✅' if won_chance else '❌'} -> {cat_emoji} 1"
            else:
                line += f" {cat_emoji} {cat_amount:,}"
            return chosen_type, cat_amount, upgrades, line, extras

        frames: list[str] = []
        build = ""
        start = 0
        if pumpkin_face:
            pumpkin_emoji = pe("Pumpkin")
            frames.append(f"{pumpkin_emoji} Pumpkin\n")
            spin_start = random.randint(0, 1)
            faces = ["😈 Trick", "😋 Treat"]
            for i in range(5):
                frames.append(f"{faces[(spin_start + i) % 2]}\nOpening {pumpkin_emoji} Pumpkin...")
            frames.append(f"{pumpkin_face}!\nOpening {pumpkin_emoji} Pumpkin...")
            build = f"Upgraded from {pumpkin_emoji} Pumpkin ({pumpkin_face})!\n"
            start = 1

        for name in path[start:-1]:
            frames.append(f"{pe(name)} {name}\n" + build)
            build = f"Upgraded from {pe(name)} {name}!\n" + build

        current = f"{pe(path[-1])} {path[-1]}\n" + build
        frames.append(current)

        if chance_pct is not None:
            current += f"\n{chance_pct}% chance for a {rolled_emoji} {rolled_type} cat"
            frames.append(current)
            for dots in (".", "..", "..."):
                frames.append(current + dots)
            current = frames[-1] + ("\n✅ Success!" if won_chance else "\n❌ Fail!")
            frames.append(current)

        frames.append(current + f"\nYou got {cat_emoji} {cat_amount:,} {chosen_type} {plural('cat', cat_amount)}!")
        return chosen_type, cat_amount, upgrades, frames, extras

    async def open_pack(interaction: discord.Interaction) -> None:
        if not interaction.custom_id or interaction.user != message.user:
            await do_funny(interaction)
            return

        pack = interaction.custom_id

        if pack in user.locked_packs:
            await interaction.response.send_message("This pack is locked!", ephemeral=True)
            return

        if pack == "Lucky":

            async def after_scratch(view: LayoutView, profile: Profile) -> None:
                again = Button(
                    label=f"Scratch! ({profile.pack_lucky})",
                    style=ButtonStyle.green,
                    disabled=profile.pack_lucky == 0,
                )

                async def scratch_again(interaction: discord.Interaction) -> None:
                    if interaction.user != message.user:
                        await do_funny(interaction)
                        return
                    if not await start_scratch_game(interaction, user, message.user, finish_view=after_scratch, on_complete=advance_tutorial):
                        await interaction.response.send_message("You have no unlocked Lucky packs!", ephemeral=True)

                again.callback = scratch_again
                back_button = Button(label="Back", style=ButtonStyle.primary, emoji="⬅️")
                back_button.callback = go_back
                view.add_item(ActionRow(again, back_button))

            if not await start_scratch_game(interaction, user, message.user, finish_view=after_scratch, on_complete=advance_tutorial):
                await interaction.response.edit_message(view=await gen_main())
            return

        if open_at_once > 1:
            await open_all_packs(interaction, {pack}, open_at_once)
            return

        opened: tuple[str, int, int, list[str]] | None = None
        async with transaction() as conn:
            profile = await Profile.get_or_create(conn, guild_id=guild_id, user_id=user_id)
            if profile[pack_field(pack)] >= 1 and pack not in profile.locked_packs:
                chosen_type, cat_amount, upgrades, reward_texts, extras = get_pack_rewards(PACK_INDEX[pack])
                assert isinstance(reward_texts, list)
                apply_pack_rewards(profile, {chosen_type: cat_amount}, extras, upgrades, 1)
                profile[pack_field(pack)] -= 1
                await profile.save()
                opened = (chosen_type, cat_amount, upgrades, reward_texts)
        await user.refresh_from_db()
        if not opened:
            await interaction.response.edit_message(view=await gen_main())
            return

        chosen_type, cat_amount, upgrades, reward_texts = opened
        log_stats("pack_open", {"pack": pack})

        view = LayoutView(timeout=1)
        view.add_item(Container(f"## {reward_texts[0]}"))
        await interaction.response.edit_message(view=view)
        last_container = None
        for reward_text in reward_texts[1:]:
            await asyncio.sleep(1)
            things = reward_text.split("\n", 1)
            view = LayoutView(timeout=1)
            last_container = Container(f"## {things[0]}", things[1])
            view.add_item(last_container)
            await interaction.edit_original_response(view=view)
        await asyncio.sleep(1)

        assert last_container is not None
        await interaction.edit_original_response(view=await pack_result_view(last_container))
        await grant_pack_aches(interaction, user, upgrades=upgrades, has_fail=chosen_type == "Fine" and cat_amount == 1)
        await advance_tutorial(interaction)

    async def advance_tutorial(interaction: discord.Interaction) -> None:
        await global_user.refresh_from_db()
        if global_user.tutorial_state == 8:
            global_user.tutorial_state = 9
            await global_user.save()
            await interaction.followup.send(view=await get_tutorial_view(message.user.id), ephemeral=True)

    async def open_all_packs(interaction: discord.Interaction, pack_types: set[str] | None = None, max_packs: int | None = None) -> None:
        embed, highest_upgrades, has_fails = await process_pack_opening(pack_types, max_packs)
        if not embed:
            await interaction.response.edit_message(view=await gen_main())
            return

        view = LayoutView(timeout=1)
        view.add_item(embed)
        await interaction.response.edit_message(view=view)

        await asyncio.sleep(1)
        await interaction.edit_original_response(view=await pack_result_view(embed, force_back=True))
        await grant_pack_aches(interaction, user, upgrades=highest_upgrades, has_fail=has_fails)
        await advance_tutorial(interaction)

    async def go_back(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            return await do_funny(interaction)
        await user.refresh_from_db()
        await interaction.response.edit_message(view=await gen_main())

    async def switch_amount(interaction: discord.Interaction) -> None:
        nonlocal open_at_once
        if interaction.user != message.user:
            return await do_funny(interaction)
        open_amounts = [1, 5, 10, 25, 50, 100]
        open_at_once = open_amounts[(open_amounts.index(open_at_once) + 1) % len(open_amounts)]
        await interaction.response.edit_message(view=await gen_main())

    async def manage_locks(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        async def save_locks(interaction: discord.Interaction) -> None:
            item = modal.find_item(67)
            assert isinstance(item, discord.ui.Select)
            user.locked_packs = list(item.values)
            await user.save()
            await interaction.response.edit_message(view=build_help_view())
            if packs_message:
                try:
                    await packs_message.edit(view=await gen_main())
                except Exception:
                    pass

        await user.refresh_from_db()
        modal = Modal(title="Lock Packs")
        options = []
        for pack in sorted(data.pack_data, key=lambda pack: pack["special"]):
            pack_name = pack["name"]
            pack_count = user[pack_field(pack_name)]
            if pack_count < 1 and pack_name not in user.locked_packs:
                continue
            options.append(
                discord.SelectOption(
                    emoji=get_emoji(pack_name.lower() + "pack"),
                    label=f"{pack_name} ({pack_count:,})",
                    value=pack_name,
                    default=pack_name in user.locked_packs,
                )
            )
        if not options:
            await interaction.response.send_message("u have no packs", ephemeral=True)
            return
        modal.add_item(
            discord.ui.Label(
                text="Locked packs cannot be opened",
                description="Select the pack types to lock.",
                component=discord.ui.Select(options=options, id=67, min_values=0, max_values=len(options), required=False),
            )
        )
        modal.on_submit = save_locks
        await interaction.response.send_modal(modal)

    def build_help_view() -> LayoutView:
        help_text = f"""{description}

**Special Packs** are highlighted in *green* and have a 70% upgrade chance instead of 30%.
**Exclusive Packs** are highlighted in *red* and have a completely different opening mechanism.

[Check the Cat Bot Wiki](<https://catbot.wiki/packs>) for exact pack values, rewards, and opening mechanics."""
        lock_button = Button(emoji="🔒", label=f"Manage Locks ({len(user.locked_packs)})" if user.locked_packs else "Manage Locks")
        lock_button.callback = manage_locks
        help_view = LayoutView(timeout=VIEW_TIMEOUT)
        help_view.add_item(Container(help_text, Separator(), Section("Locked packs cannot be opened.", lock_button)))
        return help_view

    async def send_help(interaction: discord.Interaction) -> None:
        nonlocal packs_message
        packs_message = interaction.message
        await user.refresh_from_db()
        await interaction.response.send_message(view=build_help_view(), ephemeral=True)

    async def gen_main() -> LayoutView:
        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(await nav_row(user, "🎒"))
        view.add_item(await inventory_row(user, "goldpack"))

        buttons, total_packs = gen_buttons(user)
        help_button = Button(emoji="ℹ️")
        help_button.callback = send_help
        embed = Container(Section(f"## {get_emoji('goldpack')} Packs", help_button))

        if user.packs_opened < 20:
            embed.add_item(TextDisplay(description))
        if total_packs >= 10:
            amount_button = Button(label=str(open_at_once))
            amount_button.callback = switch_amount
            embed.add_item(Section("Packs to open at a time:", amount_button))
        embed.add_item(Separator())
        for row in buttons:
            embed.add_item(row)
        footer_parts = []
        if total_packs >= 10:
            footer_parts.append(f"{total_packs:,} total")
        if user.locked_packs:
            footer_parts.append(f"🔒 {', '.join(user.locked_packs)}")
        if footer_parts:
            embed.add_item(TextDisplay("-# " + " • ".join(footer_parts)))
        view.add_item(embed)
        return view

    await send_or_edit(message, view=await gen_main())


@bot.tree.command(description="why would anyone think a cattlepass would be a good idea (bp)")
async def battlepass(message: discord.Interaction):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)
    current_mode = ""
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    global_user = await User.get_or_create(user_id=message.user.id)

    async def toggle_reminders(interaction: discord.Interaction) -> None:
        nonlocal current_mode
        assert interaction.guild is not None
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return
        await user.refresh_from_db()

        server = await Server.get_or_create(server_id=interaction.guild.id)
        try:
            current_server = await bot.fetch_guild(interaction.guild.id)
            if server.name != current_server.name:
                server.name = current_server.name
                await server.save()
        except Exception:
            pass

        if not user.reminders_enabled:
            try:
                dm_channel = await fetch_dm_channel(global_user)
                await dm_channel.send(
                    f"You have enabled reminders in {server.name}. "
                    f"You can disable them in the /battlepass command in that server or by saying `disable {interaction.guild.id}` here any time."
                )
            except Exception:
                await interaction.response.send_message(
                    "Failed. Ensure you have DMs open by going to Server > Privacy Settings > Allow direct messages from server members.",
                    ephemeral=True,
                )
                return

        user.reminders_enabled = not user.reminders_enabled
        await user.save()

        await gen_main(interaction)
        await interaction.followup.send(
            f"Reminders are now {'enabled' if user.reminders_enabled else 'disabled'}.",
            ephemeral=True,
        )

    async def gen_main(interaction: discord.Interaction) -> None:
        nonlocal current_mode
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return
        current_mode = "Main"

        await refresh_quests(user)

        await global_user.refresh_from_db()
        if global_user.vote_time_topgg + 12 * 3600 > time.time():
            await progress(interaction, user, "vote")
            await global_user.refresh_from_db()

        await user.refresh_from_db()

        # season end
        now = discord.utils.utcnow() + datetime.timedelta(hours=4)

        if now.month == 12:
            next_month = datetime.datetime(now.year + 1, 1, 1, tzinfo=datetime.UTC)
        else:
            next_month = datetime.datetime(now.year, now.month + 1, 1, tzinfo=datetime.UTC)

        next_month -= datetime.timedelta(hours=4)

        timestamp = int(next_month.timestamp())

        has_bad = False

        button = Button(emoji=get_emoji("goldpack"), custom_id="inv:packs")
        button.callback = nav_callback(packs.callback)

        view = LayoutView(timeout=VIEW_TIMEOUT)
        embed = Container(
            Section(
                f"## Cattlepass Season {user.season}",
                f"Season ends <t:{timestamp}:R>",
                button,
            ),
            "===",
        )

        # weekly
        if user.weekly_quest:
            weekly_quest = config.battle["quests"]["weekly"][user.weekly_quest]
            month_start = int((datetime.datetime(now.year, now.month, 1, tzinfo=datetime.UTC) - datetime.timedelta(hours=4)).timestamp())
            refresh_time = month_start + 604800 * (int((time.time() - month_start) // 604800) + 1)
            description = f"__Weekly Quest__ *(refreshes <t:{refresh_time}:R>)*\n"
            if weekly_quest["progress"] > user.weekly_progress:
                title = weekly_quest["title"]
                if user.weekly_quest == "bonus":
                    title = "Complete 2 [bonus minigames](https://catbot.wiki/cat-types#bonus-cats)"
                description += f"{get_emoji(weekly_quest['emoji'])} {title} ({user.weekly_progress}/{weekly_quest['progress']})\n"
                if user.weekly_quest != "different":
                    colored = int(user.weekly_progress / weekly_quest["progress"] * 10)
                    description += get_emoji("staring_square") * colored + "⬛" * (10 - colored)
                else:
                    for cat_index in user.weekly_cattypes:
                        description += get_emoji(cattypes[cat_index].lower() + "cat")
                    description += "⬛" * (weekly_quest["progress"] - user.weekly_progress)
                description += f"\nReward: 2000 XP + {get_emoji('luckypack')} Lucky pack"
            else:
                description += f"✅ ~~{weekly_quest['title']}~~"
            embed.add_item(TextDisplay(description))
            embed.add_item(Separator())

        # vote
        description = ""
        streak_string = ""
        if global_user.vote_streak >= 5:
            streak_string = f" (🔥 {global_user.vote_streak}x)"
        if user.vote_cooldown != 0:
            description += f"✅ *Refreshes <t:{int(user.vote_cooldown + 12 * 3600)}:R>*{streak_string}"
        else:
            has_bad = True

            # inform double vote xp during weekends
            is_weekend = (now - datetime.timedelta(hours=4)).weekday() >= 4

            if is_weekend:
                description += "-# *Double Vote XP During Weekends*\n"

            description += f"{get_emoji('topgg')} [Vote on Top.gg](https://top.gg/bot/966695034340663367/vote)"

            if is_weekend:
                description += f" - ~~{user.vote_reward}~~ **{user.vote_reward * 2}** XP"
            else:
                description += f" - {user.vote_reward} XP"

            next_streak_data = get_streak_reward(global_user.vote_streak + 1)
            if next_streak_data["reward"] and global_user.vote_time_topgg + 24 * 3600 > time.time():
                description += f" + {next_streak_data['emoji']}"

            description += streak_string
        embed.add_item(TextDisplay(description))

        # catch
        catch_quest = config.battle["quests"]["catch"][user.catch_quest]
        if user.catch_cooldown != 0:
            description = f"✅ *Refreshes <t:{int(min(timestamp, user.catch_cooldown + 12 * 3600))}:R>*"
        else:
            has_bad = True
            progress_string = ""
            if catch_quest["progress"] != 1:
                if user.catch_quest == "finenice":
                    try:
                        real_progress = ["need both", "need Nice", "need Fine", "done"][user.catch_progress]
                    except IndexError:
                        real_progress = "error"
                    progress_string = f" ({real_progress})"
                else:
                    progress_string = f" ({user.catch_progress}/{catch_quest['progress']})"
            description = f"{get_emoji(catch_quest['emoji'])} {catch_quest['title']}{progress_string} - {user.catch_reward} XP"
        embed.add_item(TextDisplay(description))

        # misc
        misc_quest = config.battle["quests"]["misc"][user.misc_quest]
        if user.misc_cooldown != 0:
            description = f"✅ *Refreshes <t:{int(min(timestamp, user.misc_cooldown + 12 * 3600))}:R>*"
        else:
            has_bad = True
            progress_string = ""
            if misc_quest["progress"] != 1:
                progress_string = f" ({user.misc_progress}/{misc_quest['progress']})"
            title = re.sub(r"/(\w+)", lambda m: get_command_mention(m.group(1).lower()), misc_quest["title"])
            description = f"{get_emoji(misc_quest['emoji'])} {title}{progress_string} - {user.misc_reward} XP"
        embed.add_item(TextDisplay(description))

        embed.add_item(Separator())

        if user.battlepass >= len(config.battle["seasons"][str(user.season)]):
            description = f"**Extra Rewards** [{user.progress}/2000 XP]\n"
            colored = min(10, int(user.progress / 2000 * 10))
            description += get_emoji("staring_square") * colored + "⬛" * (10 - colored) + " " + get_emoji("mysterypack")
        else:
            level_data = config.battle["seasons"][str(user.season)][user.battlepass]
            description = f"**Level {user.battlepass + 1}/30** [{user.progress}/{level_data['xp']} XP]\n"
            colored = int(user.progress / level_data["xp"] * 10)
            description += get_emoji("staring_square") * colored + "⬛" * (10 - colored)

            if level_data["reward"] == "Rain":
                description += f" {get_emoji(str(level_data['amount']) + 'rain')}"
            elif level_data["reward"] in cattypes:
                description += f" {level_data['amount']}x {get_emoji(level_data['reward'].lower() + 'cat')}"
            else:
                description += f" {get_emoji(level_data['reward'].lower() + 'pack')}"

        embed.add_item(TextDisplay(description))

        # season overview
        description = ""
        levels = config.battle["seasons"][str(user.season)]
        for num, level_data in enumerate(levels):
            claimed_suffix = "_claimed" if num < user.battlepass else ""
            if level_data["reward"] == "Rain":
                description += get_emoji(str(level_data["amount"]) + "rain" + claimed_suffix)
            elif level_data["reward"] in cattypes:
                description += get_emoji(level_data["reward"].lower() + "cat" + claimed_suffix)
            else:
                description += get_emoji(level_data["reward"].lower() + "pack" + claimed_suffix)
            if num % 10 == 9:
                description += "\n"
        description += f"*Then:* {get_emoji('mysterypack')} Mystery per 2000 XP"

        embed.add_item(TextDisplay(description))

        refresh_button = Button(emoji="🔄", label="Refresh", style=ButtonStyle.blurple, custom_id="refresh:battlepass")
        refresh_button.callback = as_button_callback(battlepass.callback)

        if user.reminders_enabled:
            reminder_button = Button(emoji="🔕", style=ButtonStyle.blurple)
        else:
            reminder_button = Button(label="Enable Reminders", emoji="🔔", style=ButtonStyle.green)
        reminder_button.callback = toggle_reminders

        view.add_item(await nav_row(user, "⬆️"))
        view.add_item(embed)
        view.add_item(ActionRow(refresh_button, reminder_button))

        await send_or_edit(interaction, view=view)

        if not has_bad:
            await achemb(interaction, "all_done", "followup")

    await gen_main(message)

    if global_user.tutorial_state == 7:
        global_user.tutorial_state = 8
        await global_user.save()
        await message.followup.send(view=await get_tutorial_view(message.user.id), ephemeral=True)


@bot.tree.command(description="cat prisms are a special power up")
@discord.app_commands.describe(person="Person to view the prisms of")
async def prism(message: discord.Interaction, person: discord.User | discord.Member | None = None):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)

    if message.type != discord.InteractionType.application_command:
        person = message.user

    icon = get_emoji("prism")
    page_number = 0

    if not person:
        person_id = message.user
    else:
        person_id = person

    async def regen_texts() -> tuple[int, int, float, float, list[str]]:
        assert message.guild is not None
        user_prisms = await Prism.collect("guild_id = $1 AND user_id = $2", message.guild.id, person_id.id)
        all_prisms = await Prism.collect("guild_id = $1", message.guild.id)
        total_count = len(all_prisms)
        user_count = len(user_prisms)
        global_boost = 0.06 * math.log(2 * total_count + 1)
        user_boost = round((global_boost + 0.05 * math.log(2 * user_count + 1)) * 100, 3)
        prism_texts = []

        order_map = {name: index for index, name in enumerate(prism_names)}
        prisms = all_prisms if not person else user_prisms
        prisms.sort(key=lambda p: order_map.get(p.name, float("inf")))

        for prism in prisms:
            owner = f" <@{prism.user_id}>'s" if not person else ""
            crafter = f"<@{prism.creator}> " if prism.creator and prism.creator != prism.user_id else ""
            prism_texts.append(f"{icon}{owner} **{prism.name}** ({crafter}crafted <t:{prism.time}:d>)")

        if len(prisms) == 0:
            prism_texts.append("No prisms found!")

        if person == bot.user:
            prism_texts = ["dont i technically own every prism ever bc yknow"]

        return total_count, user_count, global_boost, user_boost, prism_texts

    async def confirm_craft(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        assert message.guild is not None

        try:
            async with transaction() as conn:
                # the upsert locks this guild's server row, so crafts in the same guild run one at a time
                await Server.get_or_create(conn, server_id=interaction.guild.id)
                if await Prism.count("guild_id = $1", interaction.guild.id, connection=conn) >= len(prism_names):
                    await interaction.response.send_message("This server has reached the prism limit.", ephemeral=True)
                    return

                # determine the next name
                selected_name = None
                for selected_name in prism_names:
                    if not await Prism.get_or_none(guild_id=message.guild.id, name=selected_name, connection=conn):
                        break

                if youngest_prism := await Prism.collect("guild_id = $1 ORDER BY time DESC LIMIT 1", message.guild.id, connection=conn):
                    selected_time = max(round(time.time()), youngest_prism[0].time + 1)
                else:
                    selected_time = round(time.time())

                if (
                    not selected_name
                    or await Prism.get_or_none(guild_id=message.guild.id, name=selected_name, connection=conn)
                    or await Prism.count("guild_id = $1", message.guild.id, connection=conn) >= len(prism_names)
                ):
                    await interaction.response.send_message("This server has reached the prism limit.", ephemeral=True)
                    return

                # actually take away cats
                user = await Profile.get_or_create(conn, guild_id=interaction.guild.id, user_id=interaction.user.id)
                for i in cattypes:
                    if user["cat_" + i] < 1:
                        await interaction.response.send_message("You don't have enough cats. Nice try though.", ephemeral=True)
                        return
                    user["cat_" + i] -= 1

                # create the prism
                await Prism.create(
                    conn,
                    guild_id=interaction.guild.id,
                    user_id=interaction.user.id,
                    creator=interaction.user.id,
                    time=selected_time,
                    name=selected_name,
                )
                await user.save()
        except asyncpg.UniqueViolationError:
            await interaction.response.send_message("Duplicate detected, try again.", ephemeral=True)
            return

        log_stats("prism_craft", {"name": selected_name})

        await interaction.response.send_message(f"{icon} {interaction.user.mention} has created prism {selected_name}!")
        await achemb(interaction, "prism", "followup")
        await achemb(interaction, "collecter", "followup")

    async def craft_prism(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None

        user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)

        found_cats = await cats_in_server(interaction.guild.id)
        missing_cats = []
        unknowns = 0
        for i in cattypes:
            if user[f"cat_{i}"] > 0:
                continue
            if i in found_cats:
                missing_cats.append(get_emoji(i.lower() + "cat"))
            else:
                unknowns += 1

        unknown_suffix = ""
        if unknowns:
            unknown_suffix = f"{unknowns} unknown cat {plural('type', unknowns)} (see /catalogue)"

        if len(missing_cats) == 0 and unknowns == 0:
            view = View(timeout=VIEW_TIMEOUT)
            confirm_button = Button(label="Craft!", style=ButtonStyle.blurple, emoji=icon)
            confirm_button.callback = confirm_craft
            description = """The crafting recipe is __ONE of EVERY cat type__.
If you craft a prism, you will ***lose*** one of every cat type in the proccess. Still continue?"""
        else:
            view = View(timeout=VIEW_TIMEOUT)
            confirm_button = Button(label="Not enough cats!", style=ButtonStyle.red, disabled=True)
            emojis_string = "".join(missing_cats)
            if emojis_string and unknown_suffix:
                unknown_suffix = " + " + unknown_suffix
            description = "The crafting recipe is __ONE of EVERY cat type__.\nYou are missing " + emojis_string + unknown_suffix

        view.add_item(confirm_button)
        await interaction.response.send_message(description, view=view, ephemeral=True)

    async def change_page(interaction: discord.Interaction) -> None:
        nonlocal page_number
        wanted_page = interaction.custom_id
        if wanted_page == "first":
            page_number = 0
        elif wanted_page == "last":
            page_number = max(0, (len(prism_texts) - 1) // 26)
        else:
            assert wanted_page is not None
            page_number = int(wanted_page)
        await interaction.response.edit_message(view=await gen_page())

    async def gen_page() -> LayoutView:
        assert message.guild is not None
        target = "" if not person else f" {person_id.name}'s"

        view = LayoutView(timeout=VIEW_TIMEOUT)

        profile = await Profile.get_or_create(user_id=message.user.id, guild_id=message.guild.id)
        view.add_item(await nav_row(profile, "🎒"))
        view.add_item(await inventory_row(profile, "prism"))

        last_page = max(0, (len(prism_texts) - 1) // 26)
        buttons = []
        if last_page > 0:
            if last_page > 1:
                buttons.append(Button(emoji="⏪", disabled=bool(page_number == 0), custom_id="first"))
            buttons.append(Button(emoji="⬅️", disabled=bool(page_number == 0), custom_id=str(page_number - 1)))
            buttons.append(Button(emoji="➡️", disabled=bool(page_number >= last_page), custom_id=str(page_number + 1)))
            if last_page > 1:
                buttons.append(Button(emoji="⏩", disabled=bool(page_number >= last_page), custom_id="last"))
        for button in buttons:
            button.callback = change_page

        async def filter_by_owner(interaction: discord.Interaction) -> None:
            nonlocal page_number, person, person_id, total_count, user_count, global_boost, user_boost, prism_texts
            page_number = 0
            if not user_select.values:
                person = None
                person_id = message.user
            else:
                person = user_select.values[0]
                person_id = person
            assert person_id is not None
            total_count, user_count, global_boost, user_boost, prism_texts = await regen_texts()
            await interaction.response.edit_message(view=await gen_page())
            if person_id == message.user and user_count != 0:
                await achemb(interaction, "prism", "followup", message.user)

        if person:
            user_select = discord.ui.UserSelect(placeholder="Filter by owner...", min_values=0, max_values=1, default_values=[person])
        else:
            user_select = discord.ui.UserSelect(placeholder="Filter by owner...", min_values=0, max_values=1)
        user_select.callback = filter_by_owner

        craft_button = Button(label="Craft!", style=ButtonStyle.blurple, emoji=icon)
        craft_button.callback = craft_prism

        components = [
            Section(f"## {icon}{target} Cat Prisms", craft_button),
            (
                "Prisms are a tradeable power-up which occasionally bumps cat rarity up by one. "
                "Each prism crafted gives the entire server an increased chance to get upgraded, plus additional chance for prism owner."
            ),
            "\n".join(prism_texts[page_number * 26 : (page_number + 1) * 26]),
            f"""-# Server Prisms: {total_count} | Boost Chance: {round(global_boost * 100, 3)}%
-# {person_id.name}'s Prisms: {user_count} | Boost Chance: {user_boost}%""",
            "===",
        ]
        if buttons:
            components.append(ActionRow(*buttons))
        components.append(ActionRow(user_select))

        view.add_item(Container(*components))

        return view

    total_count, user_count, global_boost, user_boost, prism_texts = await regen_texts()
    await send_or_edit(message, view=await gen_page())
    if person_id == message.user and user_count != 0:
        await achemb(message, "prism", "followup", message.user)


@bot.tree.command(description="do cats even eat apples")
async def snake(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)
    snake_data = await Snake.get_or_create(id=1)

    async def toggle_dms(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        user = await User.get_or_create(user_id=interaction.user.id)
        if user.snake_dms:
            user.snake_dms = False
            await interaction.response.send_message("You will no longer get DMs whenever the snake moves.", ephemeral=True)
        else:
            user.snake_dms = True
            await interaction.response.send_message("You will now get a DM whenever the snake moves. (only if you voted in the last hour)", ephemeral=True)
        await user.save()

    async def vote_direction(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        direction = interaction.custom_id

        await snake_data.refresh_from_db()
        if not snake_data.active or snake_data[f"votes_{direction}"] < 0:
            await interaction.response.edit_message(view=await gen_main())
            await interaction.followup.send("you voted on an outdated overview. please vote again.", ephemeral=True)
            return

        profile = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
        if profile.voted_snake:
            await interaction.response.send_message("you already voted", ephemeral=True)
            return

        profile.voted_snake = True
        await profile.save()
        snake_data[f"votes_{direction}"] += 1
        await snake_data.save()

        await interaction.response.edit_message(view=await gen_main())

        await achemb(interaction, "snaker", "followup")

    async def gen_main():
        assert message.guild is not None
        await snake_data.refresh_from_db()

        view = LayoutView(timeout=VIEW_TIMEOUT)
        profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
        view.add_item(await nav_row(profile, "🧩"))
        view.add_item(minigame_row("🍎"))

        embed = Container(f"## {get_emoji('staring_cat')} snake", f"next update <t:{snake_data.next_update}:R>")

        board = [["⬛"] * 8 for _ in range(8)]

        apple_y, apple_x = (snake_data.apple // 10, snake_data.apple % 10)
        board[apple_y][apple_x] = "🍎"

        head_emoji = "staring_cat"
        if snake_data.dead:
            head_emoji = "💀"
        elif not snake_data.active:
            head_emoji = "insane"

        def pos(piece: int) -> tuple[int, int]:
            return (piece // 10, piece % 10)

        tail_emojis = {-10: "snake_u", 10: "snake_d", 1: "snake_r", -1: "snake_l"}
        corner_emojis = {-11: "snake_ul", 9: "snake_dl", -9: "snake_ur", 11: "snake_dr"}

        for i, piece in enumerate(snake_data.pieces):
            y, x = pos(piece)
            if i == len(snake_data.pieces) - 1:
                # head
                emoji_name = head_emoji
            elif i == 0:
                # tail
                ny, nx = pos(snake_data.pieces[i + 1])
                dy, dx = ny - y, nx - x
                emoji_name = tail_emojis[(dy * 10) + dx]
            else:
                # body
                dirs = 0
                change = 0
                for other in (snake_data.pieces[i - 1], snake_data.pieces[i + 1]):
                    oy, ox = pos(other)
                    if oy != y:
                        change = -10 if oy < y else 10
                    if ox != x:
                        change = -1 if ox < x else 1
                    dirs += change

                if dirs in corner_emojis:
                    # corner
                    emoji_name = corner_emojis[dirs]
                else:
                    # straight
                    emoji_name = "snake_v" if abs(change) == 10 else "snake_h"

            board[y][x] = get_emoji(emoji_name)

        embed.add_item(TextDisplay("\n".join("".join(row) for row in board)))

        vote_results = {"⬆️": snake_data.votes_up, "⬇️": snake_data.votes_down, "⬅️": snake_data.votes_left, "➡️": snake_data.votes_right}
        first, second, _, fourth = sorted(vote_results.items(), key=lambda item: item[1], reverse=True)
        if first[1] <= 0 or first[1] <= second[1] * 1.15:
            # tie
            winner = fourth[0]
        else:
            # no tie
            winner = first[0]

        embed.add_item(
            TextDisplay(
                f"""Snake moves every hour following the most voted option.
Each move, a random option will be disabled.
In case top 2 are within 15% of each other, the disabled move will be used instead.
Currently winning: {winner}"""
            )
        )

        arrows = {"up": "⬆️", "down": "⬇️", "left": "⬅️", "right": "➡️"}
        if snake_data.active:
            row = ActionRow()
            for direction in ["up", "down", "left", "right"]:
                dir_votes = snake_data[f"votes_{direction}"]
                btn = Button(
                    emoji=arrows[direction],
                    label=f"({dir_votes:,})" if dir_votes >= 0 else "(disabled)",
                    disabled=dir_votes < 0,
                    style=ButtonStyle.gray,
                    custom_id=direction,
                )
                btn.callback = vote_direction
                row.add_item(btn)
            embed.add_item(row)
        elif snake_data.dead:
            embed.add_item(TextDisplay("u dead"))
        else:
            embed.add_item(TextDisplay("GG HOLY SHIT"))
        view.add_item(embed)

        button = Button(emoji="🔄", label="Refresh", style=ButtonStyle.blurple, custom_id="refresh:snake")
        button.callback = as_button_callback(snake.callback)
        button2 = Button(emoji="🔔", label="Toggle Move DMs", style=ButtonStyle.blurple)
        button2.callback = toggle_dms
        view.add_item(ActionRow(button, button2))
        return view

    await send_or_edit(message, view=await gen_main())


@bot.tree.command(description="play a relaxing game of tic tac toe (ttt)")
@discord.app_commands.describe(person="who do you want to play with? (choose Cat Bot for ai)")
async def tictactoe(message: discord.Interaction, person: discord.Member):
    do_edit = False
    board: list[Literal["❌", "⭕"] | None] = [None, None, None, None, None, None, None, None, None]

    players = [message.user, person]
    random.shuffle(players)
    bot_is_playing = person == bot.user
    bot_turn_in_progress = False
    current_turn = 0

    def check_win(board: list[Literal["❌", "⭕"] | None]) -> list[int]:
        for combination in data.win_combinations:
            if board[combination[0]] == board[combination[1]] == board[combination[2]] and board[combination[0]] is not None:
                return combination

        return [-1]

    def minimax(
        board: list[Literal["❌", "⭕"] | None],
        depth: int,
        is_maximizing: bool,
        alpha: float,
        beta: float,
        bot_symbol: Literal["❌", "⭕"],
        human_symbol: Literal["❌", "⭕"],
    ) -> float:
        wins = check_win(board)
        if wins != [-1]:
            if board[wins[0]] == bot_symbol:
                return 10 - depth  # Bot wins (good for bot)
            elif board[wins[0]] == human_symbol:
                return -10 + depth  # Human wins (bad for bot)

        if all(cell is not None for cell in board):
            return 0

        if is_maximizing:
            max_eval = float("-inf")
            for i in range(9):
                if board[i] is None:
                    board[i] = bot_symbol
                    eval = minimax(board, depth + 1, False, alpha, beta, bot_symbol, human_symbol)
                    board[i] = None
                    max_eval = max(max_eval, eval)
                    alpha = max(alpha, eval)
                    if beta <= alpha:
                        break
            return max_eval
        else:
            min_eval = float("inf")
            for i in range(9):
                if board[i] is None:
                    board[i] = human_symbol
                    eval = minimax(board, depth + 1, True, alpha, beta, bot_symbol, human_symbol)
                    board[i] = None
                    min_eval = min(min_eval, eval)
                    beta = min(beta, eval)
                    if beta <= alpha:
                        break
            return min_eval

    def get_best_move(board: list[Literal["❌", "⭕"] | None]) -> int | None:
        best_score = float("-inf")
        best_move = None

        bot_turn = None
        human_turn = None
        for i, player in enumerate(players):
            if player.bot:
                bot_turn = i
            else:
                human_turn = i

        bot_symbol: Literal["❌", "⭕"] = "❌" if bot_turn == 0 else "⭕"
        human_symbol: Literal["❌", "⭕"] = "❌" if human_turn == 0 else "⭕"

        for i in range(9):
            if board[i] is None:
                board[i] = bot_symbol
                score = minimax(board, 0, False, float("-inf"), float("inf"), bot_symbol, human_symbol)
                board[i] = None

                if score > best_score:
                    best_score = score
                    best_move = i

        return best_move

    async def finish_turn(interaction: discord.Interaction) -> None:
        nonlocal do_edit, current_turn, bot_turn_in_progress

        view = LayoutView(timeout=VIEW_TIMEOUT)
        wins = check_win(board)
        tie = True
        rows = [ActionRow(), ActionRow(), ActionRow()]
        for cell_num, cell in enumerate(board):
            if cell is None:
                tie = False
                button = Button(emoji=get_emoji("empty"), custom_id=str(cell_num), disabled=wins != [-1])
            else:
                button = Button(emoji=cell, disabled=True, style=ButtonStyle.green if cell_num in wins else ButtonStyle.gray)
            button.callback = play
            rows[cell_num // 3].add_item(button)

        game_over = wins != [-1] or tie

        second_line = ""
        end_winner = None
        if wins != [-1]:
            if board[wins[0]] == "❌":
                second_line = f"{players[0].mention} (X) won!"
                end_winner = 0
            elif board[wins[0]] == "⭕":
                second_line = f"{players[1].mention} (O) won!"
                end_winner = 1
        elif tie:
            second_line = "its a tie!"
            end_winner = -1
        else:
            second_line = f"{players[current_turn].mention}'s turn ({'X' if current_turn == 0 else 'O'})"

        restart_row = None
        if game_over and bot_is_playing:

            async def restart(interaction):
                nonlocal current_turn
                if interaction.user != message.user:
                    return await do_funny(interaction)
                board[:] = [None] * 9
                current_turn = 0
                random.shuffle(players)
                await finish_turn(interaction)

            restart_btn = Button(label="Play Again", emoji="🔄", style=ButtonStyle.blurple)
            restart_btn.callback = restart
            restart_row = ActionRow(restart_btn)

        container = Container(f"## {players[0].mention} (X) vs {players[1].mention} (O)", second_line, rows[0], rows[1], rows[2], restart_row)
        view.add_item(container)

        if do_edit:
            if not interaction.response.is_done():
                await interaction.response.edit_message(view=view)
            else:
                await interaction.edit_original_response(view=view)
        else:
            await interaction.response.send_message(view=view)
            do_edit = True

        if end_winner is not None:
            await end_game(end_winner, interaction)

        if not bot_is_playing or not players[current_turn].bot or wins != [-1] or tie or bot_turn_in_progress:
            return

        bot_turn_in_progress = True
        try:
            await asyncio.sleep(1)
            if not players[current_turn].bot or check_win(board) != [-1]:
                return
            best_move = get_best_move(board)
            if best_move is None:
                return
            board[best_move] = "❌" if current_turn == 0 else "⭕"
            current_turn = 1 - current_turn
        finally:
            bot_turn_in_progress = False
        await finish_turn(interaction)

    async def play(interaction: discord.Interaction) -> None:
        nonlocal current_turn
        assert interaction.custom_id is not None
        cell_num = int(interaction.custom_id)
        if board[cell_num] is not None:
            await interaction.response.send_message("That spot is already taken!", ephemeral=True)
            return
        if players[current_turn] != interaction.user:
            await interaction.response.send_message("It's not your turn!", ephemeral=True)
            return
        board[cell_num] = "❌" if current_turn == 0 else "⭕"
        current_turn = 1 - current_turn
        await finish_turn(interaction)

    async def end_game(winner: int, interaction: discord.Interaction) -> None:
        assert message.guild is not None

        if players[0] == players[1]:
            # self-play
            return
        users = [
            await Profile.get_or_create(guild_id=message.guild.id, user_id=players[0].id),
            await Profile.get_or_create(guild_id=message.guild.id, user_id=players[1].id),
        ]
        users[0].ttt_played += 1
        users[1].ttt_played += 1
        if winner != -1:
            users[winner].ttt_won += 1
            await achemb(interaction, "ttt_win", "followup", players[winner])
        else:
            users[0].ttt_draws += 1
            users[1].ttt_draws += 1
            if players[0] == bot.user:
                await progress(interaction, users[1], "ttc")
            if players[1] == bot.user:
                await progress(interaction, users[0], "ttc")
        await users[0].save()
        await users[1].save()

    await finish_turn(message)


@bot.tree.command(description="yeah i made this solely so i could name it catfishing")
async def fish(message: discord.Interaction):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)
    profile = await Profile.get_or_create(user_id=message.user.id, guild_id=message.guild.id)

    async def go_fishing(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        if (interaction.guild.id, interaction.user.id) in fish_lock:
            await interaction.response.send_message("You're already fishing!", ephemeral=True)
            return

        fish_lock.add((interaction.guild.id, interaction.user.id))

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(TextDisplay("Fishing... (wait a bit)"))
        await interaction.response.edit_message(view=view)
        await profile.refresh_from_db()

        attempts = 1
        used_bait = False
        if profile.fish_bait_durability > 0:
            attempts = int(data.fishing_upgrades["bait"][profile.fish_bait_level]["value"])
            used_bait = True
        max_index = 0
        for _ in range(attempts):
            fishtype = random.choices(cattypes, weights=list(data.type_dict.values()))[0]
            max_index = max(max_index, cattypes.index(fishtype))
        fishtype = cattypes[max_index]

        mult = 1
        used_rod = False
        if profile.fish_rod_durability > 0:
            mult = data.fishing_upgrades["rod"][profile.fish_rod_level]["value"]
            used_rod = True
        for _ in range(random.randint(int(100 * mult), int(300 * mult))):
            if (interaction.guild.id, interaction.user.id) not in fish_lock:
                fish_lock.add((interaction.guild.id, interaction.user.id))
            await asyncio.sleep(0.1)

        fish_caught = False

        async def pull_fish(interaction: discord.Interaction) -> None:
            nonlocal fish_caught
            assert interaction.guild is not None
            if fish_caught:
                return
            if interaction.user != message.user:
                await do_funny(interaction)
                return
            fish_caught = True
            await profile.refresh_from_db()

            used_clover = False
            coin_mult = 1
            if profile.fish_clover_durability > 0:
                used_clover = True
                coin_mult = data.fishing_upgrades["clover"][profile.fish_clover_level]["value"]

            coins_gained = round(coin_mult * CAT_VALUES[fishtype])

            profile.fish_caught += 1
            profile.fish_coins += coins_gained
            if used_bait:
                profile.fish_bait_durability -= 1
            if used_rod:
                profile.fish_rod_durability -= 1
            if used_clover:
                profile.fish_clover_durability -= 1
            if not profile.rarest_fish.strip() or cattypes.index(fishtype) > cattypes.index(profile.rarest_fish.strip()):
                profile.rarest_fish = fishtype

            view = LayoutView(timeout=VIEW_TIMEOUT)
            button = Button(emoji="🎣", label="Cast", style=ButtonStyle.blurple)
            button.callback = go_fishing
            main_button = Button(emoji="⬅️", label="Main")
            main_button.callback = show_main
            usage_suffix = ", ".join(
                [
                    k
                    for k, v in {
                        f"🎣 ({profile.fish_rod_durability:,} left)": used_rod,
                        f"🍥 ({profile.fish_bait_durability:,} left)": used_bait,
                        f"🍀 ({profile.fish_clover_durability:,} left)": used_clover,
                    }.items()
                    if v
                ]
            )
            if usage_suffix:
                usage_suffix = "\n-# Used: " + usage_suffix
            view.add_item(
                TextDisplay(
                    f"You caught a {get_emoji(fishtype.lower() + 'fish')} {fishtype} fish and got 🪙 {coins_gained:,} coins (now {profile.fish_coins:,})!"
                    + usage_suffix
                )
            )
            view.add_item(ActionRow(button, main_button))
            await interaction.response.edit_message(view=view)

            await profile.save()
            await achemb(interaction, "fisherman", "followup")
            if cattypes.index(fishtype) >= 13:
                await achemb(interaction, "pro_fisher", "followup")
            if (
                used_bait
                and used_rod
                and used_clover
                and all(profile[f"fish_{u}_level"] + 1 >= len(data.fishing_upgrades[u]) for u in ["rod", "bait", "clover"])
            ):
                await achemb(interaction, "master_baiter", "followup")

            fish_lock.discard((interaction.guild.id, interaction.user.id))

            await progress(interaction, profile, "fish")

        view = LayoutView(timeout=10)
        button = Button(label="Pull!", style=ButtonStyle.blurple)
        button.callback = pull_fish

        view.add_item(TextDisplay(f"A {get_emoji(fishtype.lower() + 'fish')} {fishtype} is on the line! Pull!"))
        view.add_item(ActionRow(button))

        await interaction.edit_original_response(view=view)

        await asyncio.sleep(5)

        if not fish_caught:
            fish_caught = True
            await profile.refresh_from_db()
            used_clover = False
            if used_bait:
                profile.fish_bait_durability -= 1
            if used_rod:
                profile.fish_rod_durability -= 1
            if profile.fish_clover_durability > 0:
                used_clover = True
                profile.fish_clover_durability -= 1
            await profile.save()
            usage_suffix = ", ".join(
                [
                    k
                    for k, v in {
                        f"🎣 ({profile.fish_rod_durability:,} left)": used_rod,
                        f"🍥 ({profile.fish_bait_durability:,} left)": used_bait,
                        f"🍀 ({profile.fish_clover_durability:,} left)": used_clover,
                    }.items()
                    if v
                ]
            )
            if usage_suffix:
                usage_suffix = "\n-# Used: " + usage_suffix
            view = LayoutView(timeout=VIEW_TIMEOUT)
            button = Button(emoji="🎣", label="Cast", style=ButtonStyle.blurple)
            button.callback = go_fishing
            main_button = Button(emoji="⬅️", label="Main")
            main_button.callback = show_main
            view.add_item(TextDisplay("You weren't fast enough..." + usage_suffix))
            view.add_item(ActionRow(button, main_button))
            await interaction.edit_original_response(view=view)
            fish_lock.discard((interaction.guild.id, interaction.user.id))

    async def show_main(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            return await do_funny(interaction)
        await interaction.response.edit_message(view=await main_view())

    async def upgrade_upgrade(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            return await do_funny(interaction)
        upgrade = interaction.custom_id
        assert upgrade is not None
        upgrade = upgrade.removesuffix("_upgrade")
        await profile.refresh_from_db()

        cost = data.fishing_upgrades[upgrade][profile[f"fish_{upgrade}_level"] + 1]["cost"]
        if profile.fish_coins < cost:
            await interaction.response.send_message("LMAOOOO your too broke", ephemeral=True)
            return
        profile[f"fish_{upgrade}_level"] += 1
        profile.fish_coins -= cost
        await profile.save()

        await show_main(interaction)

    async def durability_upgrade(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            return await do_funny(interaction)
        upgrade = interaction.custom_id
        assert upgrade is not None
        upgrade = upgrade.removesuffix("_durability")
        await profile.refresh_from_db()

        async def durability_callback(interaction: discord.Interaction) -> None:
            await profile.refresh_from_db()
            try:
                item = modal.find_item(69)
                assert isinstance(item, discord.ui.TextInput)
                wanted = int(item.value)
                if wanted <= 0:
                    raise ValueError
            except ValueError:
                await interaction.response.send_message("??? number pls", ephemeral=True)
                return

            if wanted * 25 > profile.fish_coins:
                await interaction.response.send_message("LMAOOOO your too broke", ephemeral=True)
                return

            profile.fish_coins -= wanted * 25
            profile[f"fish_{upgrade}_durability"] += wanted
            await profile.save()
            await show_main(interaction)

        modal = Modal(title="add durability...")
        modal.add_item(
            discord.ui.Label(
                text="durability to add (1 dura = 25 🪙)",
                component=discord.ui.TextInput(placeholder=f"max: {(profile.fish_coins // 25):,}", min_length=1, id=69),
            )
        )
        modal.on_submit = durability_callback
        await interaction.response.send_modal(modal)

    async def main_view() -> LayoutView:
        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(await nav_row(profile, "🧩"))
        view.add_item(minigame_row("🐟"))

        button = Button(emoji="🎣", label="Cast", style=ButtonStyle.blurple)
        button.callback = go_fishing

        if profile.rarest_fish.strip():
            rarest_fish = f"{get_emoji(profile.rarest_fish.lower() + 'fish')} {profile.rarest_fish}"
        else:
            rarest_fish = "none"

        buttons = []
        for upgrade in ["rod", "bait", "clover"]:
            if profile[f"fish_{upgrade}_level"] + 1 >= len(data.fishing_upgrades[upgrade]):
                btn = Button(label="maxxed out!", style=ButtonStyle.green, disabled=True)
                buttons.append(btn)
            else:
                cost = data.fishing_upgrades[upgrade][profile[f"fish_{upgrade}_level"] + 1]["cost"]
                btn = Button(label=f"upgrade (🪙 {cost:,})", style=ButtonStyle.green, custom_id=upgrade + "_upgrade")
                btn.callback = upgrade_upgrade
                buttons.append(btn)

            btn = Button(label="add durability...", style=ButtonStyle.blurple, custom_id=upgrade + "_durability")
            btn.callback = durability_upgrade
            buttons.append(btn)

        view.add_item(
            Container(
                "## 🐟 catfishing",
                f"🪙 fish coins: {profile.fish_coins:,}\ntotal fish caught: {profile.fish_caught:,}\nyour rarest fish: {rarest_fish}",
                "===",
                f"### 🎣 fishing rod lvl {profile.fish_rod_level:,} - {data.fishing_upgrades['rod'][profile.fish_rod_level]['value']}x fishing duration "
                f"({profile.fish_rod_durability:,} durability)",
                ActionRow(buttons[0], buttons[1]),
                "===",
                f"### 🍥 bait lvl {profile.fish_bait_level:,} - best of {data.fishing_upgrades['bait'][profile.fish_bait_level]['value']} rarities "
                f"({profile.fish_bait_durability:,} durability)",
                ActionRow(buttons[2], buttons[3]),
                "===",
                f"### 🍀 clover lvl {profile.fish_clover_level:,} - {data.fishing_upgrades['clover'][profile.fish_clover_level]['value']}x coins on sell "
                f"({profile.fish_clover_durability:,} durability)",
                ActionRow(buttons[4], buttons[5]),
                "===",
                "-# upgrades temporarily deactivate (act as lvl 0) if they run out of durability",
            )
        )
        view.add_item(ActionRow(button))
        return view

    await send_or_edit(message, view=await main_view())


@bot.tree.command(description="donate (give) cats now")
@discord.app_commands.rename(gift_type="type", raw_amount="amount")
@discord.app_commands.describe(
    person="Whom to gift?",
    gift_type="im gonna airstrike your house from orbit",
    raw_amount='And how much? (default: 1, "all" for max)',
)
@discord.app_commands.autocomplete(gift_type=gift_autocomplete)
async def gift(
    message: discord.Interaction,
    person: discord.User,
    gift_type: str,
    raw_amount: str | None = None,
):
    assert message.guild is not None
    assert bot.user is not None
    person_id = person.id
    if not raw_amount:
        raw_amount = "1"

    if raw_amount.lower() in ["all", "max"]:
        amount = "all"
    else:
        if not raw_amount.isdigit() or not raw_amount.isascii() or (raw_amount.isdigit() and int(raw_amount) >= 2147483647):
            await message.response.send_message("no", ephemeral=True)
            return
        amount = int(raw_amount)

    if message.user.id == person_id:
        # haha skill issue
        await message.response.send_message("no", ephemeral=True)
        await achemb(message, "lonely", "followup")
        return

    async with transaction() as conn:
        if gift_type.lower() == "rain":
            if person_id == bot.user.id:
                await message.response.send_message("you can't sacrifice rains", ephemeral=True)
                return
            user = await User.get_or_create(conn, user_id=message.user.id)
            reciever = await User.get_or_create(conn, user_id=person_id)
        else:
            user = await Profile.get_or_create(conn, guild_id=message.guild.id, user_id=message.user.id)
            reciever = await Profile.get_or_create(conn, guild_id=message.guild.id, user_id=person_id)

        if gift_type.lower() == "rain":
            key = "rain_minutes"
            thing = "Rain Minute"
        elif gift_type.lower() in [cattype.lower() for cattype in cattypes]:
            gift_type = cattype_lc_dict[gift_type.lower()]
            key = f"cat_{gift_type}"
            thing = f"{gift_type} cat"
        elif gift_type.lower() in [i["name"].lower() for i in data.pack_data]:
            key = pack_field(gift_type)
            thing = f"{gift_type.capitalize()} pack"
        else:
            await message.response.send_message("bro what", ephemeral=True)
            return

        # if enough
        if amount == "all":
            amount = user[key]
        if amount <= 0:
            await message.response.send_message("no", ephemeral=True)
            return
        if user[key] >= amount:
            user[key] -= amount
            reciever[key] += amount
            if key.startswith("cat_"):
                assert isinstance(user, Profile)
                assert isinstance(reciever, Profile)
                user.cats_gifted += amount
                reciever.cat_gifts_recieved += amount
            await user.save()
            await reciever.save()
        else:
            await message.response.send_message("no", ephemeral=True)
            return

    content = f"Successfully transfered {amount:,} {plural(thing, amount)} from {message.user.mention} to {person.mention}!"

    if person == bot.user:
        content += " wow thank you"

    # handle tax
    if key.startswith("cat_") and amount >= 5:
        tax_amount = round(amount * 0.2)
        tax_debounce = False

        async def pay(interaction: discord.Interaction) -> None:
            nonlocal tax_debounce
            assert message.guild is not None
            if tax_debounce:
                return
            if interaction.user.id != message.user.id:
                await do_funny(interaction)
                return

            tax_debounce = True

            user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
            user[f"cat_{gift_type}"] -= tax_amount
            await user.save()

            await interaction.response.edit_message(view=None)
            await interaction.followup.send(f"You paid the tax of {tax_amount:,} {gift_type} {plural('cat', tax_amount)}!")
            await achemb(interaction, "good_citizen", "followup")
            if user[f"cat_{gift_type}"] < 0:
                bot.loop.create_task(debt_cutscene(interaction, user))

        async def evade(interaction: discord.Interaction) -> None:
            if interaction.user.id != message.user.id:
                await do_funny(interaction)
                return

            await interaction.response.edit_message(view=None)
            await interaction.followup.send(f"You evaded the tax of {tax_amount:,} {gift_type} {plural('cat', tax_amount)}.")
            await achemb(interaction, "secret", "followup")

        button = Button(label="Pay 20% tax", style=ButtonStyle.green)
        button.callback = pay

        button2 = Button(label="Evade the tax", style=ButtonStyle.red)
        button2.callback = evade

        myview = View(timeout=VIEW_TIMEOUT)

        myview.add_item(button)
        myview.add_item(button2)

        await message.response.send_message(content, view=myview, allowed_mentions=discord.AllowedMentions(users=True))
    else:
        await message.response.send_message(content, allowed_mentions=discord.AllowedMentions(users=True))

    # handle aches
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    await achemb(message, "donator", "followup")
    await achemb(message, "anti_donator", "followup", person)
    if person_id == bot.user.id and gift_type == "Ultimate":
        user.ultimates_gifted = min(32766, user.ultimates_gifted + int(amount))
        await user.save()
        if user.ultimates_gifted >= 5:
            await achemb(message, "rich", "followup")
    if person_id == bot.user.id:
        await achemb(message, "sacrifice", "followup")
    if gift_type == "Nice" and int(amount) == 69:
        await achemb(message, "nice", "followup")

    if key == "rain_minutes":
        try:
            ch = bot.get_partial_messageable(config.RAIN_CHANNEL_ID)
            await ch.send(f"{message.user.id} gave {amount}m to {person_id}")
        except Exception:
            pass


def parse_trade_amount(raw: str) -> int | Literal["all"] | None:
    if raw.lower() in ["max", "all"]:
        return "all"
    try:
        return int(raw)
    except ValueError:
        return None


async def resolve_trade_delta(current: int, available: int, requested: int | Literal["all"], item_label: str, interaction: discord.Interaction) -> int | None:
    """Resolves 'all' against what's available and validates bounds. Returns the delta to apply, or None if invalid (a response has already been sent)."""
    if requested == "all":
        requested = available - current
    if available < requested + current or current + requested < 0:
        await interaction.response.send_message(f"You don't have enough {item_label}!", ephemeral=True)
        return None
    return requested


@bot.tree.command(description="Trade stuff!")
@discord.app_commands.rename(other_user="user")
@discord.app_commands.describe(other_user="why would you need description")
async def trade(message: discord.Interaction, other_user: discord.User):
    assert message.guild is not None

    class TradeUser:
        def __init__(self, user: discord.abc.User | discord.Member, profile: Profile, global_user: User) -> None:
            assert bot.user is not None
            self.user = user
            self.profile = profile
            self.global_user = global_user
            self.accept = False
            self.value = 0

            self.gives_cats = {}
            self.gives_packs = {}
            self.gives_rain = 0
            self.gives_prisms = []

            if user.id == bot.user.id:
                self.gives_cats["eGirl"] = 9999999
                self.value += CAT_VALUES["eGirl"] * 9999999

    blackhole: bool = False
    person1: TradeUser = TradeUser(
        message.user,
        await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id),
        await User.get_or_create(user_id=message.user.id),
    )
    person2: TradeUser = TradeUser(
        other_user,
        await Profile.get_or_create(guild_id=message.guild.id, user_id=other_user.id),
        await User.get_or_create(user_id=other_user.id),
    )

    async def denyb(interaction: discord.Interaction) -> None:
        nonlocal blackhole
        if interaction.user not in [person1.user, person2.user]:
            await do_funny(interaction)
            return

        blackhole = True
        person1.accept = False
        person2.accept = False
        try:
            await interaction.response.edit_message(content=f"{interaction.user.mention} has cancelled the trade.", embed=None, view=None)
        except Exception:
            pass

    async def acceptb(interaction: discord.Interaction) -> None:
        nonlocal blackhole
        if interaction.user not in [person1.user, person2.user]:
            await do_funny(interaction)
            return

        active_user = person1 if interaction.user == person1.user else person2
        active_user.accept = not active_user.accept

        embed, view = await gen_embed()

        if person1.accept and person2.accept and not blackhole:
            # accepted!!
            blackhole = True
            assert interaction.guild is not None

            fail = False
            cat_count = 0
            async with transaction() as conn:
                person1.profile = await Profile.get_or_create(conn, guild_id=interaction.guild.id, user_id=person1.user.id)
                person2.profile = await Profile.get_or_create(conn, guild_id=interaction.guild.id, user_id=person2.user.id)
                person1.global_user = await User.get_or_create(conn, user_id=person1.user.id)
                person2.global_user = await User.get_or_create(conn, user_id=person2.user.id)

                prism_names = person1.gives_prisms + person2.gives_prisms
                temp_prisms: dict[str, Prism] = {}
                if prism_names:
                    prism_rows = await conn.fetch(
                        "SELECT * FROM prism WHERE guild_id = $1 AND name = ANY($2) ORDER BY id FOR UPDATE",
                        interaction.guild.id,
                        prism_names,
                    )
                    temp_prisms = {r["name"]: Prism(r, connection=conn) for r in prism_rows}

                for user in [person1, person2]:
                    for item, amount in user.gives_cats.items():
                        if user.profile[f"cat_{item}"] < amount:
                            fail = f"You don't have enough {item} cats!"
                    for item, amount in user.gives_packs.items():
                        if user.profile[pack_field(item)] < amount:
                            fail = f"You don't have enough {item} packs!"
                    if user.global_user.rain_minutes < user.gives_rain:
                        fail = "You don't have enough rain!"
                    for prism in user.gives_prisms:
                        if prism not in temp_prisms:
                            fail = f"Prism {prism} not found!"
                        elif temp_prisms[prism].user_id != user.user.id:
                            fail = f"You don't own prism {prism}!"

                if fail:
                    await interaction.response.edit_message(content=fail, embed=None, view=None)
                    return

                for giver in [person1, person2]:
                    getter = person2 if giver == person1 else person1
                    for item, amount in giver.gives_cats.items():
                        giver.profile[f"cat_{item}"] -= amount
                        getter.profile[f"cat_{item}"] += amount
                        cat_count += amount
                    for item, amount in giver.gives_packs.items():
                        giver.profile[pack_field(item)] -= amount
                        getter.profile[pack_field(item)] += amount
                    if giver.gives_rain:
                        giver.global_user.rain_minutes -= giver.gives_rain
                        getter.global_user.rain_minutes += giver.gives_rain
                        try:
                            ch = bot.get_partial_messageable(config.RAIN_CHANNEL_ID)
                            bot.loop.create_task(ch.send(f"{giver.user.id} traded {giver.gives_rain}m to {getter.user.id}"))
                        except Exception:
                            pass
                    for prism in giver.gives_prisms:
                        temp_prisms[prism].user_id = getter.user.id

                person1.profile.cats_traded += cat_count
                person2.profile.cats_traded += cat_count
                person1.profile.trades_completed += 1
                person2.profile.trades_completed += 1

                await person1.profile.save()
                await person2.profile.save()
                await person1.global_user.save()
                await person2.global_user.save()
                for prism in temp_prisms.values():
                    await prism.save()

            await interaction.response.edit_message(content="Trade finished!", embed=embed, view=None)

            await achemb(interaction, "extrovert", "followup", person1.user)
            await achemb(interaction, "extrovert", "followup", person2.user)

            if cat_count >= 1000:
                await achemb(interaction, "capitalism", "followup", person1.user)
                await achemb(interaction, "capitalism", "followup", person2.user)

            if person1.value + person2.value == 0:
                await achemb(interaction, "absolutely_nothing", "followup", person1.user)
                await achemb(interaction, "absolutely_nothing", "followup", person2.user)

            if person2.value - person1.value >= 100:
                await achemb(interaction, "profit", "followup", person1.user)
            if person1.value - person2.value >= 100:
                await achemb(interaction, "profit", "followup", person2.user)

            if person1.value > person2.value:
                await achemb(interaction, "scammed", "followup", person1.user)
            if person2.value > person1.value:
                await achemb(interaction, "scammed", "followup", person2.user)

            if person1.value == person2.value and (
                person1.gives_cats != person2.gives_cats or person1.gives_packs != person2.gives_packs or person1.gives_rain != person2.gives_rain
            ):
                await achemb(interaction, "perfectly_balanced", "followup", person1.user)
                await achemb(interaction, "perfectly_balanced", "followup", person2.user)

            await progress(interaction, person1.profile, "trade")
            await progress(interaction, person2.profile, "trade")
            return

        await interaction.response.edit_message(embed=embed, view=view)

        if active_user == person1 and active_user.accept and person2.user == bot.user:
            await achemb(interaction, "desperate", "followup")

    async def gen_embed() -> tuple[discord.Embed, View | None]:
        if blackhole:
            # no way thats fun
            await achemb(message, "blackhole", "followup")
            await achemb(message, "blackhole", "followup", other_user)
            return discord.Embed(color=Colors.brown, title="Blackhole", description="How Did We Get Here?"), None

        async def selectb(interaction: discord.Interaction) -> None:
            async def submitb(interaction2: discord.Interaction) -> None:
                assert modal is not None
                item1 = modal.find_item(67)
                item2 = modal.find_item(69)
                match selection:
                    case "cats":
                        assert isinstance(item1, discord.ui.Select)
                        assert isinstance(item2, discord.ui.TextInput)
                        pre_cattype = item1.values[0].lower()
                        amount = parse_trade_amount(item2.value)
                        if amount is None:
                            await interaction2.response.send_message("Amount must be an integer!", ephemeral=True)
                            return

                        cattype = {t.lower(): t for t in cattypes}.get(pre_cattype, None)
                        if cattype is None:
                            await interaction2.response.send_message("Invalid cat type!", ephemeral=True)
                            return

                        await active_user.profile.refresh_from_db()

                        current = active_user.gives_cats.get(cattype, 0)
                        amount = await resolve_trade_delta(current, active_user.profile[f"cat_{cattype}"], amount, f"{cattype} cats", interaction2)
                        if amount is None:
                            return

                        if current + amount == 0:
                            active_user.gives_cats.pop(cattype, None)
                        else:
                            active_user.gives_cats[cattype] = amount + current
                            active_user.gives_cats = {k: active_user.gives_cats[k] for k in cattypes if k in active_user.gives_cats}
                        active_user.value += CAT_VALUES[cattype] * amount
                    case "packs":
                        assert isinstance(item1, discord.ui.Select)
                        assert isinstance(item2, discord.ui.TextInput)
                        packtype = item1.values[0].title()
                        amount = parse_trade_amount(item2.value)
                        if amount is None:
                            await interaction2.response.send_message("Amount must be an integer!", ephemeral=True)
                            return

                        if packtype not in pack_names:
                            await interaction2.response.send_message(f"Pack {packtype} not found!", ephemeral=True)
                            return

                        await active_user.profile.refresh_from_db()

                        current = active_user.gives_packs.get(packtype, 0)
                        amount = await resolve_trade_delta(current, active_user.profile[pack_field(packtype)], amount, f"{packtype} packs", interaction2)
                        if amount is None:
                            return

                        if current + amount == 0:
                            active_user.gives_packs.pop(packtype, None)
                        else:
                            active_user.gives_packs[packtype] = amount + current
                            active_user.gives_packs = {k: active_user.gives_packs[k] for k in pack_names if k in active_user.gives_packs}
                        active_user.value += sum([i["totalvalue"] if i["name"] == packtype else 0 for i in data.pack_data]) * amount
                    case "rain":
                        assert isinstance(item2, discord.ui.TextInput)
                        amount = parse_trade_amount(item2.value)
                        if amount is None:
                            await interaction2.response.send_message("Amount must be an integer!", ephemeral=True)
                            return

                        await active_user.global_user.refresh_from_db()

                        current = active_user.gives_rain
                        amount = await resolve_trade_delta(current, active_user.global_user.rain_minutes, amount, "rain", interaction2)
                        if amount is None:
                            return

                        active_user.gives_rain += amount
                        active_user.value += amount * 1000
                    case "prisms":
                        if isinstance(item1, discord.ui.Select):
                            prism_name = item1.values[0].title()
                        elif isinstance(item1, discord.ui.TextInput):
                            prism_name = item1.value.title()
                        else:
                            raise TypeError(f"Expected Select or TextInput, got {type(item1)}")

                        prism_name = prism_name.replace("X-Ray", "X-ray")

                        if prism_name in active_user.gives_prisms:
                            active_user.gives_prisms.remove(prism_name)
                            active_user.value -= PRISM_VALUE
                        else:
                            assert interaction2.guild is not None
                            prism = await Prism.get_or_none(guild_id=interaction2.guild.id, name=prism_name)

                            if prism is None:
                                await interaction2.response.send_message(f"Prism {prism_name} not found!", ephemeral=True)
                                return
                            if prism.user_id != active_user.user.id:
                                await interaction2.response.send_message(f"You don't own the {prism_name} prism!", ephemeral=True)
                                return

                            active_user.gives_prisms.append(prism_name)
                            order_index = {k: i for i, k in enumerate(prism_names)}
                            active_user.gives_prisms.sort(key=lambda x: order_index.get(x, float("inf")))
                            active_user.value += PRISM_VALUE

                person1.accept = False
                person2.accept = False

                embed, view = await gen_embed()
                await interaction2.response.defer()
                await interaction.edit_original_response(embed=embed, view=view)

            if interaction.user not in [person1.user, person2.user]:
                await do_funny(interaction)
                return

            active_user = person1 if interaction.user == person1.user else person2
            selection = select.values[0]
            modal = None
            match selection:
                case "cats":
                    modal = Modal(title="Offer cats...")
                    options = []
                    await active_user.profile.refresh_from_db()
                    for cattype in cattypes:
                        if (ca := active_user.profile[f"cat_{cattype}"]) > 0:
                            value = CAT_VALUES[cattype]
                            options.append(
                                discord.SelectOption(
                                    value=cattype,
                                    label=f"{cattype} ({ca})",
                                    emoji=get_emoji(f"{cattype.lower()}cat"),
                                    description=f"{round(value, 2)} value",
                                )
                            )
                    if len(options) == 0:
                        await interaction.response.send_message("You don't have any cats to offer!", ephemeral=True)
                        return
                    modal.add_item(discord.ui.Label(text="Cat Type", component=discord.ui.Select(options=options, id=67)))
                    modal.add_item(discord.ui.Label(text="Amount", component=discord.ui.TextInput(placeholder="1", min_length=1, id=69)))
                case "packs":
                    modal = Modal(title="Offer packs...")
                    options = []
                    await active_user.profile.refresh_from_db()
                    for pack in pack_names:
                        if (pa := active_user.profile[pack_field(pack)]) > 0:
                            value = sum([i["totalvalue"] if i["name"] == pack else 0 for i in data.pack_data])
                            options.append(
                                discord.SelectOption(
                                    value=pack,
                                    label=f"{pack} ({pa})",
                                    emoji=get_emoji(f"{pack.lower()}pack"),
                                    description=f"{round(value, 2)} value",
                                )
                            )
                    if len(options) == 0:
                        await interaction.response.send_message("You don't have any packs to offer!", ephemeral=True)
                        return
                    modal.add_item(discord.ui.Label(text="Pack Type", component=discord.ui.Select(options=options, id=67)))
                    modal.add_item(discord.ui.Label(text="Amount", component=discord.ui.TextInput(placeholder="1", min_length=1, id=69)))
                case "rain":
                    modal = Modal(title="Offer rain...")
                    await active_user.global_user.refresh_from_db()
                    if active_user.global_user.rain_minutes == 0:
                        await interaction.response.send_message("You don't have any rain to offer!", ephemeral=True)
                        return

                    modal.add_item(
                        discord.ui.Label(
                            text="Rain Minutes", component=discord.ui.TextInput(placeholder=f"Max: {active_user.global_user.rain_minutes}", min_length=1, id=69)
                        )
                    )
                case "prisms":
                    modal = Modal(title="Offer prisms...")
                    assert message.guild is not None
                    names = [
                        prism.name async for prism in Prism.filter("user_id = $1 AND guild_id = $2 ORDER BY time ASC", active_user.user.id, message.guild.id)
                    ]
                    names = list(dict.fromkeys(names))
                    if len(names) == 0:
                        await interaction.response.send_message("You don't have any prisms to offer!", ephemeral=True)
                        return
                    if len(names) <= 25:
                        options = [discord.SelectOption(label=name, emoji=get_emoji("prism")) for name in names]
                        modal.add_item(discord.ui.Label(text=f"Prism Type ({PRISM_VALUE} value each)", component=discord.ui.Select(options=options, id=67)))
                    else:
                        modal.add_item(
                            discord.ui.Label(text=f"Prism Type ({PRISM_VALUE} value each)", component=discord.ui.TextInput(placeholder="Alpha", id=67))
                        )
            assert modal is not None
            modal.on_submit = submitb
            await interaction.response.send_modal(modal)

        view = View(timeout=3600 * 24)

        accept = Button(label="Accept", style=ButtonStyle.green)
        accept.callback = acceptb

        deny = Button(label="Deny", style=ButtonStyle.red)
        deny.callback = denyb

        options = [
            discord.SelectOption(label="Cats", emoji=get_emoji("finecat"), value="cats"),
            discord.SelectOption(label="Packs", emoji=get_emoji("goldpack"), value="packs"),
            discord.SelectOption(label="Prisms", emoji=get_emoji("prism"), value="prisms"),
            discord.SelectOption(label="Rain", emoji="☔", value="rain"),
        ]

        select = discord.ui.Select(placeholder="Offer...", options=options)
        select.callback = selectb

        view.add_item(accept)
        view.add_item(deny)
        view.add_item(select)

        coolembed = discord.Embed(color=Colors.brown, title="Trade")

        # a single field for one person
        for tradeuser in [person1, person2]:
            icon = "✅" if tradeuser.accept else "⬜"
            offer_string = ""

            total = 0
            for cattype, amount in tradeuser.gives_cats.items():
                total += amount
                offer_string += f"{get_aura_emoji(cattype, tradeuser.profile.cat_auras, short=True)} {cattype} {amount:,}\n"

            for packtype, amount in tradeuser.gives_packs.items():
                offer_string += f"{get_short_emoji(packtype.lower() + 'pack')} {packtype} {amount:,}\n"

            if len(tradeuser.gives_prisms) < 20:
                for prism in tradeuser.gives_prisms:
                    offer_string += f"{get_short_emoji('prism')} {prism}\n"
            else:
                offer_string += f"{get_short_emoji('prism')} {len(tradeuser.gives_prisms)} Prisms\n"

            if tradeuser.gives_rain:
                offer_string += f"☔ {tradeuser.gives_rain:,}m of Cat Rains\n"

            if not offer_string:
                offer_string = "Nothing offered!"
            else:
                offer_string += f"*Total value: {round(tradeuser.value):,}\nTotal cats: {round(total):,}*"

            personname = tradeuser.user.name.replace("_", "\\_")
            if len(offer_string) > 1024:
                offer_string = re.sub(r"<:[^:]+:[^>]+> ", "", offer_string)
            coolembed.add_field(name=f"{icon} {personname}", inline=True, value=offer_string)

        return coolembed, view

    embed, view = await gen_embed()
    assert view is not None
    await message.response.send_message(other_user.mention, embed=embed, view=view, allowed_mentions=discord.AllowedMentions(users=True))

    if message.user == other_user:
        await achemb(message, "introvert", "followup")


def get_current_week() -> int:
    epoch_monday = datetime.datetime(1970, 1, 5, tzinfo=datetime.UTC).date()
    today = discord.utils.utcnow().date()
    return (today - epoch_monday).days // 7


def get_timestamp_of_next_week() -> int:
    today = discord.utils.utcnow().date()
    days_until_next_monday = (7 - today.weekday()) % 7
    if days_until_next_monday == 0:
        days_until_next_monday = 7
    next_monday_date = today + datetime.timedelta(days=days_until_next_monday)
    next_monday_dt = datetime.datetime(next_monday_date.year, next_monday_date.month, next_monday_date.day, tzinfo=datetime.UTC)
    return int(next_monday_dt.timestamp())


@bot.tree.command(description="Deliver orders, bake cookies and brew coffee!")
async def bakery(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)

    async def grind(interaction: discord.Interaction, field: str, quest: str, emoji: str) -> None:
        assert message.guild is not None
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        try:
            profile = await Profile.get([field, "misc_quest"], guild_id=message.guild.id, user_id=message.user.id)
            profile[field] += 1
            await profile.save()
        except (AttributeError, LookupError):
            error_view = LayoutView(timeout=VIEW_TIMEOUT)
            error_view.add_item(TextDisplay("..."))
            await interaction.response.edit_message(view=error_view)
            return

        count = profile[field]
        back_button = Button(label="Back", style=ButtonStyle.gray, emoji="⬅️", custom_id="refresh:bakery")
        back_button.callback = as_button_callback(bakery.callback)
        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(ActionRow(make_grind_button(field, quest, emoji, f"{count:,}"), back_button))
        await interaction.response.edit_message(view=view)

        if field == "cookies":
            if count < 5:
                await achemb(interaction, "cookieclicker", "followup")
            if 5100 > count >= 5000:
                await achemb(interaction, "cookiesclicked", "followup")
        elif count < 5:
            await achemb(interaction, "coffee", "followup")
        if profile.misc_quest.strip() == quest:
            await progress(interaction, profile, quest)

    def make_grind_button(field: str, quest: str, emoji: str, label: str) -> Button:
        button = Button(emoji=emoji, label=label, style=ButtonStyle.blurple)
        button.callback = lambda interaction: grind(interaction, field, quest, emoji)
        return button

    async def gen_bakery() -> LayoutView:
        assert message.guild is not None
        assert isinstance(message.channel, GuildMessageable)
        user = await User.get_or_create(user_id=message.user.id)
        profile = await Profile.get_or_create(user_id=message.user.id, guild_id=message.guild.id)
        if user.queued_chef_pack:
            claimed_chef = False
            async with transaction() as conn:
                user = await User.get_or_create(conn, user_id=message.user.id)
                profile = await Profile.get_or_create(conn, user_id=message.user.id, guild_id=message.guild.id)
                if user.queued_chef_pack:
                    profile.pack_chef += 1
                    user.queued_chef_pack = False
                    claimed_chef = True
                await user.save()
                await profile.save()
            if claimed_chef:
                log_stats("chef_pack_get")
                try:
                    await message.channel.send(f"{message.user.mention} got +1 {get_emoji('chefpack')} Chef Pack from Bake.gg!")
                except Exception:
                    pass

        refresh_button = Button(label="Refresh", emoji="🔄", custom_id="refresh:bakery")
        refresh_button.callback = as_button_callback(bakery.callback)
        grind_row = ActionRow(
            make_grind_button("cookies", "cookie", "🍪", f"{profile.cookies:,}"),
            make_grind_button("coffees", "coffee", "☕", f"{profile.coffees:,}"),
        )

        if user.last_bakegg_send == get_current_week():
            # order already delivered for this week
            view = LayoutView(timeout=VIEW_TIMEOUT)
            view.add_item(await nav_row(profile, "🧩"))
            view.add_item(minigame_row("🍪"))
            view.add_item(
                Container(
                    "## ✅ Order Delivered!",
                    f"+1 {get_emoji('silverpack')} Silver pack, +1 {get_emoji('bakegg_egg')} Bake.gg Cat Egg",
                    f"Next order <t:{get_timestamp_of_next_week()}:R>",
                    "===",
                    (
                        f"➡️ Opening any {get_emoji('bakegg_egg')} Cat Egg in Bake.gg will give you an **exclusive {get_emoji('chefpack')} Chef Pack** "
                        "in Cat Bot, so head over to not miss out!"
                    ),
                    "-# 1 Chef Pack per user per week",
                    "===",
                    ActionRow(Button(label="Invite Bake.gg", url="https://bake.gg/invite?type=user&utm_source=catbot"), refresh_button),
                )
            )
            view.add_item(grind_row)
            return view

        async def deliver(interaction: discord.Interaction) -> None:
            assert message.guild is not None
            if interaction.user != message.user:
                await do_funny(interaction)
                return

            await profile.refresh_from_db()
            await user.refresh_from_db()
            if profile.cookies < 120 or profile.coffees < 140 or profile.cat_Nice < 2:
                await interaction.response.send_message("Your order is not ready yet.", ephemeral=True)
                return
            if user.last_bakegg_send == get_current_week():
                await interaction.response.send_message("You've already delivered this order.", ephemeral=True)
                return

            success = False
            try:
                async with (
                    aiohttp.ClientSession() as session,
                    session.post(
                        "https://auth.bake.gg:2053/reward/catbot",
                        headers={"Authorization": os.environ.get("BAKE_GG_TOKEN", "")},  # i dont believe anyone would ever need to change this
                        json={"user": str(interaction.user.id)},
                    ) as response,
                ):
                    if response.status != 200:
                        logger.warning("Bake.gg reward failed: status=%s body=%s", response.status, await response.text())
                        raise ValueError

                    async with transaction() as conn:
                        u = await User.get_or_create(conn, user_id=message.user.id)
                        p = await Profile.get_or_create(conn, guild_id=message.guild.id, user_id=message.user.id)
                        if p.cookies < 120 or p.coffees < 140 or p.cat_Nice < 2:
                            await interaction.response.send_message("Your order is not ready yet.", ephemeral=True)
                            return
                        if u.last_bakegg_send == get_current_week():
                            await interaction.response.send_message("You've already delivered this order.", ephemeral=True)
                            return

                        p.cookies -= 120
                        p.coffees -= 140
                        p.cat_Nice -= 2
                        p.pack_silver += 1
                        u.last_bakegg_send = get_current_week()
                        await u.save()
                        await p.save()

                    log_stats("bakery_delivered")

                    await interaction.response.edit_message(view=await gen_bakery())
                    success = True
            except Exception:
                await interaction.response.send_message("Failed! Try again later.", ephemeral=True)
                raise

            if success:
                await achemb(interaction, "baker", "followup")

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(await nav_row(profile, "🧩"))
        view.add_item(minigame_row("🍪"))
        order_complete = profile.cookies >= 120 and profile.coffees >= 140 and profile.cat_Nice >= 2
        button = Button(label="Deliver!", style=ButtonStyle.green, disabled=not order_complete)
        button.callback = deliver
        embed = Container(
            "## 📝 Bakery Order",
            "In collaboration with [Bake.gg](https://bake.gg)",
            "__Order Details__",
            f"""🍪 {min(profile.cookies, 120)}/120 {"✅" if profile.cookies >= 120 else ""}
☕ {min(profile.coffees, 140)}/140 {"✅" if profile.coffees >= 140 else ""}
{get_aura_emoji("Nice", profile.cat_auras)} {min(profile.cat_Nice, 2)}/2 {"✅" if profile.cat_Nice >= 2 else ""}""",
            "===",
            "__Order Reward__",
            f"""{get_emoji("bakegg_egg")} 1 Bake.gg Cat Egg\n{get_emoji("silverpack")} 1 Silver Pack""",
            "-# orders can only be done once a week per user",
            "===",
            ActionRow(button, refresh_button),
        )
        view.add_item(embed)
        view.add_item(grind_row)
        return view

    await send_or_edit(message, view=await gen_bakery())


async def minigames(interaction: discord.Interaction):
    assert interaction.guild is not None
    if impostor_check(interaction):
        return await do_funny(interaction)
    profile = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
    view = LayoutView(timeout=VIEW_TIMEOUT)
    view.add_item(await nav_row(profile, "🧩"))
    view.add_item(minigame_row(None))
    await interaction.response.edit_message(view=view)


async def premium(interaction: discord.Interaction):
    assert interaction.guild is not None
    if impostor_check(interaction):
        return await do_funny(interaction)
    profile = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
    view = LayoutView(timeout=VIEW_TIMEOUT)
    view.add_item(await nav_row(profile, "👑"))
    view.add_item(
        Container(
            "## ☔ Cat Rains",
            "Cat Rains make cats spawn super fast for a limited period of time.\nIt's fun and chaotic!",
            "===",
            """🌠 Purchase Cat Rains at least once to unlock supporter perks:
- Bless with Doubled Cats
- Decorative Custom Cat
- Custom Profile Emoji, Image and Color
- Exclusive Cat Stand Role""",
            ActionRow(Button(emoji="🛒", label="Cat Bot Shop", url="https://catbot.shop/")),
            accent_color=Colors.yellow,
        )
    )
    await interaction.response.edit_message(view=view)


@bot.tree.command(description="play slots, roulette and blackcat!")
@discord.app_commands.describe(
    game="The casino game to play!",
)
async def casino(
    message: discord.Interaction,
    game: Literal["slots", "roulette", "blackcat"] | None = None,
):
    if game == "slots":
        return await slots(message)
    if game == "roulette":
        return await roulette(message)
    if game == "blackcat":
        return await blackcat(message)

    if impostor_check(message):
        return await do_funny(message)
    assert message.guild is not None
    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    view = LayoutView(timeout=VIEW_TIMEOUT)
    view.add_item(await nav_row(profile, "🧩"))
    view.add_item(minigame_row("🎰"))
    view.add_item(casino_row(profile, "💰"))
    view.add_item(
        Container(
            "pick a game above to play!",
            "===",
            f"your balance is **{profile.casino_balance:,}** {plural('cat dollar', profile.casino_balance)}",
            f"you earn **100 cat dollars** whenever you complete the vote quest: {get_command_mention('battlepass')}",
            color=Colors.maroon,
        )
    )
    await send_or_edit(message, view=view)


async def slots(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)
    assert message.guild is not None

    debt_debounce = False

    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)

    # this is the silly popup when you click the button
    class SlotsModal(Modal):
        def __init__(self) -> None:
            super().__init__(
                title="place a bet idfk",
                timeout=VIEW_TIMEOUT,
            )

            self.betamount = TextInput(min_length=1, style=discord.TextStyle.short, required=True, placeholder=f"profile: {profile.casino_balance}")
            self.add_item(discord.ui.Label(text="bet amount (in cat dollars)", component=self.betamount))

        async def on_submit(self, interaction: discord.Interaction) -> None:
            await profile.refresh_from_db()

            try:
                bet_amount = int(self.betamount.value)
                if bet_amount <= 0:
                    await interaction.response.send_message("bet amount must be greater than 0", ephemeral=True)
                    return
                if bet_amount > profile.casino_balance:
                    await interaction.response.send_message(f"you dont have enough cat dollars! current balance: {profile.casino_balance}", ephemeral=True)
                    return
            except ValueError:
                await interaction.response.send_message("invalid bet amount", ephemeral=True)
                return

            await play(interaction, bet_amount)

    async def remove_debt(interaction: discord.Interaction) -> None:
        nonlocal message, debt_debounce
        if interaction.user.id != message.user.id or debt_debounce:
            await do_funny(interaction)
            return
        debt_debounce = True
        await profile.refresh_from_db()

        # remove debt
        for i in cattypes:
            profile[f"cat_{i}"] = max(0, profile[f"cat_{i}"])

        await profile.save()
        await interaction.response.send_message("You have removed your debts! Life is wonderful!", ephemeral=True)
        await achemb(interaction, "debt", "followup")

    async def play(interaction: discord.Interaction, bet_amount: int) -> None:
        nonlocal message, debt_debounce
        assert message.guild is not None
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return
        if (message.guild.id, message.user.id) in casino_lock:
            await interaction.response.send_message(
                "you get kicked from the casino because you are already there, and two of you playing at once would cause a glitch in the universe",
                ephemeral=True,
            )
            await achemb(interaction, "paradoxical_gambler", "followup")
            return
        await profile.refresh_from_db()
        await interaction.response.defer()

        profile.casino_balance -= bet_amount
        profile.slot_spins += 1
        await profile.save()

        casino_lock.add((message.guild.id, message.user.id))

        await progress(interaction, profile, "slots2")

        variants = ["🍒", "🍋", "🍇", "🔔", "⭐", ":seven:"]
        reel_durations = [6, 10, 13]

        # the k number is much cycles it will go before stopping + 1
        col1 = random.choices(variants, k=reel_durations[0])
        col2 = random.choices(variants, k=reel_durations[1])
        col3 = random.choices(variants, k=reel_durations[2])

        if message.user.id in rigged_users:
            col1[len(col1) - 2] = ":seven:"
            col2[len(col2) - 2] = ":seven:"
            col3[len(col3) - 2] = ":seven:"

        blank_emoji = get_emoji("empty")
        current1, current2, current3 = 0, 0, 0
        desc = ""
        for slot_loop_ind in range(1, max(reel_durations) - 1):
            current1 = min(len(col1) - 2, slot_loop_ind)
            current2 = min(len(col2) - 2, slot_loop_ind)
            current3 = min(len(col3) - 2, slot_loop_ind)
            desc = ""
            for offset in [-1, 0, 1]:
                if offset == 0:
                    desc += f"➡️ {col1[current1 + offset]} {col2[current2 + offset]} {col3[current3 + offset]} ⬅️\n"
                else:
                    desc += f"{blank_emoji} {col1[current1 + offset]} {col2[current2 + offset]} {col3[current3 + offset]} {blank_emoji}\n"
            view = LayoutView(timeout=1)
            view.add_item(
                Container(
                    "## woo its spinnin",
                    f"your bet is {bet_amount:,} {plural('cat dollar', bet_amount)}",
                    desc,
                    color=Colors.maroon,
                )
            )
            try:
                await interaction.edit_original_response(view=view)
            except Exception:
                pass
            await asyncio.sleep(0.3)

        await profile.refresh_from_db()
        desc = f"your bet was {bet_amount:,} {plural('cat dollar', bet_amount)}\n" + desc
        big_win = False
        title = "womp womp"
        finals = [col1[current1], col2[current2], col3[current3]]
        if finals[0] == finals[1] == finals[2]:
            profile.slot_wins += 1
            if finals[0] == ":seven:":
                title = "BIG WINNER!!!"
                desc = f"*x60 = +{bet_amount * 60}*\n" + desc
                profile.slot_big_wins += 1
                big_win = True
                profile.casino_balance += bet_amount * 60
            else:
                title = "winner!!!"
                desc = f"*x12 = +{bet_amount * 12}*\n" + desc
                profile.casino_balance += bet_amount * 12
            await profile.save()
            await achemb(interaction, "win_slots", "followup")
        elif finals.count(finals[0]) == 2 or finals.count(finals[1]) == 2:
            desc = "*x1*\n" + desc
            title = "refunded..."
            profile.casino_balance += bet_amount
            await profile.save()
        else:
            await profile.save()

        row = ActionRow()

        async def again_callback(interaction: discord.Interaction) -> None:
            if interaction.user.id != message.user.id:
                await do_funny(interaction)
                return
            await profile.refresh_from_db()
            if bet_amount > profile.casino_balance:
                await interaction.response.send_message(f"you dont have enough cat dollars! current balance: {profile.casino_balance}", ephemeral=True)
                return
            await play(interaction, bet_amount)

        b = Button(label="again", style=ButtonStyle.blurple)
        b.callback = again_callback
        row.add_item(b)
        b2 = Button(label="change bet...", style=ButtonStyle.gray)
        b2.callback = modal_select
        row.add_item(b2)

        myview = LayoutView(timeout=VIEW_TIMEOUT)
        myview.add_item(await nav_row(profile, "🧩"))
        myview.add_item(minigame_row("🎰"))
        myview.add_item(casino_row(profile, "🎰"))

        if big_win:
            # check if user has debt in any cat type
            has_debt = False
            for i in cattypes:
                if profile[f"cat_{i}"] < 0:
                    has_debt = True
                    break
            if has_debt:
                debt_debounce = False
                desc += "\n\n**You can remove your debt!**"
                button = Button(label="Remove Debt", style=ButtonStyle.green)
                button.callback = remove_debt
                row.add_item(button)

        casino_lock.discard((message.guild.id, message.user.id))

        result_title = f"## {title}"
        embed = Container(result_title, desc, row, color=Colors.maroon)
        myview.add_item(embed)
        await interaction.edit_original_response(view=myview)

        await achemb(interaction, "gambling_one", "followup")
        if profile.casino_balance == 0:
            await achemb(interaction, "failed_gambler", "followup")
        if profile.blackjacks + profile.slot_spins + profile.roulette_spins >= 50:
            await achemb(interaction, "gambling_two", "followup")
        if big_win:
            await achemb(interaction, "big_win_slots", "followup")

    async def modal_select(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        await interaction.response.send_modal(SlotsModal())

    view = LayoutView(timeout=VIEW_TIMEOUT)
    view.add_item(await nav_row(profile, "🧩"))
    view.add_item(minigame_row("🎰"))
    view.add_item(casino_row(profile, "🎰"))
    b = Button(label="spin", style=ButtonStyle.blurple)
    b.callback = modal_select
    embed = Container(
        "## :slot_machine: the slot machine",
        "each of 3 slots will have 1 of 6 random symbols\n- pair: x1 (refund)\n- win (all 3 the same): x12\n- big win (all 7s): x60",
        ActionRow(b),
        color=Colors.maroon,
    )
    view.add_item(embed)

    await send_or_edit(message, view=view)

    if profile.casino_balance == 0:
        await achemb(message, "failed_gambler", "followup")
    if profile.slot_big_wins > 0:
        await achemb(message, "big_win_slots", "followup")


async def roulette(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)
    assert message.guild is not None
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)

    # this is the silly popup when you click the button
    class RouletteModal(Modal):
        def __init__(self) -> None:
            super().__init__(
                title="place a bet idfk",
                timeout=VIEW_TIMEOUT,
            )

            options = [
                discord.SelectOption(label="Red", emoji="🔴", description="Chance: 18/37, Payout: x2"),
                discord.SelectOption(label="Black", emoji="⚫", description="Chance: 18/37, Payout: x2"),
                discord.SelectOption(label="Odd", emoji="1️⃣", description="Chance: 18/37, Payout: x2"),
                discord.SelectOption(label="Even", emoji="2️⃣", description="Chance: 18/37, Payout: x2"),
                discord.SelectOption(label="Green", emoji="🟢", description="Chance: 1/37, Payout: x36"),
            ]
            self.bettype = discord.ui.Select(min_values=1, max_values=1, required=True, options=options)
            self.add_item(discord.ui.Label(text="choose a bet", component=self.bettype))

            self.betamount = TextInput(min_length=1, style=discord.TextStyle.short, required=True, placeholder=f"max: {user.casino_balance}")
            self.add_item(discord.ui.Label(text="bet amount (in cat dollars)", component=self.betamount))

        async def on_submit(self, interaction: discord.Interaction) -> None:
            await user.refresh_from_db()

            valids = ["red", "black", "green", "even", "odd"]
            if self.bettype.values[0].lower() not in valids:
                await interaction.response.send_message("invalid bet", ephemeral=True)
                return

            try:
                bet_amount = int(self.betamount.value)
                if bet_amount <= 0:
                    await interaction.response.send_message("bet amount must be greater than 0", ephemeral=True)
                    return
                if bet_amount > user.casino_balance:
                    await interaction.response.send_message(f"you dont have enough cat dollars! current balance: {user.casino_balance}", ephemeral=True)
                    return
            except ValueError:
                await interaction.response.send_message("invalid bet amount", ephemeral=True)
                return

            await interaction.response.defer()
            await play(interaction, self.bettype.values[0].lower(), bet_amount)

    async def play(interaction: discord.Interaction, bet_type: str, bet_amount: int) -> None:
        assert message.guild is not None
        if (message.guild.id, message.user.id) in casino_lock:
            await interaction.followup.send(
                "you get kicked from the casino because you are already there, and two of you playing at once would cause a glitch in the universe",
                ephemeral=True,
            )
            await achemb(interaction, "paradoxical_gambler", "followup")
            return

        casino_lock.add((message.guild.id, message.user.id))

        colors = data.roulette_colors

        emoji_map = {
            "red": "🔴",
            "black": "⚫",
            "green": "🟢",
        }

        await user.refresh_from_db()
        final_choice = random.randint(0, 36)
        user.casino_balance -= bet_amount
        user.roulette_spins += 1
        win = False
        funny_win = False
        odd_even_win = False
        desc = f"your bet was {bet_amount:,} {plural('cat dollar', bet_amount)} on {bet_type.capitalize()}"
        if final_choice != 0:
            odd_even_win = (bet_type == "even" and final_choice % 2 == 0) or (bet_type == "odd" and final_choice % 2 == 1)
        if odd_even_win or colors[final_choice] == bet_type:
            if bet_type == "green":
                user.casino_balance += bet_amount * 36
                desc = f"*x36 = +{bet_amount * 36}*\n" + desc
                funny_win = True
            else:
                user.casino_balance += bet_amount * 2
                desc = f"*x2 = +{bet_amount * 2}*\n" + desc
            user.roulette_wins += 1
            win = True
        user.casino_balance = round(user.casino_balance)
        await user.save()

        for wait_time in [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]:
            choice = random.randint(0, 36)
            color = colors[choice]
            view = LayoutView(timeout=1)
            view.add_item(
                Container(
                    "## woo its spinnin",
                    f"your bet is {bet_amount:,} {plural('cat dollar', bet_amount)} on {bet_type.capitalize()}",
                    f"{emoji_map[color]} **{choice}**",
                    color=Colors.maroon,
                )
            )
            await interaction.edit_original_response(view=view)
            await asyncio.sleep(wait_time)

        color = colors[final_choice]

        async def again_callback(interaction: discord.Interaction) -> None:
            if interaction.user != message.user:
                await do_funny(interaction)
                return
            await user.refresh_from_db()
            if bet_amount > user.casino_balance:
                await interaction.response.send_message(f"you dont have enough cat dollars! current balance: {user.casino_balance}", ephemeral=True)
                return
            await interaction.response.defer()
            await play(interaction, bet_type, bet_amount)

        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(await nav_row(user, "🧩"))
        view.add_item(minigame_row("🎰"))
        view.add_item(casino_row(user, "🎡"))
        b = Button(label="again", style=ButtonStyle.blurple)
        b.callback = again_callback
        b2 = Button(label="change bet...", style=ButtonStyle.gray)
        b2.callback = modal_select
        embed = Container(
            "## winner!!!" if win else "## womp womp",
            desc,
            f"{emoji_map[color]} **{final_choice}**",
            ActionRow(b, b2),
            color=Colors.maroon,
        )
        view.add_item(embed)
        await interaction.edit_original_response(view=view)

        casino_lock.discard((message.guild.id, message.user.id))

        await achemb(interaction, "gambling_one", "followup")
        if win:
            await progress(interaction, user, "roulette")
            await achemb(interaction, "roulette_winner", "followup")
        if funny_win:
            await achemb(interaction, "roulette_prodigy", "followup")
        if user.casino_balance == 0:
            await achemb(interaction, "failed_gambler", "followup")
        if user.blackjacks + user.slot_spins + user.roulette_spins >= 50:
            await achemb(interaction, "gambling_two", "followup")

    async def modal_select(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        await interaction.response.send_modal(RouletteModal())

    view = LayoutView(timeout=VIEW_TIMEOUT)
    view.add_item(await nav_row(user, "🧩"))
    view.add_item(minigame_row("🎰"))
    view.add_item(casino_row(user, "🎡"))
    b = Button(label="spin", style=ButtonStyle.blurple)
    b.callback = modal_select
    embed = Container(
        "## 🎡 roulette table",
        "pick a color or odd/even to bet on!",
        ActionRow(b),
        color=Colors.maroon,
    )
    view.add_item(embed)

    await send_or_edit(message, view=view)

    if user.casino_balance == 0:
        await achemb(message, "failed_gambler", "followup")


async def blackcat(message: discord.Interaction):
    if impostor_check(message):
        return await do_funny(message)
    assert message.guild is not None
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)

    class BlackcatModal(Modal):
        def __init__(self) -> None:
            super().__init__(
                title="place a bet idfk",
                timeout=VIEW_TIMEOUT,
            )

            self.betamount = TextInput(min_length=1, style=discord.TextStyle.short, required=True, placeholder=f"max: {user.casino_balance}")
            self.add_item(discord.ui.Label(text="bet amount (in cat dollars)", component=self.betamount))

        async def on_submit(self, interaction: discord.Interaction) -> None:
            await user.refresh_from_db()

            try:
                bet_amount = int(self.betamount.value)
                if bet_amount <= 0:
                    await interaction.response.send_message("bet amount must be greater than 0", ephemeral=True)
                    return
                if bet_amount > user.casino_balance:
                    await interaction.response.send_message(f"you dont have enough cat dollars! current balance: {user.casino_balance}", ephemeral=True)
                    return
            except ValueError:
                await interaction.response.send_message("invalid bet amount", ephemeral=True)
                return

            await play(interaction, bet_amount)

    async def play(interaction: discord.Interaction, bet_amount: int) -> None:
        await user.refresh_from_db()
        user.casino_balance -= bet_amount
        await user.save()

        score = 0
        finished = False

        async def hit_callback(interaction: discord.Interaction) -> None:
            nonlocal score
            if finished:
                return
            if interaction.user != message.user:
                await do_funny(interaction)
                return
            score += random.randint(1, 10)

            if score > 21:
                await finish(interaction, busted=True)
            else:
                await show_game(interaction)

        async def stand_callback(interaction: discord.Interaction) -> None:
            if finished:
                return
            if interaction.user != message.user:
                await do_funny(interaction)
                return
            await finish(interaction, busted=False)

        async def show_game(interaction: discord.Interaction) -> None:
            view = LayoutView(timeout=VIEW_TIMEOUT)
            b = Button(label="increase (1-10)", style=ButtonStyle.green)
            b.callback = hit_callback
            b2 = Button(label="finish", style=ButtonStyle.blurple)
            b2.callback = stand_callback
            embed = Container(
                f"## {score}",
                f"your bet is {bet_amount:,} {plural('cat dollar', bet_amount)}",
                "*get as much as possible without going over 21*",
                ActionRow(b, b2),
                color=Colors.maroon,
            )
            view.add_item(embed)
            await interaction.response.edit_message(view=view)

        async def finish(interaction: discord.Interaction, busted: bool = False) -> None:
            nonlocal score, finished
            if finished:
                return
            finished = True
            assert bot.user is not None

            dealer_score = 0

            if busted:
                await interaction.response.defer()
            else:
                view = LayoutView(timeout=VIEW_TIMEOUT)
                embed = Container(
                    "## cat bot is playing...",
                    f"your bet is {bet_amount:,} {plural('cat dollar', bet_amount)}",
                    f"you: **{score}**",
                    f"{bot.user.name}: **0**",
                    color=Colors.maroon,
                )
                view.add_item(embed)
                await interaction.response.edit_message(view=view)

                while dealer_score < 17:
                    await asyncio.sleep(0.5)
                    dealer_score += random.randint(1, 10)
                    view.remove_item(embed)
                    embed = Container(
                        "## cat bot is playing...",
                        f"your bet is {bet_amount:,} {plural('cat dollar', bet_amount)}",
                        f"you: **{score}**",
                        f"{bot.user.name}: **{dealer_score}**",
                        color=Colors.maroon,
                    )
                    view.add_item(embed)
                    await interaction.edit_original_response(view=view)
                await asyncio.sleep(1)

            await user.refresh_from_db()
            win = not busted and (dealer_score > 21 or score > dealer_score)
            tie = not busted and score == dealer_score
            user.blackjacks += 1
            desc = f"your bet was {bet_amount:,} {plural('cat dollar', bet_amount)}"
            if win:
                user.casino_balance += bet_amount * 2 if score != 21 else int(bet_amount * 2.5)
                user.blackjack_wins += 1
                title = "winner!!!" if score != 21 else "big winner!!!!"
                if score == 21:
                    desc = f"*x2.5 = +{int(bet_amount * 2.5)}*\n" + desc
                else:
                    desc = f"*x2 = +{bet_amount * 2}*\n" + desc
            elif tie:
                user.casino_balance += bet_amount
                title = "refunded..."
            elif busted:
                title = "busted lmao"
            else:
                title = "womp womp"
            await user.save()

            async def again_callback(interaction: discord.Interaction) -> None:
                if interaction.user != message.user:
                    await do_funny(interaction)
                    return
                await user.refresh_from_db()
                if bet_amount > user.casino_balance:
                    await interaction.response.send_message(f"you dont have enough cat dollars! current balance: {user.casino_balance}", ephemeral=True)
                    return
                await play(interaction, bet_amount)

            view = LayoutView(timeout=VIEW_TIMEOUT)
            view.add_item(await nav_row(user, "🧩"))
            view.add_item(minigame_row("🎰"))
            view.add_item(casino_row(user, "🃏"))
            b = Button(label="again", style=ButtonStyle.blurple)
            b.callback = again_callback
            b2 = Button(label="change bet...", style=ButtonStyle.gray)
            b2.callback = modal_select
            embed = Container(
                f"## {title}",
                desc,
                f"you: **{score}**" + (f", {bot.user.name}: **{dealer_score}**" if not busted else ""),
                ActionRow(b, b2),
                color=Colors.maroon,
            )
            view.add_item(embed)
            await interaction.edit_original_response(view=view)

            await achemb(interaction, "gambling_one", "followup")
            if win:
                await achemb(interaction, "blackjacker", "followup")
                await progress(interaction, user, "blackcat")
            if score == 21:
                await achemb(interaction, "twenty_one", "followup")
            if win and score == 0:
                await achemb(interaction, "all_or_nothing", "followup")
            if user.casino_balance == 0:
                await achemb(interaction, "failed_gambler", "followup")
            if user.blackjacks + user.slot_spins + user.roulette_spins >= 50:
                await achemb(interaction, "gambling_two", "followup")

        await show_game(interaction)

    async def modal_select(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        await interaction.response.send_modal(BlackcatModal())

    view = LayoutView(timeout=VIEW_TIMEOUT)
    view.add_item(await nav_row(user, "🧩"))
    view.add_item(minigame_row("🎰"))
    view.add_item(casino_row(user, "🃏"))
    b = Button(label="play", style=ButtonStyle.blurple)
    b.callback = modal_select
    view.add_item(
        Container(
            "## 🃏 blackcat",
            """add random numbers to get as much as possible without going over 21. i will then do the same, and you win if you get more!
- tie: x1 (refund)
- win: x2
- big win (win with 21): x2.5""",
            ActionRow(b),
            color=Colors.maroon,
        )
    )

    await send_or_edit(message, view=view)

    if user.casino_balance == 0:
        await achemb(message, "failed_gambler", "followup")


@bot.tree.command(description="absolute CHAOS")
async def chaos(message: discord.Interaction):
    assert message.guild is not None

    async def click(interaction: discord.Interaction, first: bool = False) -> None:
        assert bot.user is not None
        assert message.guild is not None
        cookies = await _get_pool().fetchrow(
            """INSERT INTO profile (guild_id, user_id, cookies)
            VALUES (666, $1, 1)
            ON CONFLICT (guild_id, user_id)
            DO UPDATE SET cookies = profile.cookies + $2
            RETURNING cookies;""",
            bot.user.id,
            random.randint(0, 1000),
        )
        cookies = cookies["cookies"]

        view = LayoutView(timeout=VIEW_TIMEOUT)
        b = Button(label="Chaos!", style=ButtonStyle.red, emoji="💥")
        b.callback = click
        view.add_item(
            Container(
                f"## {cookies:,}",
                "the number above is global for everyone. click the button to add a random number to it.",
                b,
            )
        )

        if first:
            await interaction.response.send_message(view=view)
        else:
            await interaction.response.edit_message(view=view)

        profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=interaction.user.id)
        if profile.misc_quest.strip() == "chaos":
            await progress(interaction, profile, "chaos")

    await click(message, True)


@bot.tree.command(description="roll a dice")
async def roll(message: discord.Interaction, sides: int | None = None):
    if sides is None:
        sides = 6

    if sides < 0:
        await message.response.send_message("???", ephemeral=True)
        return

    assert message.guild is not None
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)

    if sides == 0:
        if user.sphere_easter_egg < len(data.family_guy_funny_moments):
            await message.response.send_message(data.family_guy_funny_moments[user.sphere_easter_egg], ephemeral=True)
            user.sphere_easter_egg += 1
            await user.save()

            if user.sphere_easter_egg == len(data.family_guy_funny_moments):
                await achemb(message, "sphere_ach", "followup")
        else:
            await message.response.send_message(random.choice(data.family_guy_funny_moments), ephemeral=True)

        return

    dice = data.dice_names.get(str(sides), f"d{sides}")

    view = View(timeout=VIEW_TIMEOUT)
    button = Button(label="Reroll", emoji="🎲", style=ButtonStyle.blurple)
    view.add_item(button)

    roll_number = 0

    async def roll_and_respond(interaction: discord.Interaction, is_first: bool = False) -> None:
        nonlocal roll_number
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        roll_number += 1
        roll = random.randint(1, sides)
        if sides == 2:
            side = "heads" if roll == 1 else "tails"
            text = f"🪙 your coin lands on **{side}** ({roll})"
        else:
            text = f"🎲 your {dice} lands on **{roll}**"

        if is_first:
            await interaction.response.send_message(text, view=view)
        else:
            button.label = f"Reroll ({roll_number})"
            await interaction.response.edit_message(content=text, view=view)

        if sides == 6 and roll == 6:
            await progress(interaction, user, "roll")

    button.callback = roll_and_respond
    await roll_and_respond(message, is_first=True)


@bot.tree.command(description="get a super accurate rating of something")
@discord.app_commands.describe(thing="The thing or person to check", stat="The stat to check")
async def rate(message: discord.Interaction, thing: str, stat: str):
    if len(thing) > 100 or len(stat) > 100:
        await message.response.send_message("thats kinda long", ephemeral=True)
        return
    if thing.lower() == "/rate" and stat.lower() == "correct":
        await message.response.send_message("/rate is 100% correct")
    else:
        await message.response.send_message(f"{thing} is {random.randint(0, 100)}% {stat}")


@bot.tree.command(name="8ball", description="ask the magic catball")
@discord.app_commands.describe(question="your question to the catball")
async def eightball(message: discord.Interaction, question: str):
    if len(question) > 300:
        await message.response.send_message("thats kinda long", ephemeral=True)
        return

    await message.response.send_message(f"{question}\n:8ball: **{random.choice(data.catball_responses)}**")

    await achemb(message, "balling", "followup")


@bot.tree.command(description="the most engaging boring game")
async def pig(message: discord.Interaction):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)
    score = 0
    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)

    async def roll(interaction: discord.Interaction) -> None:
        nonlocal score
        if interaction.user != message.user:
            await do_funny(interaction)
            return

        if score == 0:
            # dont roll 1 on first roll
            roll_result = random.randint(2, 6)
        else:
            roll_result = random.randint(1, 6)

        if roll_result == 1:
            # gg
            last_score = score
            score = 0
            view = LayoutView(timeout=VIEW_TIMEOUT)
            view.add_item(await nav_row(profile, "🧩"))
            view.add_item(minigame_row("🎲"))
            view.add_item(TextDisplay(f"*Oops!* You rolled a **1** and lost your {last_score} score...\nFinal score: 0\nBetter luck next time!"))
            button = Button(label="Play Again", emoji="🎲", style=ButtonStyle.blurple)
            button.callback = roll
            view.add_item(ActionRow(button))
            await interaction.response.edit_message(view=view)
        else:
            score += roll_result
            view = LayoutView(timeout=VIEW_TIMEOUT)
            view.add_item(TextDisplay(f"🎲 +{roll_result}\nCurrent score: {score:,}"))
            button = Button(label="Roll", emoji="🎲", style=ButtonStyle.blurple)
            button.callback = roll
            button2 = Button(label="Save & Finish")
            button2.callback = finish
            view.add_item(ActionRow(button, button2))
            await interaction.response.edit_message(view=view)

    async def finish(interaction: discord.Interaction):
        nonlocal score
        if interaction.user != message.user:
            await do_funny(interaction)
            return
        await profile.refresh_from_db()

        if score > profile.best_pig_score:
            profile.best_pig_score = score
            await profile.save()

        last_score = score
        score = 0
        view = LayoutView(timeout=VIEW_TIMEOUT)
        view.add_item(await nav_row(profile, "🧩"))
        view.add_item(minigame_row("🎲"))
        view.add_item(TextDisplay(f"*Congrats!*\nYou finished with {last_score} score!"))
        button = Button(label="Play Again", emoji="🎲", style=ButtonStyle.blurple)
        button.callback = roll
        view.add_item(ActionRow(button))
        await interaction.response.edit_message(view=view)

        if last_score >= 40:
            await progress(interaction, profile, "pig")
        if last_score >= 50:
            await achemb(interaction, "pig50", "followup")
        if last_score >= 100:
            await achemb(interaction, "pig100", "followup")

    view = LayoutView(timeout=VIEW_TIMEOUT)
    button = Button(label="Play!", emoji="🎲", style=ButtonStyle.blurple)
    button.callback = roll
    view.add_item(await nav_row(profile, "🧩"))
    view.add_item(minigame_row("🎲"))
    view.add_item(
        Container(
            f"""🎲 Pig is a simple dice game.
You repeatedly roll a die. The number it lands on gets added to your score, then you can either roll the die again, or finish and save your current score.
*However*, if you roll a 1, you lose and your score gets voided.

Your current best score is **{profile.best_pig_score:,}**.""",
            ActionRow(button),
        )
    )
    await send_or_edit(message, view=view)


@bot.tree.command(description="get a reminder in the future (+- 1 minute)")
@discord.app_commands.describe(
    days="in how many days",
    hours="in how many hours",
    minutes="in how many minutes (+- 1 minute)",
    text="what to remind",
)
async def remind(
    message: discord.Interaction,
    days: int | None = None,
    hours: int | None = None,
    minutes: int | None = None,
    text: str | None = None,
):
    assert message.guild is not None
    if not days:
        days = 0
    if not hours:
        hours = 0
    if not minutes:
        minutes = 0
    if not text:
        text = "Reminder!"

    goal_time = int(time.time() + (days * 86400) + (hours * 3600) + (minutes * 60))
    if goal_time > time.time() + (86400 * 365 * 20):
        await message.response.send_message("cats do not live for that long", ephemeral=True)
        return
    if len(text) > 1900:
        await message.response.send_message("thats too long", ephemeral=True)
        return
    if goal_time < 0:
        await message.response.send_message("cat cant time travel (yet)", ephemeral=True)
        return
    msg = await message.response.send_message(f"🔔 ok, <t:{goal_time}:R> (+- 1 min) ill remind you of:\n{text}")
    assert isinstance(msg.resource, discord.InteractionMessage)
    message_link = msg.resource.jump_url
    text += f"\n\n*This is a [reminder](<{message_link}>) you set.*"
    await Reminder.create(user_id=message.user.id, text=text, time=goal_time)
    profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    profile.reminders_set += 1
    await profile.save()
    await achemb(message, "reminder", "followup")  # the ai autocomplete thing suggested this and its actually a cool ach


if config.WORDNIK_API_KEY:

    @bot.tree.command(description="define a word")
    async def define(message: discord.Interaction, word: str):
        word = word.lower()
        try:
            async with (
                aiohttp.ClientSession() as session,
                session.get(
                    f"https://api.wordnik.com/v4/word.json/{word}/definitions?api_key={config.WORDNIK_API_KEY}&useCanonical=true&includeTags=false&includeRelated=false&limit=69",
                    headers={"User-Agent": "CatBot/1.0 https://github.com/milenakos/cat-bot"},
                ) as response,
            ):
                data = await response.json()

                # lazily filter some things
                text = (await response.text()).lower()

                # sometimes the api returns results without definitions, so we search for the first one which has a definition
                for i in data:
                    if "text" in i:
                        clean_data = re.sub(re.compile("<.*?>"), "", i["text"])
                        await message.response.send_message(
                            f"__{word}__\n{clean_data}\n-# [{i['attributionText']}](<{i['attributionUrl']}>) Powered by [Wordnik](<{i['wordnikUrl']}>)",
                            ephemeral=any(test in text for test in ["vulgar", "slur", "offensive", "profane", "insult", "abusive", "derogatory"]),
                        )
                        await achemb(message, "define", "followup")
                        return

                raise LookupError
        except Exception:
            await message.response.send_message("no definition found", ephemeral=True)


BOUNTY_SLOTS = ("one", "two", "three")


def catnip_rarity_emojis() -> list[str]:
    return [get_emoji(name.lower()) for name in data.catnip_rarities]


def _bounty_title(bid: int, total: int, btype: str) -> str:
    if bid == 0:
        return f"Catch {total} {plural('cat', total)}"
    if bid == 1:
        return f"Catch {total} {btype} {plural('cat', total)}"
    return f"Catch {total} {btype} or rarer {plural('cat', total)}"


def _bounty_matches(bid: int, btype: str, cattype: str) -> bool:
    if bid == 0:
        return True
    if bid == 1:
        return cattype == btype
    return cattypes.index(cattype) >= cattypes.index(btype)


def _bounties_are_complete(user: Profile) -> bool:
    return all(user[f"bounty_progress_{slot}"] >= user[f"bounty_total_{slot}"] for slot in BOUNTY_SLOTS[: user.bounties])


def _bounty_progress_segments(user: Profile, segments: int = 10) -> int:
    if not (slots := BOUNTY_SLOTS[: user.bounties]):
        return segments

    average_progress = sum(user[f"bounty_progress_{slot}"] / user[f"bounty_total_{slot}"] for slot in slots) / len(slots)
    return max(0, min(segments, int(average_progress * segments)))


async def bounty(message: discord.Message, user: Profile, cattype: str) -> None:
    if user.hibernation or user.catnip_active < time.time():
        return

    raining = await is_rain_active(message.channel.id)
    newly_completed_titles = []
    completed_count = 0

    for slot in BOUNTY_SLOTS[: user.bounties]:
        bid = user[f"bounty_id_{slot}"]
        progress = user[f"bounty_progress_{slot}"]
        total = user[f"bounty_total_{slot}"]
        btype = user[f"bounty_type_{slot}"]

        if progress < total and _bounty_matches(bid, btype, cattype):
            progress = min(progress + 1, total)
            user[f"bounty_progress_{slot}"] = progress
            if progress >= total:
                newly_completed_titles.append(_bounty_title(bid, total, btype))

        if progress >= total:
            completed_count += 1

    await user.save()

    if catnip_list["levels"][user.catnip_level]["bonus"]:
        b_progress = user.bounty_progress_bonus
        b_total = user.bounty_total_bonus
        if b_progress < b_total:
            bid = user.bounty_id_bonus
            btype = user.bounty_type_bonus
            bonus_title = _bounty_title(bid, b_total, btype)
            if _bounty_matches(bid, btype, cattype):
                user.bounty_progress_bonus = min(b_progress + 1, b_total)
            if user.bounty_progress_bonus >= b_total:
                view = LayoutView(timeout=1)
                view.add_item(TextDisplay(f"<@{user.user_id}>"))
                embed = Container(
                    f"{get_emoji('catnip')} Mafia Level {user.catnip_level}",
                    f"## ✅ {bonus_title}",
                    f"Reroll Bounty Complete!\nGo to {get_command_mention('catnip')} to reroll a perk!",
                    accent_color=Colors.green,
                )
                view.add_item(embed)
                if not (raining and await try_dm(user.user_id, view=view)):
                    await message.channel.send(view=view)
                user.reroll = False
                user.reroll_level = 0
            await user.save()

    for title in newly_completed_titles:
        log_stats("bounty_complete", {"title": title})
        colored = _bounty_progress_segments(user)
        progress_line = get_emoji("staring_square") * colored + "⬛" * (10 - colored)
        if completed_count == user.bounties:
            description = f"{progress_line}\nAll Bounties Complete!\nGo to {get_command_mention('catnip')} to pay up and pick a perk!"
        else:
            description = f"{progress_line}\n{completed_count}/{user.bounties} Bounties Complete"
        view = LayoutView(timeout=1)
        view.add_item(TextDisplay(f"<@{user.user_id}>"))
        embed = Container(
            f"{get_emoji('catnip')} Mafia Level {user.catnip_level}",
            f"## ✅ {title}",
            description,
            accent_color=Colors.green,
        )
        view.add_item(embed)
        user.bounties_complete += 1
        if user.bounties_complete >= 5:
            await achemb(message, "bounty_novice", "reply")
        if user.bounties_complete >= 20:
            await achemb(message, "bounty_hunter", "reply")
        if user.bounties_complete >= 100:
            await achemb(message, "bounty_lord", "reply")
        if not (raining and await try_dm(user.user_id, view=view)):
            await message.channel.send(view=view)
        await user.save()


async def set_mafia_offer(level: int, user: Profile) -> None:
    if user.catnip_level == 0:
        user.catnip_amount = 0
        return
    level_data = catnip_list["levels"][level]
    vt = level_data["cost"]
    cattype = "Fine"
    value = None
    for _ in range(100):
        cattype = random.choice(cattypes)
        value = CAT_VALUES[cattype]
        if value <= vt:
            break
    assert value is not None
    amount = max(1, round(vt / value))
    user.catnip_price = cattype
    user.catnip_amount = amount
    await user.save()


async def set_bounties(level: int, user: Profile) -> None:
    if user.catnip_level == 0:
        user.bounties = 0
        return
    bounties = await get_bounties(level)
    bonus_check = catnip_list["levels"][level + 1]["bonus"]
    if level == 10 and user.bounty_progress_bonus != user.bounty_total_bonus and user.catnip_active > 86400:
        bonus_check = False
    if bonus_check:
        bonus = bounties.pop()
        user.bounty_id_bonus = bonus["id"]
        user.bounty_type_bonus = bonus["cat_type"]
        user.bounty_total_bonus = bonus["amount"]
        user.bounty_progress_bonus = bonus["progress"]
    else:
        bounties = bounties[:-1]
    user.bounties = len(bounties)

    for index, slot in enumerate(BOUNTY_SLOTS):
        bounty = bounties[index] if index < len(bounties) else None
        user[f"bounty_id_{slot}"] = bounty["id"] if bounty else None
        user[f"bounty_type_{slot}"] = bounty["cat_type"] if bounty else None
        user[f"bounty_total_{slot}"] = bounty["amount"] if bounty else 1
        user[f"bounty_progress_{slot}"] = bounty["progress"] if bounty else 0

    await user.save()


async def get_bounties(level: int) -> list[dict]:
    level_data = catnip_list["levels"][level + 1]
    bounties: list[dict] = []
    num_bounties = level_data["bounty_amount"]
    avg_cats_needed = level_data["bounty_difficulty"]
    num_max = level_data["max_amount"]
    used_types: set[str] = set()
    used_rarities: set[int] = set()

    def try_add(bounty: dict) -> bool:
        if bounty["amount"] > num_max:
            return False
        bounties.append(bounty)
        return True

    tries = 0
    max_tries = 1000 * num_bounties
    while len(bounties) < num_bounties + 1 and tries < max_tries:
        tries += 1
        bounty_type = random.choice(["rarity", "specific", "any"])
        variation = random.uniform(0.85, 1.15)
        if len(bounties) == num_bounties:
            variation *= 1.5  # bonus bounty

        if bounty_type == "rarity":
            rarity_i = random.randint(2, len(cattypes) - 2)
            while True:
                rarity = cattypes[rarity_i]
                prob = sum(data.type_dict[t] for t in cattypes[rarity_i:]) / TOTAL_CAT_WEIGHT
                base_amount = max(1, round(avg_cats_needed * prob))
                expected_total = base_amount / prob if prob > 0 else float("inf")
                if abs(expected_total - avg_cats_needed) / avg_cats_needed <= 0.2 or rarity_i == 0:
                    break
                rarity_i -= 1
            if rarity_i in used_rarities:
                continue
            amount = max(1, round(base_amount * variation))
            if try_add(
                {
                    "id": 2,
                    "progress": 0,
                    "cat_type": rarity,
                    "amount": amount,
                    "desc": f"Catch {amount} {plural('cat', amount)} of {rarity} rarity and above",
                }
            ):
                used_rarities.add(rarity_i)

        elif bounty_type == "any":
            if any(b["id"] == 0 for b in bounties):
                continue
            amount = max(1, round(avg_cats_needed * variation / 2))
            try_add({"id": 0, "progress": 0, "cat_type": "", "amount": amount, "desc": f"Catch {amount} {plural('cat', amount)} of any kind"})

        else:
            available = [cat for cat in cattypes if cat not in used_types]
            if not available:
                continue
            base_amount = None
            cat_type = None
            candidates = available.copy()
            while candidates:
                cat_type = random.choice(candidates)
                candidates.remove(cat_type)
                base_amount = avg_cats_needed * (data.type_dict[cat_type] / TOTAL_CAT_WEIGHT)
                if base_amount > 0.8:
                    break
            if base_amount is None or cat_type is None:
                continue
            amount = max(1, round(base_amount * variation))
            if level > 4 and amount < 4:
                continue  # prevent too luck-based bounties
            if try_add(
                {
                    "id": 1,
                    "progress": 0,
                    "cat_type": cat_type,
                    "amount": amount,
                    "desc": f"Catch {amount} {get_emoji(cat_type.lower() + 'cat')} {plural('cat', amount)}",
                }
            ):
                used_types.add(cat_type)

    return bounties


async def get_perks(level: int, user: Profile, do_rain: bool = True) -> list[dict]:
    weights = catnip_list["levels"][level]["weights"]
    rarity_names = list(weights.keys())
    perks = catnip_list["perks"]
    owned_ids = {perks[int(perk.split("_")[1]) - 1]["id"] for perk in user.perks or []}
    current_perks: list[dict] = []
    used_ids: set[str] = set()

    for _ in range(3):
        roll = random.randint(1, 1000) / 10
        cumulative = 0.0
        current_rarity = rarity_names[0]
        for rarity, weight in weights.items():
            cumulative += weight
            if roll <= cumulative:
                current_rarity = rarity
                break
        rarity_index = rarity_names.index(current_rarity)

        selected_perk = None
        for _ in range(100):
            roll = random.randint(1, 100)
            cumulative = 0.0
            for i, perk in enumerate(perks, start=1):
                cumulative += perk["weight"]
                if perk["id"] in used_ids or (perk["exclusive"] == 1 and perk["id"] in owned_ids):
                    continue
                if perk["id"] == "rain_boost" and not do_rain:
                    continue
                if all("pack" in p["id"] for p in current_perks) and "pack" in perk["id"]:
                    continue
                if roll > cumulative:
                    continue
                effect = perk["values"][rarity_index]
                if effect == 0:
                    continue
                selected_perk = {
                    "id": perk["id"],
                    "name": perk["name"],
                    "values": perk["values"],
                    "rarity": current_rarity,
                    "uuid": f"{rarity_index}_{i}",
                    "effect": effect,
                }
                break
            if selected_perk:
                break

        if selected_perk:
            used_ids.add(selected_perk["id"])
            current_perks.append(selected_perk)

    return current_perks


async def level_down(user: Profile, message: discord.Interaction, ephemeral: bool = False) -> discord.ui.Container | None:
    if user.catnip_level == 0:
        return

    user.catnip_level -= 1
    user.catnip_active = 0

    user.hibernation = True

    for number in BOUNTY_SLOTS:
        user[f"bounty_id_{number}"] = 0
        user[f"bounty_type_{number}"] = ""
        user[f"bounty_total_{number}"] = 1
        user[f"bounty_progress_{number}"] = 0

    user.catnip_total_cats = 0

    user.first_quote_seen = False

    removed_perk = None
    if user.perks:
        h = list(user.perks)
        removed_perk = h.pop()
        user.perks = h[:]

    await set_bounties(user.catnip_level, user)
    await set_mafia_offer(user.catnip_level, user)
    await user.save()

    name = catnip_list["quotes"][user.catnip_level]["name"]
    quote = catnip_list["quotes"][user.catnip_level]["quotes"]["leveldown"].replace("jeremysus", get_emoji("jeremysus"))
    removed_line = ""

    if user.perks and removed_perk:
        perk_rarity = int(removed_perk.split("_")[0])
        perk_data = catnip_list["perks"][int(removed_perk.split("_")[1]) - 1]
        removed_line = f"\nYou lost your **{perk_data['name']} ({data.catnip_rarities[perk_rarity]})** perk."

    embed = Container(
        "## ❌ Mafia Level Failed",
        f"**{name}**: *{quote}*\n\nLevel {user.catnip_level + 1} bounties failed!\nYou're now on level {user.catnip_level}.{removed_line}",
        color=Colors.red,
    )

    log_stats("level_down", {"to": str(user.catnip_level)})

    if ephemeral:
        return embed

    view = LayoutView(timeout=1)
    view.add_item(TextDisplay(f"<@{user.user_id}>"))
    view.add_item(embed)
    assert isinstance(message.channel, GuildMessageable)
    await message.channel.send(view=view)


async def mafia_cutscene(interaction: discord.Interaction, user: Profile) -> None:
    # YAPPATRON
    text1 = """You feel satisfied with yourself. I just defeated the Godfather, Bailey! I'm on top of the world now!
Little did you know, it was foolish to believe it was over just yet.
You stare Bailey down, and realize just how bizarre he is. He's very large for a cat… he wags his tail… he just feels wrong. But then, you hear it.
*Bark! Bark!*
Oh no."""
    text2 = """You immediately run. You know that he will probably be able to outpace you, but you do have a bit of a head start.
There's a split in the alley.
Left would lead to the hideout, but you'll never get there in time.
Right, however, leads to a dead end.
Which way do you go?"""
    text3a = """You dash to the left. You can see the cat door ahead, but you'll never make it out in time.
You call out for help, and think back to all of those people you defeated.
Whiskers, the Lucians, Jinx, Jeremy, Sofia.
Would any of them be willing to save you?"""
    text3b = """You dash to the right. As you turn the corner and approach the dead end, you realize that while he may go faster, you can jump higher.
You back up against the wall, wait for him to approach… and jump.
You get over him, and run the other way. With a head start, you can get into the hideout.
But Bailey isn't done yet.
He's trying to break in. You think back to all of those people you defeated.
Whiskers, the Lucians, Jinx, Jeremy, Sofia.
Would any of them be willing to save you?"""
    text4 = """You see Jinx come out first. Whiskers is just behind him.
Jeremy doesn't take much longer. The Lucians come out too, though reluctantly.
Finally, Sofia scowls and approaches.
Bailey knew he could take down one cat. Two wouldn't be that hard. But seven..?
\"This isn't the end of this...\"
Bailey puts his head down, and scampers off. But you aren't done.
You and your crew chase after him. He runs, until you corner him. He goes into the building behind him… but it's the Cat Police Station.
As you return to your hideout, you hear a howl in the distance."""

    async def button3_callback(interaction: discord.Interaction):
        await interaction.response.edit_message(content=text4, view=None)
        user.thanksforplaying = False
        user.cutscene = 1
        await user.save()
        await achemb(interaction, "thanksforplaying", "followup")

    async def button2a_callback(interaction: discord.Interaction):
        myview3 = View(timeout=VIEW_TIMEOUT)
        button3 = Button(label="Next", style=ButtonStyle.blurple)
        button3.callback = button3_callback
        myview3.add_item(button3)
        await interaction.response.edit_message(content=text3a, view=myview3)

    async def button2b_callback(interaction: discord.Interaction):
        myview3 = View(timeout=VIEW_TIMEOUT)
        button3 = Button(label="Next", style=ButtonStyle.blurple)
        button3.callback = button3_callback
        myview3.add_item(button3)
        await interaction.response.edit_message(content=text3b, view=myview3)

    async def button1_callback(interaction: discord.Interaction):
        myview2 = View(timeout=VIEW_TIMEOUT)
        button2a = Button(label="Left", style=ButtonStyle.red)
        button2b = Button(label="Right", style=ButtonStyle.green)
        button2a.callback = button2a_callback
        button2b.callback = button2b_callback
        myview2.add_item(button2a)
        myview2.add_item(button2b)
        await interaction.response.edit_message(content=text2, view=myview2)

    user.thanksforplaying = True
    await user.save()

    myview1 = View(timeout=VIEW_TIMEOUT)
    button1 = Button(label="RUN!", style=ButtonStyle.blurple)
    button1.callback = button1_callback
    myview1.add_item(button1)
    await interaction.followup.send(content=text1, view=myview1, ephemeral=True)


async def mafia_cutscene2(interaction: discord.Interaction, user: Profile) -> None:
    text1 = """Why? What do you gain from this? What's the point?
You've gone too far. You defeated Bailey, and I was proud of you for that.
But you kept going. Just for slightly more cats.
You never cared about the people. It was all for you."""
    text2 = """I got too greedy myself. I took over the mafia far too young.
I wanted more, and more, and more. But I never went as far as you did.
I took over catnip production, and took so much for myself.
Eventually, though, someone took away my catnip.
And I realized how I had taken so much catnip, that the whole world was limited to about 4 doses a week."""
    text3 = """But you. You've left nothing for the others. You've made the most powerful catnip, but at what cost?
I can't stop you. No one can. I guess the only question is: will you stay here to torment us? Or fight on, against the world itself?
[More content coming soon! Congrats on actually making it to level 10, that's quite a feat.]"""
    text4a = """...Really? I thought you would continue your path of destruction.
So fine. Continue to torment us. You've won. Are you happy now?"""
    text4b = """woa you looked at the code! crazy. btw stella is cute"""

    async def button3a_callback(interaction: discord.Interaction):
        await interaction.response.edit_message(content=text4a, view=None)
        user.mafia_win = False
        user.cutscene = 2
        await user.save()
        await achemb(interaction, "mafia_win", "followup")

    async def button3b_callback(interaction: discord.Interaction):
        await interaction.response.edit_message(content=text4b, view=None)

    async def button2_callback(interaction: discord.Interaction):
        myview3 = View(timeout=VIEW_TIMEOUT)
        button3a = Button(label="Stay", style=ButtonStyle.green)
        button3b = Button(label="Continue", style=ButtonStyle.red, disabled=True)
        button3a.callback = button3a_callback
        button3b.callback = button3b_callback
        myview3.add_item(button3a)
        myview3.add_item(button3b)
        await interaction.response.edit_message(content=text3, view=myview3)

    async def button1_callback(interaction: discord.Interaction):
        myview2 = View(timeout=VIEW_TIMEOUT)
        button2 = Button(label="Next", style=ButtonStyle.blurple)
        button2.callback = button2_callback
        myview2.add_item(button2)
        await interaction.response.edit_message(content=text2, view=myview2)

    user.mafia_win = True
    await user.save()

    myview1 = View(timeout=VIEW_TIMEOUT)
    button1 = Button(label="'uhhhh'", style=ButtonStyle.blurple)
    button1.callback = button1_callback
    myview1.add_item(button1)
    await interaction.followup.send(content=text1, view=myview1, ephemeral=True)


def get_vote_streak_bonus(vote_streak: int) -> float:
    hundreds, remainder = divmod(vote_streak, 100)
    duration_bonus = sum(6000 / level for level in range(1, hundreds + 1))
    duration_bonus += 60 * remainder / (hundreds + 1)
    return duration_bonus


def describe_perk(perk: str, global_user: User, *, effect: float | None = None) -> tuple[int, dict, str]:
    perk_rarity = int(perk.split("_")[0])
    perk_data = catnip_list["perks"][int(perk.split("_")[1]) - 1]
    if effect is None:
        effect = perk_data["values"][perk_rarity]
    assert effect is not None
    duration_bonus = get_vote_streak_bonus(global_user.vote_streak)
    desc = (
        perk_data.get("desc", "")
        .replace("percent", f"{effect:,}")
        .replace("triple_none", f"{effect / 2:g}")
        .replace("timer_add_streak", f"{duration_bonus / 60:g}")
    )
    return perk_rarity, perk_data, desc


@bot.tree.command(description="..?")
async def catnip(message: discord.Interaction):
    assert message.guild is not None
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    server = await Server.get_or_create(server_id=message.guild.id)

    if not user.dark_market_active:
        await message.response.send_message("You don't have access to the catnip yet. Catch more cats to unlock it!", ephemeral=True)
        return

    level_down_embed = None
    if user.catnip_active < time.time() and not user.hibernation and user.catnip_level > 0:
        level_down_embed = await level_down(user, message, True)
        assert level_down_embed is not None

    if user.catnip_amount == 0:
        await set_mafia_offer(user.catnip_level, user)

    if user.bounties == 0:
        await set_bounties(user.catnip_level, user)

    if len(user.perks) + 1 < user.catnip_level:
        user.perk_selected = False
        await user.save()

    if len(user.perks) + 1 > user.catnip_level:
        user.perks = user.perks[:-1]
        await user.save()

    level = user.catnip_level

    async def pay_catnip(interaction: discord.Interaction) -> None:
        await user.refresh_from_db()
        if level != user.catnip_level:
            await interaction.response.send_message("nice try", ephemeral=True)
            return
        if not _bounties_are_complete(user):
            await interaction.response.send_message("You haven't completed your bounties yet!", ephemeral=True)
            return
        if not user.perk_selected:
            await interaction.response.send_message("You haven't selected a perk from your previous level yet!", ephemeral=True)
            return
        if user.catnip_price:
            if user[f"cat_{user.catnip_price}"] < user.catnip_amount:
                need_more = user.catnip_amount - user[f"cat_{user.catnip_price}"]
                await interaction.response.send_message(
                    f"You don't have enough cats to pay up!\nYou need {need_more} more {user.catnip_price} {plural('cat', need_more)}.", ephemeral=True
                )
                return
            user[f"cat_{user.catnip_price}"] -= user.catnip_amount

        trigger_cutscene = False
        if user.catnip_level != 10:
            user.catnip_level += 1
            user.hibernation = True
            if user.catnip_level == 1:
                user.catnip_active = int(time.time()) + 3600
                user.perk_selected = True  # we do a bit of lying
            else:
                user.perk_selected = False
        else:
            user.hibernation = True
            trigger_cutscene = True
        user.catnip_bought += 1
        user.first_quote_seen = False
        user.reroll = True
        user.reroll_level = 0
        user.perk1 = ""
        user.perk2 = ""
        user.perk3 = ""

        user.highest_catnip_level = max(user.highest_catnip_level, user.catnip_level)

        await user.save()
        await set_bounties(user.catnip_level, user)
        await set_mafia_offer(user.catnip_level, user)

        log_stats("level_down", {"to": str(user.catnip_level)})

        if user.catnip_level > 1 and not trigger_cutscene:
            await perk_screen(interaction)
        else:
            await interaction.response.edit_message(view=await gen_main())

        if user.catnip_level == 8 and user.cutscene == 0:
            await mafia_cutscene(interaction, user)
        elif user.catnip_level == 10 and not trigger_cutscene:
            text = """The point of catnip IS NOT TO KEEP LEVELLING UP FOREVER.
You are meant to go up and down levels.
You get absolutely no benefit from completing level 10.
You can stop. That's okay. Seriously."""
            await interaction.followup.send(content=text, ephemeral=True)
        elif trigger_cutscene and user.cutscene <= 1:
            await mafia_cutscene2(interaction, user)

    async def reroll(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
        await user.refresh_from_db()

        if user.reroll:
            await interaction.response.send_message("your die rerolls through the floor", ephemeral=True)
            return
        if not user.perk_selected:
            await interaction.response.send_message("You need to select a perk from your current level first!", ephemeral=True)
            return

        await perk_screen(interaction, True)

    async def slot_screen(interaction: discord.Interaction, new_perk: str) -> None:
        assert interaction.guild is not None
        global_user = await User.get_or_create(user_id=interaction.user.id)
        user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
        await user.refresh_from_db()

        rarity_colors = catnip_rarity_emojis()
        emojied_options = {}
        user_perks = user.perks or []

        new_rarity, new_data, new_desc = describe_perk(new_perk, global_user)
        new_text = f"{rarity_colors[new_rarity]} __{new_data.get('name', '')}__ ({data.catnip_rarities[new_rarity]})\n{new_desc}"

        for index, perk in enumerate(user_perks):
            perk_rarity, perk_data, desc = describe_perk(perk, global_user)
            emojied_options[index + 1] = (
                f"{perk_data.get('name', '')} ({data.catnip_rarities[perk_rarity]})",
                rarity_colors[perk_rarity],
                desc.replace("**", ""),
            )

        async def replace_perk(interaction: discord.Interaction, slot: str) -> None:
            await user.refresh_from_db()
            if user.reroll:
                await interaction.response.send_message("your die rerolls through the floor", ephemeral=True)
                return
            if new_perk not in (user.perk1, user.perk2, user.perk3):
                await interaction.response.send_message("That perk is no longer available to pick.", ephemeral=True)
                return

            h = list(user.perks) if user.perks else []
            index = int(slot) - 1
            if not 0 <= index < len(h):
                await interaction.response.send_message(f"Failed to reroll! Perk slot {slot} not found. (Count: {len(h)})", ephemeral=True)
                return

            h[index] = new_perk
            user.perks = h.copy()
            user.reroll = True
            user.reroll_level = 0
            user.perk1 = ""
            user.perk2 = ""
            user.perk3 = ""
            await user.save()

            log_stats("perk_reroll", {"level": str(user.catnip_level)})

            await interaction.response.edit_message(view=await gen_main())

        myview = LayoutView(timeout=VIEW_TIMEOUT)
        options = [discord.SelectOption(label=t, emoji=e, description=d, value=str(k)) for k, (t, e, d) in emojied_options.items()]
        perk_select = Select(
            "rr_type",
            placeholder="Select a perk to replace",
            options=options,
            on_select=replace_perk,
        )
        myview.add_item(Container("# Select a perk to replace", f"Replacing with:\n{new_text}", ActionRow(perk_select)))
        await interaction.response.edit_message(view=myview)

    async def view_perks(interaction: discord.Interaction) -> None:
        assert interaction.guild is not None
        global_user = await User.get_or_create(user_id=interaction.user.id)
        user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
        await user.refresh_from_db()
        perks = catnip_list["perks"]
        rarity_colors = catnip_rarity_emojis()
        user_perks = user.perks

        perk_values: dict[str, float] = {}
        perk_emojis: dict[str, list[str]] = {}
        for perk in user_perks:
            perk_rarity, perk_data, _ = describe_perk(perk, global_user)
            perk_id = perk_data["id"]
            perk_values[perk_id] = perk_values.get(perk_id, 0) + perk_data["values"][perk_rarity]
            perk_emojis.setdefault(perk_id, []).append(rarity_colors[perk_rarity])

        myview = LayoutView(timeout=VIEW_TIMEOUT)
        perk_embed = Container("# Your Perks")

        double_chance = perk_values.get("double", 0)
        triple_chance = perk_values.get("triple_none", 0)
        none_chance = triple_chance / 2
        single_chance = 100 - triple_chance - none_chance - double_chance
        if single_chance < 0:
            single_chance = 0
            double_chance = 100 - triple_chance - none_chance
        if double_chance < 0:
            double_chance = 0
            none_chance = 33
            triple_chance = 67
        perk_values["double"] = double_chance
        perk_values["triple_none"] = triple_chance
        perk_values["none"] = none_chance
        perk_values["double_boost"] = min(100, perk_values.get("double_boost", 0))

        # non-pack perks
        for current_perk in [
            "double",
            "triple_none",
            "triple_ach",
            "double_first",
            "double_boost",
            "rain_boost",
            "bonus_catcher",
            "timer_add",
            "timer_add_streak",
        ]:
            if current_perk not in perk_emojis:
                continue
            perk_data = next(i for i in perks if i["id"] == current_perk)
            emojis = "".join(perk_emojis[current_perk])
            value = perk_values[current_perk]
            duration_bonus = get_vote_streak_bonus(global_user.vote_streak)
            desc = (
                perk_data["desc"]
                .replace("percent", f"{value:g}")
                .replace("triple_none", f"{perk_values['none']:g}")
                .replace("timer_add_streak", f"{duration_bonus / 60:g}")
            )
            if current_perk == "double_first":
                desc += f" ({max(0, value - user.catnip_total_cats)} remaining)"
            perk_embed.add_item(TextDisplay(f"{emojis} __{perk_data['name']}__\n{desc}"))

        # pack perks
        has_pack_perks = any("_pack" in key for key in perk_emojis)
        if has_pack_perks:
            pack_string = "__Pack Catcher__\n"
            for current_perk in ["wooden_pack", "stone_pack", "bronze_pack", "silver_pack", "gold_pack", "platinum_pack"]:
                if current_perk not in perk_emojis:
                    continue
                perk_data = next(i for i in perks if i["id"] == current_perk)
                emojis = "".join(perk_emojis[current_perk])
                value = perk_values[current_perk]
                pack_emoji = get_emoji(current_perk.replace("_", ""))
                pack_string += f"{emojis} **{value:g}%** chance for {pack_emoji}\n"
            perk_embed.add_item(TextDisplay(pack_string.strip()))

        async def send_breakdown(interaction: discord.Interaction) -> None:
            view = LayoutView(timeout=1)
            embed = Container()
            for level_num, perk in enumerate(user_perks):
                perk_rarity, perk_data, desc = describe_perk(perk, global_user)
                embed.add_item(TextDisplay(f"{rarity_colors[perk_rarity]} __{perk_data.get('name', '')}__ (Level {level_num + 2})\n{desc}"))
            view.add_item(embed)
            await interaction.response.send_message(view=view, ephemeral=True)

        if len(user_perks) == 0:
            perk_embed.add_item(TextDisplay("You have no perks!"))
        elif len(user_perks) > 2:
            perk_embed.add_item(Separator())
            breakdown_button = Button(label="Level Breakdown")
            breakdown_button.callback = send_breakdown
            perk_embed.add_item(ActionRow(breakdown_button))

        myview.add_item(perk_embed)
        await interaction.response.send_message(view=myview, ephemeral=True)

    async def perk_screen(interaction: discord.Interaction, reroll: bool = False) -> None:
        assert interaction.guild is not None
        global_user = await User.get_or_create(user_id=interaction.user.id)
        user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)

        async def select_perk(interaction: discord.Interaction) -> None:
            await user.refresh_from_db()
            if user.perk_selected and not reroll:
                await interaction.response.send_message("You have already selected a perk.", ephemeral=True)
                return
            if reroll and user.reroll:
                await interaction.response.send_message("your die rerolls through the floor", ephemeral=True)
                return
            if reroll:
                if not interaction.custom_id or interaction.custom_id not in (user.perk1, user.perk2, user.perk3):
                    await interaction.response.send_message("That perk is no longer available to pick.", ephemeral=True)
                    return
                await slot_screen(interaction, interaction.custom_id)
                return

            h = list(user.perks) if user.perks else []
            user.perk_selected = True
            assert interaction.custom_id is not None
            h.append(interaction.custom_id)
            user.perks = h.copy()
            user.perk1 = ""
            user.perk2 = ""
            user.perk3 = ""
            await user.save()
            log_stats("perk_select", {"level": str(user.catnip_level)})
            await interaction.response.edit_message(view=await gen_main())

        if user.perk_selected and not reroll:
            await interaction.response.send_message("You have already selected a perk.", ephemeral=True)
            return
        if reroll and user.reroll:
            await interaction.response.send_message("your die rerolls through the floor", ephemeral=True)
            return

        rarity_colors = catnip_rarity_emojis()
        myview = LayoutView(timeout=VIEW_TIMEOUT)
        perk_embed = Container("# Select one of these perks!")
        if reroll:
            perk_embed.add_item(TextDisplay("Pick a perk, then choose which of your current perks it replaces."))

        if user.perk1 and user.perk2 and user.perk3 and (not reroll or user.reroll_level == -1):
            perk_uuids = [user.perk1, user.perk2, user.perk3]
        else:
            perk_uuids = [p["uuid"] for p in await get_perks(user.catnip_level, user, server.do_rain)]

        for perk in perk_uuids:
            rarity, perk_data, desc = describe_perk(perk, global_user)
            button = Button(label="Select", style=ButtonStyle.blurple, custom_id=perk)
            button.callback = select_perk
            perk_embed.add_item(
                Section(
                    f"## {rarity_colors[rarity]} {perk_data.get('name', '')} ({data.catnip_rarities[rarity]})",
                    desc,
                    button,
                )
            )

        user.perk1 = perk_uuids[0] if len(perk_uuids) > 0 else "None"
        user.perk2 = perk_uuids[1] if len(perk_uuids) > 1 else "None"
        user.perk3 = perk_uuids[2] if len(perk_uuids) > 2 else "None"
        if reroll:
            user.reroll_level = -1
        await user.save()

        perk_embed.add_item(TextDisplay("-# The catnip timer will not start until you begin your bounties."))
        myview.add_item(perk_embed)
        await interaction.response.edit_message(view=myview)

    async def help_screen(interaction: discord.Interaction) -> None:
        desc = """Catnip is a prestige system where you pay cats to join your mafia and get perks and bounties!"

❓ **How it works:**
- Press the "Begin" button to join the mafia and get your first perk and bounties.
- Complete your bounties and pay the fee again to level up and get more perks and better bounties!
- If you fail to pay in time, you will level down and lose your most recent perk.
- The timer only starts after you press "Begin Bounties".

⭐ **Perks:**
Perks give you various bonuses like a chance to double cats cought, a chance of getting packs, etc.
You can view your current perks with the "View Perks" button.

⬆️ **Bounties:**
Bounties are tasks you need to complete before you can level up. They involve catching a certain number of cats of specific types or rarities.
You can view your current bounties in the catnip menu."""
        view = LayoutView(timeout=1)
        view.add_item(Container(desc))
        await interaction.response.send_message(view=view, ephemeral=True)

    async def start_bounties(user_id: int) -> None:
        duration = catnip_list["levels"][user.catnip_level]["duration"]
        has_streak_perk = any(catnip_list["perks"][int(perk.split("_")[1]) - 1]["id"] == "timer_add_streak" for perk in user.perks or [])
        duration_bonus = 0
        if has_streak_perk:
            global_user = await User.get_or_create(user_id=user_id)
            duration_bonus = get_vote_streak_bonus(global_user.vote_streak)

        user.hibernation = False
        user.catnip_total_cats = 0
        user.catnip_active = int(time.time()) + 3600 * duration + duration_bonus
        await user.save()
        log_stats("bounties_start", {"level": str(user.catnip_level)})

    async def begin_bounties(interaction: discord.Interaction) -> None:
        if not user.hibernation:
            await interaction.response.send_message("nice try", ephemeral=True)
            return

        async def confirm_begin(interaction: discord.Interaction) -> None:
            await start_bounties(interaction.user.id)
            await interaction.response.edit_message(content="Bounties started!", view=None)
            await main_message.edit(view=await gen_main())

        should_confirm = user.catnip_active > time.time() and user.catnip_level >= 2
        if should_confirm:
            confirmation_view = View(timeout=VIEW_TIMEOUT)
            button = Button(label="Begin Anyway", style=ButtonStyle.red)
            button.callback = confirm_begin
            confirmation_view.add_item(button)
            await interaction.response.send_message(
                f"""Your catnip expires <t:{user.catnip_active}:R>.
Are you sure you want to start your bounties now?
This will remove the remaining perk time you have.""",
                view=confirmation_view,
                ephemeral=True,
            )
            return

        await start_bounties(interaction.user.id)
        await interaction.response.edit_message(view=await gen_main())

    async def refresh(interaction: discord.Interaction) -> None:
        if interaction.user != message.user:
            return await do_funny(interaction)
        await user.refresh_from_db()
        await interaction.response.edit_message(view=await gen_main())

    async def gen_main() -> LayoutView:
        await user.refresh_from_db()
        level = user.catnip_level
        level_data = catnip_list["levels"][level]
        rank = level_data["name"]
        change = level_data["change"]
        duration = level_data["duration"]
        bonus = level_data["bonus"]
        bounty_data = catnip_list["bounties"]
        cat_type = user.catnip_price
        amount = user.catnip_amount
        quote_list = catnip_list["quotes"][level - 1]["quotes"]
        all_complete = True
        bounties_complete = 0
        bonus_complete = False
        name = ""

        desc = []

        if user.catnip_level > 0 and user.catnip_level < 11:
            bounties = ""

            def format_bounty(bounty_numstr: str) -> None:
                nonlocal bounties, all_complete, bonus_complete, bounties_complete
                bounty_id = user[f"bounty_id_{bounty_numstr}"]
                bounty_type = user[f"bounty_type_{bounty_numstr}"]
                bounty_total = user[f"bounty_total_{bounty_numstr}"]
                bounty_progress = user[f"bounty_progress_{bounty_numstr}"]

                bounties += "\n- "
                if bounty_progress == bounty_total:
                    bounties += "✅ "
                    if bounty_numstr == "bonus":
                        bonus_complete = True
                    else:
                        bounties_complete += 1
                elif bounty_numstr != "bonus":
                    all_complete = False

                if bounty_progress == 0:
                    bounties += f"{bounty_data[bounty_id]['desc']}".replace("X", str(bounty_total))
                else:
                    bounties += f"{bounty_data[bounty_id]['desc']}".replace("X", str(bounty_total - bounty_progress) + " more")

                icon = get_aura_emoji(bounty_type, user.cat_auras) if bounty_type else ""
                bounties = bounties.replace("type", f"{icon} {bounty_type}")

            if not user.hibernation:
                if user.bounties == 1:
                    bounties += "**__Bounty:__**"
                else:
                    bounties += "**__Bounties:__**"

                for slot in BOUNTY_SLOTS[: user.bounties]:
                    format_bounty(slot)
                if bonus:
                    bounties += "\n**__Reroll Bounty:__**"
                    format_bounty("bonus")

                desc.append(bounties.strip())

                if not all_complete:
                    desc.append(f"**Pay Up!** {amount} {get_aura_emoji(cat_type, user.cat_auras)} {cat_type} after completing your bounties")
                else:
                    desc.append(f"**Pay Up!** {amount} {get_aura_emoji(cat_type, user.cat_auras)} {cat_type} to proceed")
            else:
                desc.append("Press **Begin Bounties** to view your bounties and cost!")
                desc.append("The timer for leveling up will **not start** until you begin your bounties.")
                if user.catnip_active > time.time():
                    desc.append(f"Perks expire <t:{user.catnip_active}:R>")
                all_complete = False

            if not user.first_quote_seen:
                quote = quote_list["first"]
                user.first_quote_seen = True
                await user.save()
            elif all_complete:
                quote = random.choice(quote_list["levelup"])
            else:
                quote = random.choice(quote_list["normal"])
            name = catnip_list["quotes"][level - 1]["name"]
            desc.insert(0, f"**{name}**: *{quote}*")

            desc.append("===")
            colored = _bounty_progress_segments(user)
            desc.append(
                f"\n\n**Level {level}** - {change}\n{level} " + get_emoji("staring_square") * colored + "⬛" * (10 - colored) + f" {min(10, level + 1)}"
            )

            if not user.hibernation:
                if user.catnip_active - int(time.time()) < 1800:
                    desc.append(f"**Hurry!** Levels down <t:{user.catnip_active}:R> ({duration}h total)")
                elif user.catnip_active > time.time():
                    desc.append(f"Levels down <t:{user.catnip_active}:R> ({duration}h total)")

        myview = LayoutView(timeout=VIEW_TIMEOUT)

        filename = f"{name.replace(' ', '')}.png"
        if name == "Whiskers" and user.catnip_level == 10:
            filename = "WhiskersII.png"
        if name == "Jeremy" and random.randint(1, 100) == 69:
            filename = "sus.png"

        filename = f"{config.GIT_REPO_LINK}/assets/images/mafia/{filename}"

        if not desc:
            embed = Container(f"# Mafia - {rank} (Level {level})")
        else:
            embed = Container(Section(f"# Mafia - {rank} (Level {level})", desc[0], desc[1], Thumbnail(filename)), *desc[2:])
        action_row = ActionRow()

        if not user.perk_selected:
            button3 = Button(label="Select Perk", style=ButtonStyle.red)
            button3.callback = perk_screen
            action_row.add_item(button3)

        if bonus_complete and not user.reroll:
            button4 = Button(label="Reroll Perk!", style=ButtonStyle.green)
            button4.callback = reroll
            action_row.add_item(button4)
        if user.catnip_level == 0:
            button = Button(label="Begin.", style=ButtonStyle.blurple)
            button.callback = pay_catnip
            action_row.add_item(button)
        elif user.hibernation:
            button = Button(label="Begin Bounties", style=ButtonStyle.blurple)
            button.callback = begin_bounties
            action_row.add_item(button)
        elif user.catnip_level < 11:

            async def reroll_warning(interaction: discord.Interaction):
                async def abandon_ship(interaction: discord.Interaction):
                    await interaction.response.edit_message(view=await gen_main())

                view2 = LayoutView(timeout=VIEW_TIMEOUT)
                button = Button(label="Continue", style=ButtonStyle.red)
                button.callback = pay_catnip
                cancel_button = Button(label="Hold on...")
                cancel_button.callback = abandon_ship
                view2.add_item(TextDisplay("Warning: You will lose your reroll if you level up now. Use it first.\nStill continue?"))
                view2.add_item(ActionRow(button, cancel_button))
                await interaction.response.edit_message(view=view2)

            button = Button(label="Pay Up!", style=ButtonStyle.blurple)
            if user.bounty_progress_bonus == user.bounty_total_bonus and user.catnip_level >= 7 and not user.reroll:
                button.callback = reroll_warning
            else:
                button.callback = pay_catnip
            button.disabled = not all_complete
            action_row.add_item(button)

        if user.catnip_level > 0:
            button1 = Button(label="View Perks", style=ButtonStyle.gray)
            button1.callback = view_perks
            action_row.add_item(button1)

        button2 = Button(emoji="💡", label="Help", style=ButtonStyle.gray)
        button2.callback = help_screen
        action_row.add_item(button2)

        embed.add_item(action_row)
        myview.add_item(embed)

        refresh_button = Button(emoji="🔄", label="Refresh", style=ButtonStyle.blurple)
        refresh_button.callback = refresh
        myview.add_item(ActionRow(refresh_button))

        return myview

    await message.response.send_message(view=await gen_main(), ephemeral=True)
    main_message = await message.original_response()

    if level_down_embed:
        view = LayoutView(timeout=1)
        view.add_item(level_down_embed)
        await message.followup.send(view=view, ephemeral=True)
    await achemb(message, "dark_market", "followup")
    if user.cutscene >= 1:
        await achemb(message, "thanksforplaying", "followup")
    if user.cutscene == 2:
        await achemb(message, "mafia_win", "followup")


@bot.tree.command(description="View your achievements (achs)")
async def achievements(message: discord.Interaction):
    assert message.guild is not None
    if impostor_check(message):
        return await do_funny(message)
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    global_user = await User.get_or_create(user_id=message.user.id)

    diffs = ["", "(Trivial)", "(Easy)", "(Normal)", "(Hard)", "(Insane)", "(Demonic)"]

    # this is a single page of the achievement list
    async def gen_page(interaction: discord.Interaction):
        if message.user != interaction.user:
            return await do_funny(interaction)
        category = interaction.custom_id
        assert category is not None

        await user.refresh_from_db()
        await global_user.refresh_from_db()
        unlocked, total_achs = count_achievements(user)

        ach_ids = get_category_achs(category)
        unlocked_achs = sum([bool(user[k]) for k in ach_ids])

        view = LayoutView(timeout=VIEW_TIMEOUT)
        embed = Container(f"## {get_emoji('ach')}{get_emoji(data.ach_categories[category])} {category}")

        if category == "Museum":
            embed.add_item(TextDisplay("Achievements in this category are no longer obtainable, and don't count towards anything."))
        else:
            embed.add_item(TextDisplay(f"Total: {unlocked}/{total_achs}\nCategory: {unlocked_achs}/{len(ach_ids)}"))

        # pass 1
        depths = {category: []}
        children = {category: []}
        for ach_id in ach_ids:
            parent = ach_list[ach_id]["parent"]
            depths[ach_id] = depths[parent].copy() + [parent]
            children[ach_id] = []
            children[parent].append(ach_id)

        # pass 2
        do_render = set()
        for ach_id in ach_ids:
            if ach_list[ach_id]["parent"] == category and category != "Museum":
                do_render.add(ach_id)
            if not user[ach_id]:
                continue
            adds = depths[ach_id] + children[ach_id]
            do_render.add(ach_id)
            for elem in adds:
                do_render.add(elem)

        # pass 3
        last_rendered = {}
        for ach_id in ach_ids:
            if ach_id in do_render:
                last_rendered[ach_list[ach_id]["parent"]] = ach_id

        # final render pass
        lines = []
        for ach_id in ach_ids:
            if ach_id not in do_render:
                continue
            unlocked = user[ach_id]
            ach_data = ach_list[ach_id]
            if ach_id == "thanksforplaying" and unlocked:
                ach_data["title"] = "Catnip Addict"
                ach_data["description"] = "Uncover the mafia's truth"
            breadcrumbs = ""
            chain = depths[ach_id]
            for i in range(1, len(chain)):
                if i == len(chain) - 1:
                    name = "line_end" if last_rendered.get(chain[i]) == ach_id else "line_split"
                    if not user[chain[i]]:
                        name += "_dead"
                    elif not unlocked:
                        name += "_inactive"
                    breadcrumbs += get_emoji(name)
                else:
                    breadcrumbs += get_emoji("line" if last_rendered.get(chain[i]) != chain[i + 1] else "empty")
            emoji_name = "ach"
            if ach_data["difficulty"] == 6:
                emoji_name = "demonic_" + emoji_name
            if not unlocked:
                emoji_name = "no_" + emoji_name
            icon = get_emoji(emoji_name)
            suffix = ach_data["description"] if unlocked else diffs[ach_data["difficulty"]]
            lines.append(f"-# {breadcrumbs}{icon} **{ach_data['title']}** *{suffix}*")

        if len(lines) != len(ach_ids) and category != "Museum":
            lines.append(f"-# *+{len(ach_ids) - len(lines)} undiscovered*")

        embed.add_item(Separator())
        embed.add_item(TextDisplay("\n".join(lines)))
        view.add_item(embed)
        await interaction.response.send_message(view=view, ephemeral=True)

    async def gen_main(interaction: discord.Interaction) -> None:
        if message.user != interaction.user:
            return await do_funny(interaction)
        await user.refresh_from_db()
        await global_user.refresh_from_db()
        unlocked, total_achs = count_achievements(user)

        view = LayoutView(timeout=VIEW_TIMEOUT)
        embed = Container(
            f"## {get_emoji('ach')} Achievements ({unlocked}/{total_achs})",
            "**Achievements** are goals within Cat Bot which let you discover various features and track your progress. "
            "If you are ever unsure on what to do, try completing some!",
        )

        # recommended achs
        diff_map = {i: [] for i in range(1, 7)}
        for ach_id in ach_names:
            ach_data = ach_list[ach_id]
            parent = ach_data["parent"]
            is_category = parent in data.ach_categories
            if user[ach_id] or (not is_category and not user[parent]) or parent == "Museum":
                continue
            difficulty = ach_data["difficulty"]
            parent_title = parent if is_category else ach_list[parent]["title"]
            icon = get_emoji("no_ach") if difficulty != 6 else get_emoji("no_demonic_ach")
            diff_map[difficulty].append(f"{icon} **{ach_data['title']}** from {parent_title} *{diffs[difficulty]}*")
        for v in diff_map.values():
            random.shuffle(v)
        picks = [value for values in diff_map.values() for value in values][:5]
        if picks:
            embed.add_item(TextDisplay(f"Here are some ideas:\n{'\n'.join(picks)}"))
            embed.add_item(Separator())

        # category buttons
        buttons = []
        for title, category_emoji in data.ach_categories.items():
            ach_ids = get_category_achs(title)
            unlocked_achs = sum([bool(user[k]) for k in ach_ids])
            if unlocked_achs == 0 and title == "Museum":
                continue
            button = Button(
                label=title + (f" ({unlocked_achs}/{len(ach_ids)})" if title != "Museum" else ""),
                emoji=get_emoji(category_emoji),
                style=ButtonStyle.blurple,
                custom_id=title,
            )
            button.callback = gen_page
            buttons.append(button)

        for i in range(0, len(buttons), 2):
            embed.add_item(ActionRow(*buttons[i : i + 2]))

        button = Button(label="Refresh", emoji="🔄", style=ButtonStyle.blurple, custom_id="refresh:achievements")
        button.callback = as_button_callback(achievements.callback)
        view.add_item(await nav_row(user, "ach"))
        view.add_item(embed)
        view.add_item(ActionRow(button))
        await send_or_edit(interaction, view=view)

    await gen_main(message)

    if global_user.tutorial_state == 6:
        global_user.tutorial_state = 7
        await global_user.save()
        await message.followup.send(view=await get_tutorial_view(message.user.id), ephemeral=True)

    await finale(message, user)


@bot.tree.command(name="catch", description="Catch someone in 4k")
async def catch_tip(message: discord.Interaction):
    await message.response.send_message(
        f"""Nope, that's the wrong way to do this.
Right Click/Long Hold a message you want to catch > Select `Apps` in the popup > \"{get_emoji("staring_cat")} catch\"""",
        ephemeral=True,
    )


async def catch(message: discord.Interaction, msg: discord.Message):
    assert message.guild is not None
    assert isinstance(message.channel, GuildMessageable)
    assert bot.user is not None
    if message.user.id in catchcooldown:
        await message.response.send_message("your phone is overheating bro chill", ephemeral=True)
        return

    try:
        member = await message.guild.fetch_member(msg.author.id)
    except Exception:
        member = msg.author

    try:
        result = await bot.loop.run_in_executor(None, msg2img.msg2img, msg, member)
    except Exception:
        try:
            await message.response.send_message("failed")
        except Exception:
            pass
        return

    try:
        await message.response.send_message("cought in 4k", file=result)
    except Exception:
        try:
            await message.response.send_message("failed")
        except Exception:
            pass

    catchcooldown.add(message.user.id)

    await achemb(message, "4k", "followup")

    if msg.author.id == bot.user.id and "cought in 4k" in msg.content:
        await achemb(message, "8k", "followup")

    try:
        is_cat = (await Channel.get(channel_id=message.channel.id)).cat
    except Exception:
        is_cat = False

    if int(is_cat) == int(msg.id):
        await achemb(message, "not_like_that", "followup")


async def refresh_auras(message: discord.Interaction | discord.Message, specific_cat: str | None = None) -> None:
    guild_id = get_guild_id(message)

    def aura_case(idx: int, cat: str, total: str, maximum: str) -> str:
        column = f'p."cat_{cat}"'
        aura = f"p.cat_auras[{idx}]"
        cleared = f"CASE WHEN {aura} IN ('y', 'c', 'p', 'a') THEN ' ' ELSE {aura} END"
        return (
            f"CASE WHEN COALESCE({maximum}, 0) = 0 THEN {cleared} "
            f"WHEN {aura} = 'r' THEN 'r' "
            f"WHEN {column} = {maximum} THEN 'a' "
            f"WHEN {column} > {total} * 0.07 THEN 'p' "
            f"WHEN {column} > {total} * 0.04 THEN 'c' "
            f"WHEN {column} > {total} * 0.02 THEN 'y' "
            f"WHEN {aura} IN ('y', 'c', 'p', 'a') THEN ' ' "
            f"ELSE {aura} END"
        )

    if specific_cat is not None:
        idx = cattypes.index(specific_cat) + 1  # PostgreSQL array indexes start at 1.
        column = f'"cat_{specific_cat}"'
        new_aura = aura_case(idx, specific_cat, "stats.total", "stats.maximum")
        await _get_pool().execute(
            f"""
            WITH stats AS (
                SELECT SUM({column}) AS total, MAX({column}) AS maximum
                FROM profile
                WHERE guild_id = $1 AND {column} > 0
            )
            UPDATE profile AS p
            SET cat_auras[{idx}] = {new_aura}
            FROM stats
            WHERE p.guild_id = $1
              AND (p.{column} > 0 OR p.cat_auras[{idx}] IN ('y', 'c', 'p', 'a'))
              AND p.cat_auras[{idx}] IS DISTINCT FROM {new_aura}
            """,
            guild_id,
        )
        return

    stats = ", ".join(
        f'SUM("cat_{cat}") FILTER (WHERE "cat_{cat}" > 0) AS total_{idx}, MAX("cat_{cat}") FILTER (WHERE "cat_{cat}" > 0) AS maximum_{idx}'
        for idx, cat in enumerate(cattypes, start=1)
    )
    auras = ", ".join(aura_case(idx, cat, f"stats.total_{idx}", f"stats.maximum_{idx}") for idx, cat in enumerate(cattypes, start=1))
    await _get_pool().execute(
        f"""
        WITH stats AS (
            SELECT {stats}
            FROM profile
            WHERE guild_id = $1
        ),
        computed AS (
            SELECT p.id, ARRAY[{auras}]::char(1)[] AS new_auras
            FROM profile AS p, stats
            WHERE p.guild_id = $1
        )
        UPDATE profile AS p
        SET cat_auras = computed.new_auras
        FROM computed
        WHERE p.id = computed.id
          AND p.cat_auras IS DISTINCT FROM computed.new_auras
        """,
        guild_id,
    )


# color-code order for the /leaderboards Aura tab (rainbow is most valuable)
AURA_ORDER = data.aura_display_names.keys()


def aura_emoji(code: str) -> str:
    return get_emoji(data.aura_display_names[code].lower())


def ranked_metric(column: str, *, asc: bool = False) -> tuple[str, str]:
    op = "<" if asc else ">"
    return (
        f"{column} {'ASC' if asc else 'DESC'}, user_id ASC",
        f"(entry.{column} {op} target.{column}) OR (entry.{column} = target.{column} AND entry.user_id < target.user_id)",
    )


async def rainbow_aura_autocomplete(interaction: discord.Interaction, current: str) -> list[discord.app_commands.Choice[str]]:
    assert interaction.guild is not None
    user = await Profile.get_or_create(guild_id=interaction.guild.id, user_id=interaction.user.id)
    return [
        discord.app_commands.Choice(name=choice, value=choice)
        for idx, choice in enumerate(cattypes)
        if user.cat_auras[idx] == "r" and current.lower() in choice.lower()
    ][:25]


@bot.tree.command(description="permanently discard a rainbow aura")
@discord.app_commands.describe(rainbow_aura="the rainbow aura to discard forever (a long time!)")
@discord.app_commands.autocomplete(rainbow_aura=rainbow_aura_autocomplete)
async def discardrainbowaura(message: discord.Interaction, rainbow_aura: str):
    assert message.guild is not None

    if rainbow_aura not in cattypes:
        await message.response.send_message("bro what", ephemeral=True)
        return

    type_idx = cattypes.index(rainbow_aura)
    user = await Profile.get_or_create(guild_id=message.guild.id, user_id=message.user.id)
    if user.cat_auras[type_idx] != "r":
        await message.response.send_message(f"you dont have a rainbow aura for {rainbow_aura}", ephemeral=True)
        return

    async def confirm(interaction: discord.Interaction):
        assert interaction.guild is not None
        if interaction.user.id != message.user.id:
            await do_funny(interaction)
            return

        await user.refresh_from_db()
        if user.cat_auras[type_idx] != "r":
            await interaction.response.edit_message(content=f"you no longer have a rainbow aura for {rainbow_aura}", view=None)
            return

        new_auras = user.cat_auras.copy()
        new_auras[type_idx] = " "
        user.cat_auras = new_auras
        await user.save()
        await interaction.response.edit_message(content=f"Rainbow Aura for {rainbow_aura} discarded!", view=None)

    view = View(timeout=VIEW_TIMEOUT)
    button = Button(label="Confirm")
    button.callback = confirm
    view.add_item(button)
    await message.response.send_message(f"Are you sure you want to completely discard your {rainbow_aura} Rainbow aura forever?", view=view, ephemeral=True)


@bot.tree.command(description="View the leaderboards (lbs)")
@discord.app_commands.rename(leaderboard_type="type")
@discord.app_commands.describe(
    leaderboard_type="The leaderboard type to view!",
    cat_type="The cat type to view (only for the Cats leaderboard)",
    locked="Whether to remove page switch buttons to prevent tampering",
)
@discord.app_commands.autocomplete(cat_type=lb_type_autocomplete)
async def leaderboards(
    message: discord.Interaction,
    leaderboard_type: Literal[
        "Cats",
        "Catches",
        "Value",
        "Fast",
        "Slow",
        "Cattlepass",
        "Cookies",
        "Coffees",
        "Fish",
        "Pig",
        "Cat Dollars",
        "Prisms",
        "Aura",
        "Rain Started",
    ]
    | None = None,
    cat_type: str | None = None,
    locked: bool | None = None,
):
    if not leaderboard_type:
        leaderboard_type = "Cats"
    if not locked:
        locked = False
    if cat_type and cat_type not in cattypes + ["All"]:
        await message.response.send_message("invalid cattype", ephemeral=True)
        return

    page_number = 0
    last_page = 0

    # this fat function handles a single page
    async def lb_handler(interaction: discord.Interaction, type: str, do_edit: bool = True, specific_cat: str | None = "All") -> None:
        nonlocal message, page_number, last_page
        assert message.guild is not None
        if not specific_cat:
            specific_cat = "All"

        # leaderboard top amount
        show_amount = 15

        async def fetch_ranked(query: str, order_by: str, ahead_of: str, *args) -> tuple[list, list]:
            nonlocal page_number, last_page
            user_parameter = len(args) + 1
            offset_parameter = user_parameter + 1
            top_query = f"SELECT * FROM ({query}) AS leaderboard ORDER BY {order_by} LIMIT ${user_parameter} OFFSET ${offset_parameter}"
            count_query = f"SELECT COUNT(*) FROM ({query}) AS leaderboard"
            rank_query = f"""
                SELECT target.*, 1 + (
                    SELECT COUNT(*) FROM ({query}) AS entry WHERE {ahead_of}
                ) AS placement
                FROM ({query}) AS target
                WHERE target.user_id = ${user_parameter}
            """

            offset = page_number * show_amount
            fetches = [
                _get_pool().fetch(top_query, *args, show_amount, offset),
                _get_pool().fetchval(count_query, *args),
                _get_pool().fetchrow(rank_query, *args, interaction.user.id),
            ]
            if interaction.user.id != message.user.id:
                fetches.append(_get_pool().fetchrow(rank_query, *args, message.user.id))
            results = await asyncio.gather(*fetches)
            top_rows, total_count, interaction_row = results[0], results[1], results[2]
            message_row = interaction_row if interaction.user.id == message.user.id else results[3]

            if not isinstance(total_count, int):
                total_count = 0
            last_page = max(0, (total_count - 1) // show_amount) if total_count else 0
            if page_number > last_page:
                page_number = last_page
                top_rows = await _get_pool().fetch(top_query, *args, show_amount, page_number * show_amount)

            page_rows = list(top_rows)
            result = list(page_rows)
            visible_user_ids = {row["user_id"] for row in result}
            for row in (interaction_row, message_row):
                if row is None:
                    continue
                assert isinstance(row, asyncpg.Record)
                if row["user_id"] not in visible_user_ids:
                    result.append(row)
                    visible_user_ids.add(row["user_id"])
            return page_rows, result

        string = ""
        bp_season = None
        unit = None
        final_value = None
        catalog_section = None
        cutoff_footer = False
        guild_id = message.guild.id
        query = order = ahead = None
        args: list = [guild_id]

        if type == "Aura":
            unit = "auras"
            if specific_cat in AURA_ORDER:
                query = (
                    f"SELECT user_id, (SELECT COUNT(*) FROM unnest(cat_auras) v WHERE v = '{specific_cat}') AS aura_count "
                    f"FROM profile WHERE guild_id = $1 AND (SELECT COUNT(*) FROM unnest(cat_auras) v WHERE v = '{specific_cat}') > 0"
                )
                order, ahead = ranked_metric("aura_count")
                final_value = "aura_count"
            else:
                # no yeah good luck
                count_selects = ", ".join(f"(SELECT COUNT(*) FROM unnest(cat_auras) v WHERE v = '{a}') AS count_{a}" for a in AURA_ORDER)
                total_select = "(" + " + ".join(f"(SELECT COUNT(*) FROM unnest(cat_auras) v WHERE v = '{a}')" for a in AURA_ORDER) + ") AS aura_total"
                query = (
                    f"SELECT user_id, {count_selects}, {total_select} FROM profile "
                    "WHERE guild_id = $1 AND EXISTS (SELECT 1 FROM unnest(cat_auras) v WHERE v != ' ')"
                )
                order = "count_r DESC, count_a DESC, count_p DESC, count_c DESC, count_y DESC, user_id ASC"
                aura_cols = [f"count_{a}" for a in AURA_ORDER]
                ahead_parts = []
                for i, col in enumerate(aura_cols):
                    equal_prev = " AND ".join(f"entry.{c} = target.{c}" for c in aura_cols[:i])
                    prefix = f"({equal_prev}) AND " if equal_prev else ""
                    ahead_parts.append(f"({prefix}entry.{col} > target.{col})")
                equal_all = " AND ".join(f"entry.{c} = target.{c}" for c in aura_cols)
                ahead_parts.append(f"({equal_all} AND entry.user_id < target.user_id)")
                ahead = " OR ".join(ahead_parts)
                final_value = "aura_total"
        elif type in data.simple_lbs:
            unit, col, where = data.simple_lbs[type]
            query = f"SELECT user_id, {col} FROM profile WHERE guild_id = $1 AND {where}"
            order, ahead = ranked_metric(col)
            final_value = col
        else:
            match type:
                case "Cats":
                    unit = "cats"
                    catalog_button = Button(label="Catalogue")
                    catalog_button.callback = as_button_callback(catalogue.callback)
                    if specific_cat != "All":
                        col = f'"cat_{specific_cat}"'
                        query = f"SELECT user_id, {col}, cat_auras FROM profile WHERE guild_id = $1 AND {col} > 0"
                        order, ahead = ranked_metric(col)
                        final_value = f"cat_{specific_cat}"
                        cat_count = await Profile.sum(final_value, f"guild_id = {guild_id}")
                        catalog_section = Section(f"Total {specific_cat}s: {cat_count:,}", catalog_button)
                    else:
                        # dynamically generate sum expression, cast each value to bigint first to handle large totals
                        cat_columns = [f'CAST("cat_{c}" AS BIGINT)' for c in cattypes]
                        sum_expression = RawSQL("(" + " + ".join(cat_columns) + ") AS final_value")
                        query = f"SELECT user_id, {sum_expression} FROM profile WHERE guild_id = $1"
                        order, ahead = ranked_metric("final_value")
                        final_value = "final_value"

                        # find rarest
                        rarest_counts = await _get_pool().fetchrow(
                            "SELECT "
                            + ", ".join(f'COUNT(*) FILTER (WHERE "cat_{cat}" > 0) AS "{cat}"' for cat in cattypes)
                            + " FROM profile WHERE guild_id = $1",
                            guild_id,
                        )
                        rarest = next((cat for cat in reversed(cattypes) if rarest_counts[cat]), None)

                        if rarest and specific_cat != rarest:
                            holder_count = rarest_counts[rarest]
                            holder_rows = await _get_pool().fetch(
                                f'SELECT user_id FROM profile WHERE guild_id = $1 AND "cat_{rarest}" > 0 LIMIT 10',
                                guild_id,
                            )
                            catmoji = get_emoji(rarest.lower() + "cat")
                            joined = f"{holder_count} people" if holder_count > 10 else ", ".join(f"<@{row['user_id']}>" for row in holder_rows)
                            catalog_section = Section(f"Rarest cat: {catmoji} ({joined}'s)", catalog_button)
                case "Catches":
                    unit = "catches"
                    query = "SELECT user_id, total_catches FROM profile WHERE guild_id = $1 AND total_catches > 0"
                    order, ahead = ranked_metric("total_catches")
                    final_value = "total_catches"
                    cutoff_footer = bool(
                        await _get_pool().fetchval(
                            "SELECT EXISTS(SELECT 1 FROM profile WHERE guild_id = $1 AND new_user = false)",
                            guild_id,
                        )
                    )
                case "Value":
                    unit = "value"
                    total_sum_expr = RawSQL("(" + " + ".join(f'({CAT_VALUES[i]}) * "cat_{i}"' for i in cattypes if i) + ") AS final_value")
                    query = f"SELECT user_id, {total_sum_expr} FROM profile WHERE guild_id = $1"
                    order, ahead = ranked_metric("final_value")
                    final_value = "final_value"
                case "Fast":
                    unit = "sec"
                    query = "SELECT user_id, time FROM profile WHERE guild_id = $1 AND time < 99999999999999"
                    order, ahead = ranked_metric("time", asc=True)
                    final_value = "time"
                case "Slow":
                    unit = "h"
                    query = "SELECT user_id, timeslow FROM profile WHERE guild_id = $1 AND timeslow > 0"
                    order, ahead = ranked_metric("timeslow")
                    final_value = "timeslow"
                case "Cattlepass":
                    start_date = datetime.datetime(2024, 12, 1, tzinfo=datetime.UTC)
                    current_date = discord.utils.utcnow() + datetime.timedelta(hours=4)
                    full_months_passed = (current_date.year - start_date.year) * 12 + (current_date.month - start_date.month)
                    bp_season = config.battle["seasons"][str(full_months_passed)]
                    if current_date.day < start_date.day:
                        full_months_passed -= 1
                    query = "SELECT user_id, battlepass, progress FROM profile WHERE guild_id = $1 AND season = $2 AND (battlepass > 0 OR progress > 0)"
                    order = "battlepass DESC, progress DESC, user_id ASC"
                    ahead = (
                        "(entry.battlepass > target.battlepass) OR (entry.battlepass = target.battlepass AND entry.progress > target.progress) OR "
                        "(entry.battlepass = target.battlepass AND entry.progress = target.progress AND entry.user_id < target.user_id)"
                    )
                    args.append(full_months_passed)
                    final_value = "battlepass"
                case "Prisms":
                    unit = "prisms"
                    query = "SELECT user_id, COUNT(*) AS prism_count FROM prism WHERE guild_id = $1 GROUP BY user_id"
                    order, ahead = ranked_metric("prism_count")
                    final_value = "prism_count"
                case _:
                    # qhar
                    raise ValueError("Invalid leaderboard type")

        assert query is not None and order is not None and ahead is not None
        page_rows, result = await fetch_ranked(query, order, ahead, *args)
        offset = page_number * show_amount

        def lv_xp_req(level) -> int:
            assert bp_season is not None
            return 2000 if level >= len(bp_season) else bp_season[int(level) - 1]["xp"]

        def find_placement(user_id: int):
            for index, position in enumerate(result):
                try:
                    placement = position["placement"]
                except KeyError:
                    placement = offset + index + 1
                if position["user_id"] == user_id:
                    value = position[final_value]
                    perc = math.floor((100 / lv_xp_req(value)) * position["progress"]) if type == "Cattlepass" else None
                    return placement, value, perc
            return 0, None, None

        def tidy(placement: int, value):
            if value is None:
                return placement, value
            if type == "Fast":
                if value >= 99999999999999:
                    placement = 0
                return placement, round(value, 3)
            if type == "Slow":
                return (0 if value <= 0 else placement), value
            if value <= 0 and type not in ("Cat Dollars", "Cattlepass"):
                placement = 0
            return placement, round(value)

        # find the placement of the person who ran the command and optionally the person who pressed the button
        interactor_placement, interactor, interactor_perc = find_placement(interaction.user.id)
        if interaction.user.id == message.user.id:
            messager_placement, messager, messager_perc = 0, None, None
        else:
            messager_placement, messager, messager_perc = find_placement(message.user.id)
        interactor_placement, interactor = tidy(interactor_placement, interactor)
        messager_placement, messager = tidy(messager_placement, messager)

        def format_duration(num: float):
            for threshold, name in ((31536000, "yrs"), (86400, "days"), (3600, "hrs"), (60, "mins")):
                if num >= threshold:
                    return round(num / threshold, 2), name
            return (round(num, 2), "sec") if num >= 1 else (round(num, 3), "sec")

        def on_page(placement: int) -> bool:
            return placement > 0 and offset < placement <= offset + show_amount

        emoji = ""

        # the little place counter
        current = offset + 1
        leader = False
        for i in page_rows:
            num = i[final_value]

            if type == "Cattlepass":
                prog_perc = math.floor((100 / lv_xp_req(num)) * i["progress"])
                string += f"{current}. Level **{num}** *({prog_perc}%)*: <@{i['user_id']}>\n"
            else:
                if type in ("Fast", "Slow"):
                    if num >= 99999999999999 or num <= 0:
                        break
                    num, unit = format_duration(num)
                elif type != "Cat Dollars" and num <= 0:
                    break
                elif type == "Value":
                    num = round(num)

                if type == "Cats" and specific_cat != "All":
                    emoji = get_aura_emoji(specific_cat, i["cat_auras"], short=True)
                assert unit is not None
                if type == "Aura":
                    if specific_cat in AURA_ORDER:
                        string += f"{current}. {aura_emoji(specific_cat)} **{num:,}** {unit}: <@{i['user_id']}>\n"
                    else:
                        parts = [f"**{i[f'count_{a}']}** {aura_emoji(a)}" for a in AURA_ORDER if i[f"count_{a}"] > 0]
                        aura_summary = " ".join(parts) if parts else "—"
                        string += f"{current}. {aura_summary}: <@{i['user_id']}>\n"
                else:
                    string += f"{current}. {emoji} **{num:,}** {unit}: <@{i['user_id']}>\n"

            if message.user.id == i["user_id"] and current <= 5:
                leader = True
            current += 1

        if type == "Cats" and specific_cat != "All":
            emoji = get_emoji(f"{specific_cat.lower()}cat")
        elif type == "Aura" and specific_cat in AURA_ORDER:
            emoji = aura_emoji(specific_cat)

        # add the messager and interactor
        self_string = ""
        if (messager_placement and not on_page(messager_placement)) or (interactor_placement and not on_page(interactor_placement)):

            def rank_line(placement: int, value, perc, mention: str) -> str:
                if type == "Cattlepass":
                    assert perc is not None
                    return f"{placement}\\. Level **{value}** *({perc}%)*: {mention}"
                display_value, display_unit = format_duration(value) if type in ("Fast", "Slow") else (value, unit)
                return f"{placement}\\. {emoji} **{display_value:,}** {display_unit}: {mention}"

            lines = []
            if interactor_placement and not on_page(interactor_placement):
                lines.append((interactor_placement, rank_line(interactor_placement, interactor, interactor_perc, interaction.user.mention)))
            if messager_placement and not on_page(messager_placement):
                lines.append((messager_placement, rank_line(messager_placement, messager, messager_perc, message.user.mention)))

            # sort them correctly! (higher placement number = worse rank = shown last)
            self_string = "\n".join(line for _, line in sorted(lines, key=lambda entry: entry[0]))

        if not string:
            string = "No entries yet. At least, that's my theory. A CAT BOT THE~~~"

        myview = LayoutView(timeout=VIEW_TIMEOUT)

        async def on_lb_type(interaction: discord.Interaction, new_type: str) -> None:
            nonlocal page_number
            page_number = 0
            await lb_handler(interaction, new_type, True)

        async def on_filter_type(interaction: discord.Interaction, option: str) -> None:
            nonlocal page_number
            page_number = 0
            await lb_handler(interaction, type, True, option)

        async def change_page(interaction: discord.Interaction) -> None:
            nonlocal page_number
            assert interaction.custom_id is not None
            page_number = int(interaction.custom_id)
            await lb_handler(interaction, type, True, specific_cat)

        dropdown = None
        if type == "Cats":
            dd_opts = [discord.SelectOption(label="All", emoji=get_emoji("staring_cat"), value="All", default=specific_cat == "All")]

            for i in await cats_in_server(message.guild.id):
                dd_opts.append(discord.SelectOption(label=i, emoji=get_emoji(i.lower() + "cat"), value=i, default=specific_cat == i))

            dropdown = Select(
                "cat_type_dd",
                placeholder="Select a cat type",
                options=dd_opts,
                on_select=on_filter_type,
                disabled=locked,
            )
        elif type == "Aura":
            dd_opts = [discord.SelectOption(label="All", emoji="✨", value="All", default=specific_cat == "All")]
            for a in AURA_ORDER:
                dd_opts.append(
                    discord.SelectOption(
                        label=data.aura_display_names[a],
                        emoji=aura_emoji(a),
                        value=a,
                        default=specific_cat == a,
                    )
                )
            dropdown = Select(
                "aura_type_dd",
                placeholder="Select an aura type",
                options=dd_opts,
                on_select=on_filter_type,
                disabled=locked,
            )

        options = [discord.SelectOption(label=k, emoji=get_emoji(v), default=k == type) for k, v in data.lb_types.items()]
        lb_select = Select(
            "lb_type",
            placeholder="Select a leaderboard type",
            options=options,
            on_select=on_lb_type,
            disabled=locked,
        )

        embedVar = Container()

        global_user = await User.get_or_create(user_id=message.user.id)

        embedVar.add_item(ActionRow(lb_select))
        if type in ("Cats", "Aura"):
            assert dropdown is not None
            embedVar.add_item(ActionRow(dropdown))

        if catalog_section:
            embedVar.add_item(catalog_section)

        embedVar.add_item(TextDisplay(string.rstrip()))
        if self_string:
            embedVar.add_item(Separator())
            embedVar.add_item(TextDisplay(self_string))
        if cutoff_footer:
            embedVar.add_item(TextDisplay("-# \\*this stat is only tracked since February 2025"))

        if not locked and last_page > 0:
            prev_button = Button(emoji="⬅️", disabled=page_number == 0, custom_id=str(page_number - 1))
            next_button = Button(emoji="➡️", disabled=page_number >= last_page, custom_id=str(page_number + 1))
            prev_button.callback = change_page
            next_button.callback = change_page
            embedVar.add_item(ActionRow(prev_button, next_button))

        myview.add_item(embedVar)

        # just send if first time, otherwise edit existing
        try:
            if not do_edit:
                raise ValueError
            await interaction.response.edit_message(view=myview)
        except Exception:
            await interaction.response.send_message(view=myview)

        if leader:
            await achemb(interaction, "leader", "followup", message.user)

        if global_user.tutorial_state == 5:
            global_user.tutorial_state = 6
            await global_user.save()
            await interaction.followup.send(view=await get_tutorial_view(message.user.id), ephemeral=True)

        # refresh auras
        if type == "Cats":
            await refresh_auras(interaction, None if specific_cat == "All" else specific_cat)
        elif type == "Aura":
            await refresh_auras(interaction)

    await lb_handler(message, leaderboard_type, False, cat_type)


@bot.tree.command(description="LMAO TROLLED SO HARD :JOY:")
async def fake(message: discord.Interaction):
    if message.user.id in fakecooldown:
        await message.response.send_message("your phone is overheating bro chill", ephemeral=True)
        return
    file = discord.File("assets/images/australian cat.png")
    icon = get_emoji("egirlcat")
    fakecooldown.add(message.user.id)
    try:
        await message.response.send_message(
            str(icon) + ' eGirl cat hasn\'t appeared! Type "cat" to catch ratio!',
            file=file,
        )
    except Exception:
        await message.response.send_message("i dont have perms lmao here is the ach anyways", ephemeral=True)
    await achemb(message, "trolled", "ephemeral")


@mod_group.command(name="setup", description="Setup cat in current channel")
async def setup_channel(message: discord.Interaction):
    try:
        assert message.guild is not None
        assert bot.user is not None
        assert isinstance(message.channel, GuildMessageable)
        guild = await bot.fetch_guild(message.guild.id)
        if isinstance(message.channel, discord.Thread):
            channel = await guild.fetch_channel(message.channel.parent_id)
        else:
            channel = await guild.fetch_channel(message.channel.id)
        me = await guild.fetch_member(bot.user.id)
        channel_permissions = channel.permissions_for(me)
        needed_perms = {
            "View Channel": channel_permissions.view_channel,
            "Attach Files": channel_permissions.attach_files,
        }
        if isinstance(message.channel, discord.Thread):
            needed_perms["Send Messages in Threads"] = channel_permissions.send_messages_in_threads
        else:
            needed_perms["Send Messages"] = channel_permissions.send_messages

        for name, value in needed_perms.copy().items():
            if value:
                needed_perms.pop(name)

        missing_perms = list(needed_perms.keys())
        if len(missing_perms) != 0:
            needed_perms = "\n- ".join(missing_perms)
            await message.response.send_message(
                f":x: Missing Permissions! Please give me the following:\n- {needed_perms}\nHint: try setting channel permissions if server ones don't work."
            )
            return

        if await Channel.get_or_none(channel_id=message.channel.id):
            await message.response.send_message(
                "bruh you already setup cat here are you dumb\n\nthere might already be a cat sitting in chat. type `cat` to catch it."
            )
            return

        await Channel.create(channel_id=message.channel.id)
    except Exception:
        await message.response.send_message("error. check if i have permissions to access this channel")
        return

    await message.response.send_message(await spawn_cat(message.channel.id))


@mod_group.command(description="Undo the setup/unsetup")
async def forget(message: discord.Interaction):
    assert isinstance(message.channel, GuildMessageable)
    if channel := await Channel.get_or_none(channel_id=message.channel.id):
        await channel.delete()
        await message.response.send_message(f"ok, now i wont send cats in <#{message.channel.id}>")
    else:
        await message.response.send_message("your an idiot there is literally no cat setupped in this channel you stupid")


@admin_group.command(description="Force cats to appear/spawn")
@discord.app_commands.rename(cat_type="type")
@discord.app_commands.describe(cat_type="select a cat type ok")
@discord.app_commands.autocomplete(cat_type=cat_type_autocomplete)
async def forcespawn(message: discord.Interaction, cat_type: str | None = None):
    assert isinstance(message.channel, GuildMessageable)
    if cat_type == "Random":
        cat_type = None
    elif cat_type and cat_type not in cattypes:
        await message.response.send_message("bro what", ephemeral=True)
        return

    ch = await Channel.get_or_none(channel_id=message.channel.id)
    if ch is None:
        await message.response.send_message("this channel is not /mod setup-ed", ephemeral=True)
        return
    if ch.cat:
        await message.response.send_message("there is already a cat", ephemeral=True)
        return
    ch.yet_to_spawn = 0
    await ch.save()
    await spawn_cat(message.channel.id, cat_type, True)
    await message.response.send_message("done!")


@admin_group.command(description="Swap people's Cat Bot data")
@discord.app_commands.describe(user1="First person in the swap", user2="Person to swap them with")
async def swap(message: discord.Interaction, user1: discord.User, user2: discord.User):
    async def confirmed(interaction: discord.Interaction) -> None:
        assert message.guild is not None
        if interaction.user.id != message.user.id:
            return await do_funny(interaction)

        try:
            profile1 = await Profile.get_or_create(guild_id=message.guild.id, user_id=user1.id)
            profile2 = await Profile.get_or_create(guild_id=message.guild.id, user_id=user2.id)

            profile1.user_id = message.id  # temp swap
            await profile1.save()
            profile2.user_id = user1.id
            await profile2.save()
            profile1.user_id = user2.id
            await profile1.save()

            # prism shit
            prisms1 = await Prism.collect("guild_id = $1 AND user_id = $2", message.guild.id, user1.id)
            prisms2 = await Prism.collect("guild_id = $1 AND user_id = $2", message.guild.id, user2.id)
            for p in prisms1:
                p.user_id = user2.id
                await p.save()
            for p in prisms2:
                p.user_id = user1.id
                await p.save()

            await interaction.response.edit_message(content="done! you can revert this by swapping them back lmao", view=None)
        except Exception:
            await interaction.response.edit_message(
                content="ummmm something went wrong. if data was lost, please contact us at <https://discord.gg/staring> for extra assistance.",
                view=None,
            )

    if user1.id == user2.id:
        await message.response.send_message("pick two different people", ephemeral=True)
        return

    view = View(timeout=VIEW_TIMEOUT)
    button = Button(style=ButtonStyle.red, label="Confirm")
    button.callback = confirmed
    view.add_item(button)
    thing = f"Are you sure you want to swap the Cat Bot data of {user1.mention} and {user2.mention}? Please use this responsibly."
    await message.response.send_message(thing, view=view, allowed_mentions=discord.AllowedMentions(users=True))


@admin_group.command(description="Reset people")
@discord.app_commands.rename(person_id="user")
@discord.app_commands.describe(person_id="who")
async def reset(message: discord.Interaction, person_id: discord.User):
    async def confirmed(interaction: discord.Interaction) -> None:
        assert message.guild is not None
        if interaction.user.id != message.user.id:
            return await do_funny(interaction)

        try:
            profile = await Profile.get_or_create(guild_id=message.guild.id, user_id=person_id.id)
            profile.guild_id = message.id
            await profile.save()
            async for p in Prism.filter("guild_id = $1 AND user_id = $2", message.guild.id, person_id.id):
                p.guild_id = message.id
                await p.save()
            await Restore.create(guild_id=message.guild.id, user_id=person_id.id, username=person_id.name, id=message.id)
            await interaction.response.edit_message(
                content=f"Done! rip {person_id.mention}. f's in chat.\nyou can revert this in the next 7 days via `/undo`. contact us for older reverts: <https://discord.gg/staring>",
                view=None,
            )
        except Exception:
            await interaction.response.edit_message(
                content="ummm? this person isnt even registered in cat bot wtf are you wiping?????",
                view=None,
            )

    view = View(timeout=VIEW_TIMEOUT)
    button = Button(style=ButtonStyle.red, label="Confirm")
    button.callback = confirmed
    view.add_item(button)
    thing = f"Are you sure you want to reset {person_id.mention}?"
    if person_id == bot.user:
        thing += " (this will make me sad)"
    else:
        thing += " Please use this responsibly."
    await message.response.send_message(thing, view=view, allowed_mentions=discord.AllowedMentions(users=True))


@admin_group.command(description="[VERY DANGEROUS] Reset/wipe all Cat Bot data of this server")
async def nuke(message: discord.Interaction):
    warning_text = """⚠️ This will completely reset **all** Cat Bot progress of **everyone** in this server.
Spawn channels and their settings *will not be affected*.

Press the button 5 times to continue."""
    counter = 5

    async def gen(counter: int) -> View:
        view = View(timeout=VIEW_TIMEOUT)
        button = Button(label=data.nuke_confirmation_lines[max(1, counter)], style=ButtonStyle.red)
        button.callback = count
        view.add_item(button)
        return view

    async def count(interaction: discord.Interaction) -> None:
        nonlocal message, counter
        assert message.guild is not None
        assert interaction.message is not None
        if interaction.user.id != message.user.id:
            return await do_funny(interaction)

        counter -= 1
        if counter == 0:
            # ~~Scary!~~ Not anymore!
            # how this works is we basically change the server id to the message id and then add user with id of 0 to mark it as deleted
            # this can be rolled back decently easily by asking user for the id of nuking message

            changed_profiles = []
            changed_prisms = []

            async for i in Profile.filter("guild_id = $1", message.guild.id):
                i.guild_id = interaction.message.id
                changed_profiles.append(i)

            async for i in Prism.filter("guild_id = $1", message.guild.id):
                i.guild_id = interaction.message.id
                changed_prisms.append(i)

            if changed_profiles:
                await Profile.bulk_update(changed_profiles, "guild_id")
            if changed_prisms:
                await Prism.bulk_update(changed_prisms, "guild_id")
            await Profile.create(guild_id=interaction.message.id, user_id=0)

            await Restore.create(guild_id=message.guild.id, id=interaction.message.id)
            await interaction.response.edit_message(
                content="done!\nyou can revert this in the next 7 days via `/undo`. contact us for older reverts: <https://discord.gg/staring>",
                view=None,
            )
        else:
            view = await gen(counter)
            try:
                await interaction.response.edit_message(content=warning_text, view=view)
            except Exception:
                pass

    view = await gen(counter)
    await message.response.send_message(warning_text, view=view)


@admin_group.command(description="Undo/revert/restore nukes and resets")
@discord.app_commands.autocomplete(operation=undo_autocomplete)
@discord.app_commands.describe(operation="pick the lowest/oldest operation if there are multiple")
async def undo(message: discord.Interaction, operation: str):
    assert message.guild is not None
    try:
        entry = await Restore.get_or_none(id=int(operation))
        if entry is None or entry.guild_id != message.guild.id:
            raise ValueError
    except Exception:
        await message.response.send_message("invalid operation", ephemeral=True)
        return

    async def confirm(interaction: discord.Interaction) -> None:
        if interaction.user.id != message.user.id:
            return await do_funny(interaction)

        try:
            await entry.refresh_from_db()
            if not entry:
                raise ValueError
        except Exception:
            await interaction.response.send_message("operation not found", ephemeral=True)
            return

        try:
            if entry.user_id:
                # reset
                reset_id, user_id, guild_id = entry.id, entry.user_id, entry.guild_id
                if not (from_profile := await Profile.get_or_none(guild_id=reset_id, user_id=user_id)):
                    await interaction.response.send_message("invalid operation", ephemeral=True)
                    return

                if to_profile := await Profile.get_or_none(guild_id=guild_id, user_id=user_id):
                    await to_profile.delete()

                from_profile.guild_id = guild_id

                prism_count = 0
                async for p in Prism.filter("guild_id = $1 AND user_id = $2", reset_id, user_id):
                    # check if prism exists in destination
                    if await Prism.get_or_none(guild_id=guild_id, name=p.name):
                        await p.delete()
                        prism_count += 1
                    else:
                        p.guild_id = guild_id
                        await p.save()

                for c in cattypes:
                    # refund prisms as cats
                    from_profile[f"cat_{c}"] += prism_count

                await from_profile.save()
            else:
                # nuke
                from_id, to_id = entry.id, entry.guild_id

                async for i in Profile.filter("guild_id = $1", to_id):
                    await i.delete()
                async for i in Prism.filter("guild_id = $1", to_id):
                    await i.delete()

                changed_profiles = []
                changed_prisms = []

                async for profile in Profile.filter("guild_id = $1", from_id):
                    profile.guild_id = to_id
                    changed_profiles.append(profile)

                async for prism in Prism.filter("guild_id = $1", from_id):
                    prism.guild_id = to_id
                    changed_prisms.append(prism)

                if changed_profiles:
                    await Profile.bulk_update(changed_profiles, "guild_id")
                if changed_prisms:
                    await Prism.bulk_update(changed_prisms, "guild_id")

                if p := await Profile.get_or_none(guild_id=to_id, user_id=0):
                    await p.delete()

            await entry.delete()
            await interaction.response.edit_message(content="success", view=None)
        except Exception as e:
            await interaction.response.edit_message(content=f"error: {e}", view=None)

    view = View(timeout=VIEW_TIMEOUT)
    button = discord.ui.Button(label="Confirm", style=discord.ButtonStyle.red)
    button.callback = confirm
    view.add_item(button)
    await message.response.send_message(
        "⚠️ Running this operation will restore to the state at the time of the reset. All progress made since will be lost forever. Still continue?",
        view=view,
    )


def is_bot_owner():
    async def predicate(ctx: commands.Context) -> bool:
        return ctx.author.id == OWNER_ID

    return commands.check(predicate)


# those are "owner" commands which are not really interesting
# each is named owner_* internally to avoid shadowing existing names (e.g. rain, news, emojis)
# but is exposed to Discord under its short name via @bot.command(name=...)


@bot.command(name="rain")
@is_bot_owner()
async def owner_rain(ctx: commands.Context, user_id: int, duration: int) -> None:
    # syntax: cat!rain 553093932012011520 20
    async with transaction() as conn:
        user = await User.get_or_create(conn, user_id=user_id)
        if not user.rain_minutes:
            user.rain_minutes = 0
        user.rain_minutes += duration
        user.premium = True
        await user.save()
    await ctx.reply(f"granted {duration} rain minutes to {user_id} (now {user.rain_minutes:,})")


@bot.command(name="restartall")
@is_bot_owner()
async def owner_restartall(ctx: commands.Context) -> None:
    try:
        await ctx.reply("restarting all clusters!")
        await anyio.run_process(["git", "pull"])
    except Exception:
        pass
    if vote_server:
        await vote_server.cleanup()
    await _get_pool().execute("SELECT pg_notify('restarts', $1)", ctx.message.content)


@bot.command(name="restart")
@is_bot_owner()
async def owner_restart(ctx: commands.Context) -> None:
    try:
        await ctx.reply("restarting this cluster!")
        await anyio.run_process(["git", "pull"])
    except Exception:
        pass
    if vote_server:
        await vote_server.cleanup()
    await bot.cat_bot_reload_hook("db" in ctx.message.content)  # type: ignore


@bot.command(name="sync")
@is_bot_owner()
async def owner_sync(ctx: commands.Context) -> None:
    if len(list(bot.tree.walk_commands())) <= 5:
        return
    try:
        await ctx.reply("syncing commands!")
        await bot.tree.sync()
    except Exception:
        pass


@bot.command(name="emojis")
@is_bot_owner()
async def owner_emojis(ctx: commands.Context) -> None:
    global emojis
    emojis = {emoji.name: str(emoji) for emoji in await bot.fetch_application_emojis()}
    try:
        async with await anyio.open_file("config/emojis_cache.json", "w", encoding="utf-8") as f:
            await f.write(json.dumps(emojis))
        await ctx.reply("emojis refreshed!")
    except Exception as e:
        await ctx.reply(f"emojis refreshed in memory, but cache write failed: {e}")


@bot.command(name="print")
@is_bot_owner()
async def owner_print(ctx: commands.Context, *, expr: str) -> None:
    # just a simple one-line with no async (e.g. cat!print message.author)
    message = ctx.message  # noqa: F841 (referenced by the eval below)
    try:
        await ctx.reply(str(eval(expr))[:1999])
    except Exception:
        try:
            await ctx.reply(str(traceback.format_exc())[-1900:])
        except Exception:
            pass


@bot.command(name="eval")
@is_bot_owner()
async def owner_eval(ctx: commands.Context, *, code: str) -> None:
    # complex eval, multi-line + async support
    message = ctx.message

    spaced = ""
    for i in code.split("\n"):
        spaced += "  " + i + "\n"

    wrapped = "async def go(message, bot):\n" + spaced

    try:
        ns: dict = {}
        exec(wrapped, globals(), ns)  # noqa: S102
        await ns["go"](message, bot)
    except Exception:
        try:
            await ctx.reply(str(traceback.format_exc())[-1900:])
        except Exception:
            pass


@bot.command(name="sql")
@is_bot_owner()
async def owner_sql(ctx: commands.Context, *, query: str) -> None:
    try:
        result = await _get_pool().fetch(query)
    except Exception as e:
        await ctx.reply(f"ERROR: {e}")
        return
    result = "\n".join(str(i).replace("<Record ", "").replace(">", "") for i in result)
    if not result:
        await ctx.reply("no rows returned")
    elif len(result) < 1900:
        await ctx.reply(result)
    else:
        await ctx.reply(file=discord.File(io.BytesIO(result.encode()), filename="result.txt"))


@bot.command(name="transfer")
@is_bot_owner()
async def owner_transfer(ctx: commands.Context, *, args: str = "") -> None:
    parts = args.split()
    if len(parts) != 2:
        await ctx.reply("usage: cat!transfer <from_guild_id> <to_guild_id>")
        return
    from_id, to_id = int(parts[0]), int(parts[1])

    async for i in Profile.filter("guild_id = $1", to_id):
        await i.delete()
    async for i in Prism.filter("guild_id = $1", to_id):
        await i.delete()

    changed_profiles = []
    changed_prisms = []

    async for profile in Profile.filter("guild_id = $1", from_id):
        profile.guild_id = to_id
        changed_profiles.append(profile)

    async for prism in Prism.filter("guild_id = $1", from_id):
        prism.guild_id = to_id
        changed_prisms.append(prism)

    if changed_profiles:
        await Profile.bulk_update(changed_profiles, "guild_id")
    if changed_prisms:
        await Prism.bulk_update(changed_prisms, "guild_id")

    if p := await Profile.get_or_none(guild_id=to_id, user_id=0):
        await p.delete()

    await ctx.reply(
        f"transferred {len(changed_profiles)} {plural('profile', len(changed_profiles))} and {len(changed_prisms)} {plural('prism', len(changed_prisms))}"
    )


@bot.command(name="find")
@is_bot_owner()
async def owner_find(ctx: commands.Context, user_id: int, guild_id: int | None = None) -> None:
    # syntax: cat!find <user_id> [<guild_id>]
    total_cats = " + ".join(f'"cat_{c}"::bigint' for c in cattypes)
    query = f"""SELECT id, user_id, guild_id,
        (SELECT COUNT(*) FROM prism WHERE prism.guild_id = profile.guild_id AND prism.user_id = profile.user_id) AS prisms,
        {total_cats} AS cats
        FROM profile WHERE user_id = $1"""
    args = [user_id]
    if guild_id is not None:
        query += " AND guild_id = $2"
        args.append(guild_id)
    rows = await _get_pool().fetch(query + " ORDER BY id", *args)
    if not rows:
        await ctx.reply("no profiles found")
        return
    result = "\n".join(f"id={r['id']} user_id={r['user_id']} guild_id={r['guild_id']} prisms={r['prisms']:,} cats={r['cats']:,}" for r in rows)
    if len(result) < 1900:
        await ctx.reply(result)
    else:
        await ctx.reply(file=discord.File(io.BytesIO(result.encode()), filename="result.txt"))


async def move_prisms(conn, from_profile: Profile, to_guild_id: int, to_user_id: int) -> int:
    # moves prisms owned by from_profile, returns how many were deleted due to a name collision in the destination guild
    taken = {p.name for p in await Prism.collect("guild_id = $1", to_guild_id, connection=conn)}
    moved_ids = []
    deleted_ids = []
    for p in await Prism.collect("guild_id = $1 AND user_id = $2", from_profile["guild_id"], from_profile["user_id"], connection=conn):
        if p.name in taken and from_profile["guild_id"] != to_guild_id:
            deleted_ids.append(p.id)
        else:
            moved_ids.append(p.id)
    if deleted_ids:
        await conn.execute("DELETE FROM prism WHERE id = ANY($1)", deleted_ids)
    if moved_ids:
        await conn.execute("UPDATE prism SET guild_id = $1, user_id = $2 WHERE id = ANY($3)", to_guild_id, to_user_id, moved_ids)
    return len(deleted_ids)


async def resolve_profile_id(conn, ref: str) -> int | None:
    # accepts either a profile id or guild_id.user_id
    try:
        if "." in ref:
            guild_id, user_id = ref.split(".")
            profile = await Profile.get_or_none(fields=["id"], connection=conn, guild_id=int(guild_id), user_id=int(user_id))
            return profile.id if profile else None
        return int(ref)
    except ValueError:
        return None


@bot.command(name="merge")
@is_bot_owner()
async def owner_merge(ctx: commands.Context, from_ref: str, to_ref: str) -> None:
    # syntax: cat!merge <from_profile_id | guild_id.user_id> <to_profile_id | guild_id.user_id>
    async with transaction() as conn:
        from_id = await resolve_profile_id(conn, from_ref)
        to_id = await resolve_profile_id(conn, to_ref)
        if from_id is None or to_id is None:
            await ctx.reply("profile not found")
            return
        if from_id == to_id:
            await ctx.reply("profiles must be different")
            return

        rows = {
            r["id"]: Profile(r, connection=conn) for r in await conn.fetch("SELECT * FROM profile WHERE id = ANY($1) ORDER BY id FOR UPDATE", [from_id, to_id])
        }
        if from_id not in rows or to_id not in rows:
            await ctx.reply("profile not found")
            return
        src, dst = rows[from_id], rows[to_id]

        refunded = await move_prisms(conn, src, dst["guild_id"], dst["user_id"])

        columns = [f"cat_{c}" for c in cattypes] + list(ach_names) + pack_columns + ["rain_minutes"]
        new_values = {}
        for col in cattypes:
            new_values[f"cat_{col}"] = min(2147483647, src[f"cat_{col}"] + dst[f"cat_{col}"] + refunded)
        for ach in ach_names:
            new_values[ach] = bool(src[ach] or dst[ach])
        for col in pack_columns:
            new_values[col] = min(2147483647, src[col] + dst[col])
        new_values["rain_minutes"] = min(32767, src["rain_minutes"] + dst["rain_minutes"])

        # to profile gets everything, from profile is cleared
        for col in columns:
            dst[col] = new_values[col]
        await dst.save()
        for col in cattypes:
            src[f"cat_{col}"] = 0
        for ach in ach_names:
            src[ach] = False
        for col in pack_columns + ["rain_minutes"]:
            src[col] = 0
        await src.save()

    await ctx.reply(f"merged profile {from_id} into {to_id} ({refunded} {plural('prism', refunded)} refunded as cats)")


@bot.command(name="move")
@is_bot_owner()
async def owner_move(ctx: commands.Context, from_ref: str, to_ref: str) -> None:
    # syntax: cat!move <from_profile_id | guild_id.user_id> <to_profile_id | guild_id.user_id>
    async with transaction() as conn:
        from_id = await resolve_profile_id(conn, from_ref)
        to_id = await resolve_profile_id(conn, to_ref)
        if from_id is None or to_id is None:
            await ctx.reply("profile not found")
            return
        if from_id == to_id:
            await ctx.reply("profiles must be different")
            return

        rows = {
            r["id"]: Profile(r, connection=conn) for r in await conn.fetch("SELECT * FROM profile WHERE id = ANY($1) ORDER BY id FOR UPDATE", [from_id, to_id])
        }
        if from_id not in rows or to_id not in rows:
            await ctx.reply("profile not found")
            return
        src, dst = rows[from_id], rows[to_id]
        guild_id, user_id = dst["guild_id"], dst["user_id"]

        await conn.execute("DELETE FROM prism WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
        await dst.delete()

        refunded = await move_prisms(conn, src, guild_id, user_id)
        src.guild_id = guild_id
        src.user_id = user_id
        for c in cattypes:
            src[f"cat_{c}"] += refunded
        await src.save()

    await ctx.reply(
        f"moved profile {from_id} to guild {guild_id} user {user_id}, deleted profile {to_id} ({refunded} {plural('prism', refunded)} refunded as cats)"
    )


@bot.command(name="copy")
@is_bot_owner()
async def owner_copy(ctx: commands.Context, from_ref: str, to_ref: str) -> None:
    # syntax: cat!copy <from_profile_id | guild_id.user_id> <to_profile_id | guild_id.user_id>
    async with transaction() as conn:
        from_id = await resolve_profile_id(conn, from_ref)
        to_id = await resolve_profile_id(conn, to_ref)
        if from_id is None or to_id is None:
            await ctx.reply("profile not found")
            return
        if from_id == to_id:
            await ctx.reply("profiles must be different")
            return

        rows = {
            r["id"]: Profile(r, connection=conn) for r in await conn.fetch("SELECT * FROM profile WHERE id = ANY($1) ORDER BY id FOR UPDATE", [from_id, to_id])
        }
        if from_id not in rows or to_id not in rows:
            await ctx.reply("profile not found")
            return
        src, dst = rows[from_id], rows[to_id]
        guild_id, user_id = dst["guild_id"], dst["user_id"]

        await conn.execute("DELETE FROM prism WHERE guild_id = $1 AND user_id = $2", guild_id, user_id)
        await dst.delete()

        # prisms are unique per guild, so a copy can't keep the same name; colliding prisms are refunded as cats
        taken = {p.name for p in await Prism.collect("guild_id = $1", guild_id, connection=conn)}
        refunded = 0
        for p in await Prism.collect("guild_id = $1 AND user_id = $2", src["guild_id"], src["user_id"], connection=conn):
            if p.name in taken:
                refunded += 1
            else:
                await Prism.create(
                    connection=conn,
                    user_id=user_id,
                    guild_id=guild_id,
                    time=p.time,
                    creator=p.creator,
                    name=p.name,
                    catches_boosted=p.catches_boosted,
                )

        src_row = await conn.fetchrow("SELECT * FROM profile WHERE id = $1", from_id)
        values = {k: v for k, v in src_row.items() if k not in ("id", "guild_id", "user_id")}
        new = await Profile.create(connection=conn, guild_id=guild_id, user_id=user_id, **values)
        for c in cattypes:
            new[f"cat_{c}"] += refunded
        await new.save()

    await ctx.reply(
        f"copied profile {from_id} to guild {guild_id} user {user_id}, replaced profile {to_id} ({refunded} {plural('prism', refunded)} refunded as cats)"
    )


async def discord_webhook(request: web.Request) -> web.Response:
    # verify signature
    try:
        assert public_key is not None
        signature = request.headers.get("X-Signature-Ed25519", "")
        timestamp = request.headers.get("X-Signature-Timestamp", "")
        raw_body = await request.read()
        body = f"{timestamp}{raw_body.decode()}".encode()
        public_key.verify(body, bytes.fromhex(signature))
    except Exception:
        return web.Response(text="bad", status=401)

    json_data = await request.json()

    response = web.Response(status=204)
    await response.prepare(request)
    await response.write_eof()

    if (
        json_data["type"] == 1
        and json_data["event"]["type"] == "APPLICATION_AUTHORIZED"
        and "integration_type" in json_data["event"]["data"]
        and json_data["event"]["data"]["integration_type"] == 0
    ):
        event_data = json_data["event"]["data"]
        guild = event_data["guild"]
        user = event_data["user"]
        guild_full = bot._connection._add_guild_from_data(guild)
        user_full = await bot.fetch_user(user["id"])
        await on_guild_join(guild_full, user_full)

    return response


async def recieve_vote(request: web.Request) -> web.Response:
    signature = request.headers.get("x-topgg-signature", "")
    try:
        assert config.WEBHOOK_VERIFY is not None
        signature_parts = {i.split("=")[0]: i.split("=")[1] for i in signature.split(",")}
        raw_body = await request.read()
        body = f"{signature_parts['t']}.{raw_body.decode()}".encode()
        key = config.WEBHOOK_VERIFY.encode("utf-8")
        if hmac.new(key, body, hashlib.sha256).hexdigest() != signature_parts["v1"]:
            raise ValueError
    except Exception:
        return web.Response(text="bad", status=403)
    request_data = json.loads(raw_body)["data"]

    user = await User.get_or_create(user_id=int(request_data["user"]["platform_id"]))
    created_at = datetime.datetime.fromisoformat(request_data["created_at"]).timestamp()

    await do_vote(user, created_at)

    return web.Response(text="ok", status=200)


async def do_vote(user: User, created_at: float) -> None:
    extend_time = get_streak_extend_time(user.vote_streak)

    if created_at - user.vote_time_topgg < 3600:
        return

    user.reminder_vote = 1
    user.total_votes += 1
    freeze_note = ""
    if user.vote_time_topgg + extend_time * 3600 <= created_at:
        # streak end
        if user.streak_freezes < 1:
            user.max_vote_streak = max(user.max_vote_streak, user.vote_streak)
            user.vote_streak = 1
        else:
            # i initially wanted streak freezes to not increase up
            # but that could result in unexpected repeated milestone rewards
            user.vote_streak += 1

            user.streak_freezes -= 1
            freeze_note = "\n🧊 Streak Freeze Used!"
    else:
        user.vote_streak += 1

    user.vote_time_topgg = int(created_at)

    channeley = await fetch_dm_channel(user)

    if user.vote_streak == 1:
        streak_progress = f"{get_emoji('staring_square')}⬛⬛⬛⬛⬛⬛⬛⬛⬛\n⬆️"
    else:
        streak_progress = ""
        if user.vote_streak > 0:
            streak_progress += get_streak_reward(user.vote_streak - 1)["done_emoji"]
        streak_progress += get_streak_reward(user.vote_streak)["done_emoji"]

        for i in range(user.vote_streak + 1, user.vote_streak + 9):
            streak_progress += get_streak_reward(i)["emoji"]

        streak_progress += f"\n{get_emoji('empty')}⬆️"

    special_reward = math.ceil(user.vote_streak / 25) * 25
    if special_reward not in range(user.vote_streak, user.vote_streak + 9):
        streak_progress += f"\nNext Special Reward: {get_streak_reward(special_reward)['emoji']} at {special_reward} streak"

    top_text = ""
    if user.vote_streak >= 100:
        streak_top_position = await User.count("vote_streak > $1", user.vote_streak) + 1
        top_text = f" (top #{streak_top_position}!)" if streak_top_position < 1000 else ""

    await user.save()

    try:
        await channeley.send(
            "\n".join(
                [
                    "Thanks for voting! To claim your rewards, run `/battlepass` in every server you want.",
                    f"You can vote again <t:{int(created_at) + 43200}:R>.",
                    "",
                    f":fire: **Streak:** {user.vote_streak:,}{top_text} expires <t:{int(created_at) + extend_time * 3600}:R>{freeze_note}",
                    f"{streak_progress}",
                ]
            ),
        )

        log_stats("vote", {"streak": str(user.vote_streak)})
    except discord.Forbidden:
        pass


async def check_supporter(request: web.Request) -> web.Response:
    if request.headers.get("authorization", "") != config.WEBHOOK_VERIFY:
        return web.Response(text="bad", status=403)
    request_json = await request.json()

    user = await User.get_or_create(user_id=int(request_json["user"]))
    parts = []
    if user.premium:
        parts.append("supporter")
    if user.plush_badge:
        parts.append("plush")
    return web.Response(text=str(parts), status=200)


async def bake_gg_reward(request: web.Request) -> web.Response:
    bake_gg_token = os.environ.get("BAKE_GG_WEBHOOK_TOKEN", "")
    if bake_gg_token == "":
        return web.Response(text="Bake.gg webhook token not set", status=500)
    if request.headers.get("Authorization", "") != bake_gg_token:
        return web.Response(text="Invalid or missing authorization token", status=401)

    try:
        request_json = await request.json()
        user_id = int(request_json["user"])
    except (KeyError, ValueError):
        return web.Response(text="Invalid user ID", status=400)
    user = await User.get_or_create(user_id=user_id)

    if user.last_bakegg_get == get_current_week():
        return web.Response(text="User already claimed this week", status=429)

    user.last_bakegg_get = get_current_week()
    user.queued_chef_pack = True
    await user.save()
    try:
        channeley = await fetch_dm_channel(user)
        await channeley.send(f"You have received a {get_emoji('chefpack')} Chef Pack from Bake.gg! You can claim it in a single server by running `/bakery`.")
    except Exception:
        pass
    return web.Response(text="Success", status=200)


async def profile_embed(request: web.Request) -> web.Response:
    try:
        profile_id = int(request.match_info["profile_id"])
        profile = await Profile.get_or_none(id=profile_id)
        if not profile or not profile.sharing_enabled:
            raise ValueError
        u = await bot.fetch_user(profile.user_id)
        server = await Server.get_or_create(server_id=profile.guild_id)
    except Exception:
        return web.Response(text="Invalid user ID", status=400)

    embed, _ = await gen_inventory(profile.guild_id, u, None)
    embed.add_item(TextDisplay(f"-# in {server.name} as of <t:{int(time.time())}:s>"))
    view = LayoutView(timeout=1)
    view.add_item(embed)
    return web.json_response({"component": view.to_components()[0]})


async def wrapped_embed(request: web.Request) -> web.Response:
    try:
        profile_id = int(request.match_info["profile_id"])
        wrapped_profile = await WrappedProfile.get_or_none(id=profile_id)
        profile = await Profile.get_or_none(id=profile_id)
        if not profile or not wrapped_profile or not profile.read_wrapped:
            raise ValueError
        u = await bot.fetch_user(profile.user_id)
        user = await User.get_or_create(user_id=profile.user_id)
    except Exception:
        return web.Response(text="Invalid user ID", status=400)

    best_cat = max(cattypes, key=lambda cat: wrapped_profile[f"cat_{cat}"] * CAT_VALUES[cat])
    best_cat_emoji = get_emoji(f"{best_cat.lower()}cat")

    total_xp = 0
    season_xp = [0] * 12
    for season in profile.bp_history.split(";"):
        if not season:
            break
        season_num, season_lvl, season_progress = map(int, season.split(","))
        if season_num < 13:
            continue
        levels = config.battle["seasons"].get(str(season_num))
        if levels is None:
            continue
        season_xp_earned = season_progress
        if season_lvl > 30:
            extra_xp = 1500 if season_num <= 18 else 2000
            season_xp_earned += extra_xp * (season_lvl - 31)
        for num, level in enumerate(levels):
            if num >= season_lvl:
                break
            season_xp_earned += level["xp"]
        total_xp += season_xp_earned
        if 13 <= season_num <= 24:
            season_xp[season_num - 13] += season_xp_earned
    if profile.season != 0:
        levels = config.battle["seasons"].get(str(profile.season))
        if levels is not None:
            season_xp_earned = profile.progress
            if profile.battlepass > 30:
                extra_xp = 1500 if profile.season <= 18 else 2000
                season_xp_earned += extra_xp * (profile.battlepass - 31)
            for num, level in enumerate(levels):
                if num >= profile.battlepass:
                    break
                season_xp_earned += level["xp"]
            total_xp += season_xp_earned
            if 13 <= profile.season <= 24:
                season_xp[profile.season - 13] += season_xp_earned
    best_season = max(range(12), key=season_xp.__getitem__)
    months = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    best_month = months[best_season]

    user_emo = (user.emoji + " ") if user.emoji else ""
    embed = Container(
        f"## {user_emo}{u}",
        "Cat Bot Wrapped 2026",
        "===",
        f"### {get_emoji('nicecat')} **{wrapped_profile.total_cats:,}** cats gained",
        f"### {get_emoji('staring_cat')} **{wrapped_profile.total_catches:,}** catches done",
        f"### {get_emoji('goldpack')} **{wrapped_profile.packs_opened:,}** packs opened",
        f"### **{best_cat_emoji} {best_cat}** - fav cat",
        f"### 🗓️ **{best_month}** - best month",
        f"### {get_emoji('insane')} **{total_xp:,}** XP earned",
        "===",
        f"See yours using {get_command_mention('wrapped')}",
        accent_color=discord.Colour.from_str(user.color) if user.color else Colors.brown,
    )
    view = LayoutView(timeout=1)
    view.add_item(embed)
    return web.json_response({"component": view.to_components()[0]})


async def profile_wrapper(request: web.Request) -> web.Response:
    user_agent = request.headers.get("User-Agent", "")
    if "Discordbot" not in user_agent:
        raise web.HTTPMovedPermanently("/")

    profile_id = request.match_info["profile_id"]
    html = f"""
    <html>
      <head><link
        rel="discord:component-embed"
        type="application/json"
        href="https://catbot.link/profile/{profile_id}.json"
      ></head>
    </html>
    """

    return web.Response(text=html, content_type="text/html")


async def wrapped_wrapper(request: web.Request) -> web.Response:
    user_agent = request.headers.get("User-Agent", "")
    if "Discordbot" not in user_agent:
        raise web.HTTPMovedPermanently("/")

    profile_id = request.match_info["profile_id"]
    html = f"""
    <html>
      <head><link
        rel="discord:component-embed"
        type="application/json"
        href="https://catbot.link/w/{profile_id}.json"
      ></head>
    </html>
    """

    return web.Response(text=html, content_type="text/html")


# cat bot uses glitchtip (sentry alternative) for errors, here u can instead implement some other logic like dming the owner
async def on_error(*args, **kwargs):
    raise  # noqa: PLE0704


async def on_command_error(ctx: commands.Context, error: commands.CommandError) -> None:
    if isinstance(error, (commands.CommandNotFound, commands.CheckFailure, commands.UserInputError)):
        return
    if ctx.command and ctx.command.name in ("print", "eval"):
        # owner print/eval errors
        original = getattr(error, "original", error)
        try:
            await ctx.reply("".join(traceback.format_exception(type(original), original, original.__traceback__))[-1900:])
        except Exception:
            pass
        return
    raise error


async def on_interaction(ctx: discord.Interaction) -> None:
    try:
        if ctx.command:
            log_stats("command_use", {"name": ctx.command.name})
            bot.loop.create_task(start_tutorial(ctx))
    except Exception:
        pass


async def start_tutorial(ctx: discord.Interaction) -> None:
    await asyncio.sleep(5)
    global_user = await User.get_or_create(user_id=ctx.user.id)
    if global_user.tutorial_state == 0:
        await ctx.followup.send(view=await get_tutorial_view(ctx.user.id), ephemeral=True)
    if global_user.premium and not global_user.premium_welcome_seen:
        embed = Container(
            "## ✨ Thanks for supporting Cat Bot!",
            f"""Here is a list of perks you just unlocked:
- 🎨 Use `/supporter editprofile` to add a custom image, color, and emoji to your profile!
- {get_emoji("nicecat_r")} Use `/supporter customcat` to get a cosmetic custom cat for your profile!
- 🌠 Use `/supporter bless` to bless random Cat Bot users worldwide with doubled cats!
- 👥 [Join our Discord server](https://discord.gg/staring) for an exclusive role!""",
            accent_color=Colors.yellow,
        )
        view = LayoutView(timeout=1)
        view.add_item(embed)
        await ctx.followup.send(view=view, ephemeral=True)
        global_user.premium_welcome_seen = True
        await global_user.save()


def patch_view_store() -> None:
    # patches the memory leak from view hot reloading
    VS = _uiv.ViewStore
    if getattr(VS, "_catbot_patched", False):
        return
    VS._catbot_patched = True  # type: ignore
    orig_add, orig_untrack = VS.add_view, VS.remove_message_tracking

    def remove_message_tracking(self, message_id):
        old = orig_untrack(self, message_id)
        if old is not None:
            pending = self.__dict__.setdefault("_catbot_pending", {})
            previous = pending.pop(message_id, None)
            if previous is not None:
                previous[1].cancel()

            entry: list = [old, None]

            def expire():
                if pending.get(message_id) is entry:
                    del pending[message_id]

                    if self._synced_message_views.get(message_id) is not old:
                        old.stop()

            entry[1] = asyncio.get_running_loop().call_later(120, expire)
            pending[message_id] = entry
        return old

    def add_view(self, view, message_id=None):
        if message_id is not None:
            pending = self.__dict__.get("_catbot_pending")
            entry = pending.pop(message_id, None) if pending else None
            old = None
            if entry is not None:
                entry[1].cancel()
                old = entry[0]
            if old is None:
                old = self._synced_message_views.get(message_id)
            if old is not None and old is not view:
                old.stop()
        orig_add(self, view, message_id)

    VS.add_view = add_view
    VS.remove_message_tracking = remove_message_tracking


async def setup(bot2: commands.AutoShardedBot) -> None:
    global bot, COMMAND_IDS, vote_server

    # remove old commands
    bot2.tree.clear_commands(guild=None)
    for command in bot2.walk_commands():
        bot2.remove_command(command.name)

    for command in bot.tree.walk_commands():
        # copy all the commands
        command.guild_only = True
        bot2.tree.add_command(command)

    for command in bot.commands:
        # copy the owner prefix commands too
        bot2.add_command(command)

    # copy catch in 4k
    context_menu_command = discord.app_commands.ContextMenu(name="catch", callback=catch)
    context_menu_command.guild_only = True
    bot2.tree.add_command(context_menu_command)

    # copy groups
    bot2.tree.add_command(supporter_group)
    bot2.tree.add_command(mod_group)
    bot2.tree.add_command(admin_group)

    # copy all the events
    bot2.on_message = on_message
    bot2.on_raw_message_edit = on_raw_message_edit  # type: ignore
    bot2.on_command_error = on_command_error
    bot2.on_error = on_error
    bot2.on_ready = on_ready  # type: ignore
    bot2.on_connect = on_connect  # type: ignore
    bot2.on_interaction = on_interaction  # type: ignore

    # finally replace the fake bot with the real one
    bot = bot2

    patch_view_store()
    register_persistent_rows()

    config.SOFT_RESTART_TIME = time.time()

    if config.WEBHOOK_VERIFY and (not config.CLUSTERING or config.CLUSTERING_ZERO):
        app = web.Application()
        app.add_routes(
            [
                web.post("/", recieve_vote),
                web.get("/supporter", check_supporter),
                web.post("/bakegg", bake_gg_reward),
                web.get("/{profile_id}", profile_wrapper),
                web.get("/wrapped/{profile_id}", wrapped_wrapper),
                web.get("/w/{profile_id}.json", wrapped_embed),
                web.get("/profile/{profile_id}.json", profile_embed),
                web.post("/hook", discord_webhook),
            ]
        )
        vote_server = web.AppRunner(app)
        await vote_server.setup()
        site = web.TCPSite(vote_server, "0.0.0.0", 8069)
        await site.start()

    app_commands = await bot.tree.fetch_commands()
    COMMAND_IDS = {i.name: i.id for i in app_commands}

    if bot.is_ready() and not on_ready_debounce:
        await on_ready()


async def teardown(bot: commands.AutoShardedBot) -> None:
    global murdered
    murdered = True
    if vote_server:
        await vote_server.cleanup()


# Reusable UI components
class Select(discord.ui.Select):
    on_select = None

    def __init__(
        self,
        id: str,
        placeholder: str,
        options: list[discord.SelectOption],
        on_select: Callable | None = None,
        disabled: bool = False,
    ):
        if on_select is not None:
            self.on_select = on_select

        super().__init__(
            placeholder=placeholder,
            options=options,
            custom_id=id,
            max_values=1,
            min_values=1,
            disabled=disabled,
        )

    async def callback(self, interaction: discord.Interaction):
        if self.on_select is not None and callable(self.on_select):
            await self.on_select(interaction, self.values[0] if len(self.values) == 1 else self.values)


class Container(discord.ui.Container):
    def __init__(self, *pre_children, **kwargs):
        if "color" in kwargs:
            kwargs["accent_color"] = kwargs["color"]
            del kwargs["color"]
        if "accent_color" not in kwargs:
            kwargs["accent_color"] = Colors.brown

        children = []
        new_children = []

        for chil in pre_children:
            if isinstance(chil, tuple):
                children.extend(chil)
            else:
                children.append(chil)

        for child in children:
            if not child:
                continue
            elif isinstance(child, str):
                if child == "===":
                    new_children.append(Separator())
                else:
                    new_children.append(TextDisplay(child))
            elif isinstance(child, (Button, discord.ui.Select)):
                new_children.append(ActionRow(child))
            else:
                new_children.append(child)

        super().__init__(*new_children, **kwargs)


class Section(discord.ui.Section):
    def __init__(self, *children, **kwargs):
        if "accessory" not in kwargs:
            new_children = []

            for child in children:
                if not child:
                    continue
                if isinstance(child, (Button, Thumbnail)):
                    kwargs["accessory"] = child
                else:
                    new_children.append(child)

            super().__init__(*new_children, **kwargs)
        else:
            super().__init__(*children, **kwargs)
