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

# ts is so vibecoded im sorry this rendering bs is too much for my brain

import datetime
import io
import re
from urllib.parse import urlparse

import discord
import requests
from PIL import Image, ImageColor, ImageDraw, ImageFont
from pilmoji import Pilmoji, getsize
from pilmoji.helpers import NodeType, to_nodes

CANVAS_WIDTH = 1067
AVATAR_SIZE = 80
AVATAR_X = 12
AVATAR_Y = 12
TEXT_X = 122
NAME_Y = 8
TEXT_Y = 50
LINE_HEIGHT = 45
MAX_TEXT_WIDTH = 930
MAX_ATTACH_WIDTH = 930
MAX_ATTACH_HEIGHT = 3600
MAX_CANVAS_HEIGHT = 4096
MAX_DECODE_PIXELS = 25_000_000
EMOJI_SCALE = 1.4

BG_DEFAULT = (49, 51, 56)
BG_PINGED = (73, 68, 60)
COLOR_PING_BG = "#414675"
COLOR_PING_BAR = "#FAA81A"
COLOR_TIMESTAMP = "#A3A4AA"
COLOR_BOT_BADGE = (88, 101, 242)
COLOR_GUILD_BADGE = (70, 70, 77)

FETCH_TIMEOUT = (5, 10)
FETCH_MAX_BYTES = 25 * 1024 * 1024
FETCH_HOSTS = {"discord.com", "cdn.discordapp.com", "media.discordapp.net"}


def _fetch_url(url: str) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in FETCH_HOSTS:
        raise ValueError(f"refusing to fetch {url}")
    with requests.get(url, timeout=FETCH_TIMEOUT, allow_redirects=False, stream=True) as resp:
        if resp.status_code != 200:
            raise ValueError(f"unexpected status {resp.status_code} for {url}")
        buf = bytearray()
        for chunk in resp.iter_content(65536):
            buf.extend(chunk)
            if len(buf) > FETCH_MAX_BYTES:
                raise ValueError(f"response too large for {url}")
        return bytes(buf)


FONTS = {
    "normal": _fetch_url("https://discord.com/assets/66d715454104d24e.woff2"),
    "semibold": _fetch_url("https://discord.com/assets/2df2c3ff74408972.woff2"),
    "bold": _fetch_url("https://discord.com/assets/189422196a4f8b53.woff2"),
    "italic": _fetch_url("https://discord.com/assets/dd24010f3cf7def7.woff2"),
    "bold_italic": _fetch_url("https://discord.com/assets/ce3b8055f5114434.woff2"),
}

body_fonts = {style: ImageFont.truetype(io.BytesIO(f), 32) for style, f in FONTS.items()}
time_font = ImageFont.truetype(io.BytesIO(FONTS["normal"]), 23)
badge_font = ImageFont.truetype(io.BytesIO(FONTS["semibold"]), 20)


def _text_size(font: ImageFont.FreeTypeFont, text: str) -> tuple[float, float]:
    bbox = font.getbbox(text)
    return bbox[2] - bbox[0], bbox[3] - bbox[1]


def _measure(text: str, font: ImageFont.FreeTypeFont) -> int:
    return getsize(text, font, emoji_scale_factor=EMOJI_SCALE)[0] if text else 0


def _measure_exact(text: str, font: ImageFont.FreeTypeFont) -> float:
    width = 0.0
    for line in to_nodes(text):
        for node in line:
            width += font.getlength(node.content) if node.type is NodeType.text else 1.375 * font.size
    return width


def _split_keep_spaces(segment: str) -> list[str]:
    return re.findall(r"\S+|\s+", segment)


def _fetch_image(url: str, size: tuple[int, int] | None = None) -> Image.Image | None:
    try:
        resp = _fetch_url(url)
        if not resp:
            return None
        img = Image.open(io.BytesIO(resp))
        if img.width * img.height > MAX_DECODE_PIXELS:
            return None
        img = img.convert("RGBA")
        if size:
            img = img.resize(size, Image.Resampling.LANCZOS)
        return img
    except Exception:
        return None


def _circular_avatar(url: str, diameter: int, bg: tuple) -> Image.Image:
    RAW = 800
    img = _fetch_image(url, (RAW, RAW)) or _fetch_image("https://cdn.discordapp.com/embed/avatars/0.png", (RAW, RAW)) or Image.new("RGBA", (RAW, RAW), bg)
    mask = Image.new("L", (RAW, RAW), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, RAW, RAW), fill=255)
    base = Image.new("RGBA", (RAW, RAW), bg)
    base.paste(img, (0, 0), mask)
    return base.resize((diameter, diameter), Image.Resampling.LANCZOS)


def _scale_to_box(img: Image.Image, max_size: tuple[int, int]) -> Image.Image:
    img.thumbnail(max_size, Image.Resampling.LANCZOS)
    return img


def _member_color(member: discord.User | discord.Member) -> tuple[int, int, int]:
    if not isinstance(member, discord.Member):
        return (255, 255, 255)
    c = member.color
    return (255, 255, 255) if (c.r, c.g, c.b) == (0, 0, 0) else (c.r, c.g, c.b)


def _format_timestamp(dt: datetime.datetime) -> str:
    fmt = "%H:%M" if dt.date() == discord.utils.utcnow().date() else "%d.%m.%Y, %H:%M"
    return dt.strftime(fmt)


_MD_RE = re.compile(r"\*\*\*(.+?)\*\*\*|\*\*(.+?)\*\*|\*(.+?)\*")
_DISCORD_EMOJI_RE = re.compile(r"<a?:[A-Za-z0-9_]+:\d+>")


def _parse_markdown(text: str) -> list[tuple[str, str]]:
    segments: list[tuple[str, str]] = []
    pos = 0
    for m in _MD_RE.finditer(text):
        if m.start() > pos:
            segments.append(("normal", text[pos : m.start()]))
        if m.group(1) is not None:
            segments.append(("bold_italic", m.group(1)))
        elif m.group(2) is not None:
            segments.append(("bold", m.group(2)))
        else:
            segments.append(("italic", m.group(3)))
        pos = m.end()
    if pos < len(text):
        segments.append(("normal", text[pos:]))
    return segments


def _break_text(text: str, fonts: dict[str, ImageFont.FreeTypeFont], max_width: int) -> tuple[list[list[tuple[str, str]]], list[tuple[int, int, int, int]]]:
    if not text:
        return [], []

    lines: list[list[tuple[str, str]]] = []
    pings: list[tuple[int, int, int, int]] = []

    def push_run(line: list[tuple[str, str]], style: str, chunk: str) -> None:
        if not chunk:
            return
        if line and line[-1][0] == style:
            line[-1] = (style, line[-1][1] + chunk)
        else:
            line.append((style, chunk))

    def runs_width(runs: list[tuple[str, str]]) -> int:
        return sum(_measure(chunk, fonts[style]) for style, chunk in runs)

    for paragraph in text.split("\n"):
        line_w = 0
        current: list[tuple[str, str]] = []
        pending_space: list[tuple[str, str]] = []
        word: list[tuple[str, str]] = []

        def append_runs(target: list[tuple[str, str]], runs: list[tuple[str, str]]) -> None:
            for style, chunk in runs:
                push_run(target, style, chunk)

        def finish_line(line: list[tuple[str, str]], width: int) -> tuple[list[tuple[str, str]], int]:
            if line:
                lines.append(line)
            return [], 0

        def emoji_aware_pieces(chunk: str) -> list[str]:
            """Split text safely for hard wrapping without splitting emoji markup."""
            pieces: list[str] = []
            pos = 0
            for match in _DISCORD_EMOJI_RE.finditer(chunk):
                before = chunk[pos : match.start()]
                for node in to_nodes(before)[0] if before else []:
                    pieces.extend(node.content if node.type is NodeType.text else [node.content])
                # Pilmoji stores only a Discord emoji's ID in its Node, so retain
                # the original markup here rather than deriving offsets from it.
                pieces.append(match.group())
                pos = match.end()
            after = chunk[pos:]
            for node in to_nodes(after)[0] if after else []:
                pieces.extend(node.content if node.type is NodeType.text else [node.content])
            return pieces

        def take_fitting_prefix(runs: list[tuple[str, str]], available: int, has_current: bool) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
            """Take as much as fits, treating each emoji as an indivisible unit."""
            prefix: list[tuple[str, str]] = []
            used = 0

            for run_index, (style, chunk) in enumerate(runs):
                pieces = emoji_aware_pieces(chunk)
                kept: list[str] = []
                for piece_index, piece in enumerate(pieces):
                    width = _measure(piece, fonts[style])
                    if used + width > available and (prefix or kept or has_current):
                        if kept:
                            push_run(prefix, style, "".join(kept))
                        rest = [(style, "".join(pieces[piece_index:])), *runs[run_index + 1 :]]
                        return prefix, rest
                    # An emoji or glyph wider than an empty line must still render.
                    used += width
                    kept.append(piece)

                if kept:
                    push_run(prefix, style, "".join(kept))

            return prefix, []

        def place_word(runs: list[tuple[str, str]], line: list[tuple[str, str]], width: int) -> tuple[list[tuple[str, str]], int]:
            remaining = runs
            while remaining:
                prefix, remaining = take_fitting_prefix(remaining, max_width - width, bool(line))
                append_runs(line, prefix)
                width += runs_width(prefix)
                if remaining:
                    line, width = finish_line(line, width)
            return line, width

        def commit_word(
            line: list[tuple[str, str]],
            spaces: list[tuple[str, str]],
            pending_word: list[tuple[str, str]],
            width: int,
        ) -> tuple[list[tuple[str, str]], list[tuple[str, str]], list[tuple[str, str]], int]:
            if not pending_word:
                return line, spaces, pending_word, width

            gap_w = runs_width(spaces)
            word_w = runs_width(pending_word)
            if line and width + gap_w + word_w <= max_width:
                append_runs(line, spaces)
                width += gap_w
            elif line:
                line, width = finish_line(line, width)
            # Whitespace at the start of a wrapped line is intentionally omitted.
            line, width = place_word(pending_word, line, width)
            return line, [], [], width

        for style, segment in _parse_markdown(paragraph):
            for token in _split_keep_spaces(segment):
                if token.isspace():
                    current, pending_space, word, line_w = commit_word(current, pending_space, word, line_w)
                    push_run(pending_space, style, token)
                else:
                    push_run(word, style, token)

        current, pending_space, word, line_w = commit_word(current, pending_space, word, line_w)
        # Trailing whitespace is never visible and should not consume line width.
        lines.append(current)

    # Ping rectangles are derived from the final layout, using the same widths
    # Pilmoji uses while rendering the styled runs.
    for y, line in enumerate(lines):
        x = 0
        for style, chunk in line:
            font = fonts[style]
            for m in re.finditer(r"@\S+", chunk):
                x0 = x + _measure(chunk[: m.start()], font)
                x1 = x + _measure(chunk[: m.end()], font)
                pings.append((x0, y * LINE_HEIGHT, x1, y * LINE_HEIGHT + LINE_HEIGHT))
            x += _measure(chunk, font)

    return lines, pings


def msg2img(message: discord.Message, member: discord.User | discord.Member) -> discord.File:
    text = message.clean_content or message.system_content
    nick = member.display_name or member.name
    color = _member_color(member)
    is_bot = member.bot
    is_pinged = message.mention_everyone
    attachments = message.attachments

    if not text and not attachments:
        # extract basic components
        for component in message.components:
            if not text and isinstance(component, discord.TextDisplay):
                text = component.content
            elif not attachments and isinstance(component, discord.MediaGalleryComponent):
                attachments = [i.media for i in component.items]

    if not text and not attachments:
        # still nothin
        text = "*Component rendering unsupported.*"

    lines, pings = _break_text(text, body_fonts, MAX_TEXT_WIDTH)
    n_lines = len(lines)

    attachment: Image.Image | None = None
    for a in attachments:
        url = a.proxy_url
        if not url or not a.content_type or "image" not in a.content_type:
            continue
        raw = _fetch_image(url)
        if raw is None:
            continue
        attachment = _scale_to_box(raw, (MAX_ATTACH_WIDTH, MAX_ATTACH_HEIGHT))
        break

    text_block_h = n_lines * LINE_HEIGHT

    if attachment:
        attach_h = attachment.size[1]
        if lines:
            attach_y = TEXT_Y + text_block_h + 10
            canvas_h = 60 + text_block_h + 10 + attach_h
        else:
            attach_y = TEXT_Y
            canvas_h = 60 + attach_h
    else:
        canvas_h = 60 + text_block_h
        attach_y = 0  # unused

    canvas_h = min(canvas_h, MAX_CANVAS_HEIGHT)

    bg = BG_PINGED if is_pinged else BG_DEFAULT
    canvas = Image.new("RGBA", (CANVAS_WIDTH, canvas_h), bg)
    draw = ImageDraw.Draw(canvas)

    if attachment:
        canvas.paste(attachment, (TEXT_X, attach_y), attachment)

    for px0, py0, px1, py1 in pings:
        draw.rounded_rectangle(
            (px0 + TEXT_X, py0 + 57, px1 + 115, py1 + 57),
            fill=ImageColor.getrgb(COLOR_PING_BG),
            radius=7,
        )

    if is_pinged:
        draw.rectangle((0, 0, 0, canvas_h - 10), fill=ImageColor.getrgb(COLOR_PING_BAR))

    avatar = _circular_avatar(member.display_avatar.url, AVATAR_SIZE, bg)
    canvas.paste(avatar, (AVATAR_X, AVATAR_Y), avatar)

    if member.avatar_decoration:
        deco = _fetch_image(member.avatar_decoration.url, (96, 96))
        if deco:
            canvas.paste(deco, (4, 4), deco)

    draw.text((TEXT_X, NAME_Y), nick, font=body_fonts["semibold"], fill=color)
    nick_w = int(_text_size(body_fonts["semibold"], nick)[0])

    icon_offset = 0
    if isinstance(member, discord.Member) and isinstance(member.display_icon, discord.Asset):
        icon = _fetch_image(member.display_icon.url, (30, 30))
        if icon:
            canvas.paste(icon, (TEXT_X + 8 + nick_w, NAME_Y + 7), icon)
            icon_offset = 38

    badge_offset = 0
    if is_bot or (member.primary_guild and member.primary_guild.tag):
        label = "APP" if is_bot else (member.primary_guild.tag or "")
        badge_color = COLOR_BOT_BADGE if is_bot else COLOR_GUILD_BADGE
        badge_x = TEXT_X + 3 + nick_w + icon_offset
        label_w = _text_size(badge_font, label)[0]

        draw.rounded_rectangle(
            (badge_x + 5, NAME_Y + 8, badge_x + 14 + label_w, NAME_Y + 36),
            fill=badge_color,
            radius=4,
        )
        draw.text((badge_x + 10, NAME_Y + 9), label, font=badge_font, fill=(255, 255, 255))
        badge_offset = label_w + 20

    with Pilmoji(canvas) as pilmoji:
        for i, line in enumerate(lines):
            x = TEXT_X
            y = TEXT_Y + i * LINE_HEIGHT
            for style, chunk in line:
                font = body_fonts[style]
                pilmoji.text((x, y), chunk, (255, 255, 255), font, emoji_scale_factor=EMOJI_SCALE)
                x += pilmoji.getsize(chunk, font, emoji_scale_factor=EMOJI_SCALE)[0]

    draw.text(
        (TEXT_X + 7 + nick_w + badge_offset + icon_offset, NAME_Y + 9),
        _format_timestamp(message.created_at),
        font=time_font,
        fill=ImageColor.getrgb(COLOR_TIMESTAMP),
    )

    with io.BytesIO() as buf:
        canvas.save(buf, "PNG")
        buf.seek(0)
        return discord.File(fp=buf, filename="catch.png")


def bar_graph(values: list[int], labels: list[str] | None = None, color: str = "#6E593C") -> io.BytesIO:
    width, height, gap = 800, 450, 12
    bar_width = (width - gap * (len(values) - 1)) // len(values)
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    max_value = max(values, default=0) or 1
    font = body_fonts["semibold"]
    for i, value in enumerate(values):
        bar_height = max(2, round(value / max_value * height))
        x = i * (bar_width + gap)
        draw.rectangle((x, height - bar_height, x + bar_width - 1, height - 1), fill=color)
        if labels:
            label = labels[i]
            left, top, right, bottom = draw.textbbox((0, 0), label, font=font)
            text_height = bottom - top
            text_x = x + (bar_width - (right - left)) // 2 - left
            text_y = height - text_height - 10
            draw.text((text_x, text_y), label, font=font, fill=COLOR_TIMESTAMP)
    buf = io.BytesIO()
    image.save(buf, "PNG")
    buf.seek(0)
    return buf
