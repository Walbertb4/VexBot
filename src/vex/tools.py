import logging
from typing import Any, Optional

import discord
from discord.ext import commands
from google.genai import types

from vex.memory import add_fact, remove_fact

logger = logging.getLogger("specbot.tools")

_TR_TRANSLATION = str.maketrans("çğıİöşüÇĞÖŞÜ", "cgiiosucgosu")
MAX_READ_MESSAGES = 20


def normalize_name(text: str) -> str:
    cleaned = text.strip().lstrip("#@").translate(_TR_TRANSLATION).lower()
    return "".join(ch for ch in cleaned if ch.isalnum())


def _find_channel(
    channels: list[Any], channel_name: str, kind: str
) -> tuple[Optional[Any], str]:
    target = normalize_name(channel_name)
    if not target:
        return None, "Missing channel name."
    exact = [c for c in channels if normalize_name(c.name) == target]
    if len(exact) == 1:
        return exact[0], ""
    matches = exact or [c for c in channels if target in normalize_name(c.name)]
    if not matches:
        return None, f"No {kind} channel matching '{channel_name}' found."
    if len(matches) > 1:
        prefix = "#" if kind == "text" else ""
        names = ", ".join(f"{prefix}{c.name}" for c in matches[:5])
        return None, f"Multiple {kind} channels match '{channel_name}': {names}."
    return matches[0], ""


def find_text_channel(
    guild: discord.Guild, channel_name: str
) -> tuple[Optional[discord.TextChannel], str]:
    return _find_channel(list(getattr(guild, "text_channels", [])), channel_name, "text")


def find_voice_channel(
    guild: discord.Guild, channel_name: str
) -> tuple[Optional[discord.VoiceChannel], str]:
    return _find_channel(list(getattr(guild, "voice_channels", [])), channel_name, "voice")


def find_voice_member(
    guild: discord.Guild, member_name: str, bot_user_id: Optional[int]
) -> tuple[Optional[discord.Member], str]:
    target = normalize_name(member_name)
    if not target:
        return None, "Missing member name."

    def _match_in(members: list[discord.Member]) -> list[discord.Member]:
        candidates = [m for m in members if not m.bot and m.id != bot_user_id]
        exact: list[discord.Member] = []
        partial: list[discord.Member] = []
        for m in candidates:
            aliases = [
                normalize_name(v)
                for v in (m.display_name, getattr(m, "global_name", None) or "", m.name)
                if v
            ]
            if any(a == target for a in aliases):
                exact.append(m)
            elif any(target in a for a in aliases):
                partial.append(m)
        return exact or partial

    vc = getattr(guild, "voice_client", None)
    if vc and getattr(vc, "channel", None):
        local_matches = _match_in(list(vc.channel.members))
        if len(local_matches) == 1:
            return local_matches[0], ""
        if len(local_matches) > 1:
            names = ", ".join(m.display_name for m in local_matches[:5])
            return None, f"Multiple users in voice match '{member_name}': {names}."

    all_voice_members = [
        m for ch in getattr(guild, "voice_channels", []) for m in getattr(ch, "members", [])
    ]
    matches = _match_in(all_voice_members)
    if not matches:
        return None, f"No user matching '{member_name}' is currently in a voice channel."
    if len(matches) > 1:
        names = ", ".join(m.display_name for m in matches[:5])
        return None, f"Multiple voice users match '{member_name}': {names}."
    return matches[0], ""


def build_vex_tools() -> list[types.Tool]:
    nb = types.Behavior.NON_BLOCKING
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="play_music",
                    description=(
                        "Search YouTube and play a song, artist, or playlist in the Discord voice channel. "
                        "Use when asked to play music (e.g. 'Manifest aç' or 'play Daft Punk')."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Song title, artist, search keywords, or YouTube URL.",
                            }
                        },
                        "required": ["query"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="skip_music",
                    description=(
                        "Skip the currently playing music track, multiple tracks (count), or all queued tracks (all=true)."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "count": {
                                "type": "integer",
                                "description": "Number of tracks to skip including current (default 1).",
                            },
                            "all": {
                                "type": "boolean",
                                "description": "If true, skip current track and clear the entire queue.",
                            },
                        },
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="stop_music",
                    description="Stop music playback and clear the queue without leaving voice.",
                    parameters_json_schema={"type": "object", "properties": {}},
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="set_volume",
                    description="Set the music playback volume percentage between 0 and 1000.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "level": {
                                "type": "integer",
                                "description": "Volume percentage (0-1000).",
                            }
                        },
                        "required": ["level"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="get_music_queue",
                    description="Get the currently playing track and upcoming songs in the music queue.",
                    parameters_json_schema={"type": "object", "properties": {}},
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="remember_fact",
                    description=(
                        "Save an important long-term user preference, nickname, or instruction. "
                        "Only call when explicitly asked to remember something — never for casual chat."
                    ),
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "fact": {
                                "type": "string",
                                "description": "Short statement of the preference or fact to remember.",
                            }
                        },
                        "required": ["fact"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="forget_fact",
                    description="Forget a previously saved user preference or fact by keyword.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "keyword": {
                                "type": "string",
                                "description": "Keyword matching the saved fact to remove.",
                            }
                        },
                        "required": ["keyword"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="list_channels",
                    description="List text and voice channels in this Discord server.",
                    parameters_json_schema={"type": "object", "properties": {}},
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="list_voice_members",
                    description="List members currently in each voice channel along with mute/deaf status.",
                    parameters_json_schema={"type": "object", "properties": {}},
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="read_channel_messages",
                    description="Read the most recent messages from a Discord text channel.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "channel_name": {
                                "type": "string",
                                "description": "Name or partial name of the target text channel.",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Number of recent messages to read (1-20, default 10).",
                            },
                        },
                        "required": ["channel_name"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="send_channel_message",
                    description="Send a text message to a Discord text channel in this server.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "channel_name": {
                                "type": "string",
                                "description": "Name or partial name of the target text channel.",
                            },
                            "message": {
                                "type": "string",
                                "description": "Exact text message content to post.",
                            },
                        },
                        "required": ["channel_name", "message"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="disconnect_voice_member",
                    description="Disconnect a specific user from their current Discord voice channel.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "member_name": {
                                "type": "string",
                                "description": "Display name or username of the member to disconnect.",
                            }
                        },
                        "required": ["member_name"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="move_voice_member",
                    description="Move a specific user from their current voice channel to another voice channel.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "member_name": {
                                "type": "string",
                                "description": "Display name or username of the member to move.",
                            },
                            "channel_name": {
                                "type": "string",
                                "description": "Name or partial name of the destination voice channel.",
                            },
                        },
                        "required": ["member_name", "channel_name"],
                    },
                    behavior=nb,
                ),
                types.FunctionDeclaration(
                    name="mute_voice_member",
                    description="Server mute or unmute a specific user in voice.",
                    parameters_json_schema={
                        "type": "object",
                        "properties": {
                            "member_name": {
                                "type": "string",
                                "description": "Display name or username of the member to mute or unmute.",
                            },
                            "muted": {
                                "type": "boolean",
                                "description": "True to server mute, False to unmute (default True).",
                            },
                        },
                        "required": ["member_name"],
                    },
                    behavior=nb,
                ),
            ]
        )
    ]


def _can_view(channel: Any, member: Optional[discord.Member]) -> bool:
    if member is None:
        return True
    perms = channel.permissions_for(member)
    return bool(getattr(perms, "view_channel", True))


async def _handle_list_channels(guild: discord.Guild, speaker: Optional[discord.Member]) -> str:
    text_names = [
        f"#{c.name}"
        for c in getattr(guild, "text_channels", [])
        if _can_view(c, guild.me) and _can_view(c, speaker)
    ]
    voice_names = [
        c.name
        for c in getattr(guild, "voice_channels", [])
        if _can_view(c, guild.me) and _can_view(c, speaker)
    ]
    text_part = ", ".join(text_names) if text_names else "none"
    voice_part = ", ".join(voice_names) if voice_names else "none"
    return f"Text channels: {text_part}. Voice channels: {voice_part}."


async def _handle_list_voice_members(
    guild: discord.Guild, speaker: Optional[discord.Member]
) -> str:
    parts: list[str] = []
    for ch in getattr(guild, "voice_channels", []):
        if not (_can_view(ch, guild.me) and _can_view(ch, speaker)):
            continue
        members = list(getattr(ch, "members", []))
        if not members:
            continue
        entries: list[str] = []
        for m in members:
            flags: list[str] = []
            vs = getattr(m, "voice", None)
            if vs:
                if getattr(vs, "mute", False):
                    flags.append("server-muted")
                elif getattr(vs, "self_mute", False):
                    flags.append("muted")
                if getattr(vs, "deaf", False):
                    flags.append("server-deaf")
                elif getattr(vs, "self_deaf", False):
                    flags.append("deaf")
            if getattr(m, "bot", False):
                flags.append("bot")
            suffix = f" ({', '.join(flags)})" if flags else ""
            entries.append(f"{m.display_name}{suffix}")
        parts.append(f"{ch.name}: {', '.join(entries)}")
    return "; ".join(parts) if parts else "No one is currently in any voice channel."


async def _handle_read_channel_messages(
    guild: discord.Guild,
    channel_name: str,
    limit: int,
    speaker: Optional[discord.Member],
) -> str:
    channel, err = find_text_channel(guild, channel_name)
    if err or channel is None:
        return err
    if guild.me and not channel.permissions_for(guild.me).read_message_history:
        return f"I don't have permission to read message history in #{channel.name}."
    if speaker and not channel.permissions_for(speaker).read_message_history:
        return f"You don't have permission to read message history in #{channel.name}."

    clamped = max(1, min(MAX_READ_MESSAGES, int(limit or 10)))
    messages = [msg async for msg in channel.history(limit=clamped)]
    if not messages:
        return f"No messages found in #{channel.name}."
    messages.reverse()
    lines: list[str] = []
    for msg in messages:
        content = (msg.content or "").strip()
        if not content:
            if getattr(msg, "attachments", None):
                content = "[attachment]"
            elif getattr(msg, "embeds", None):
                content = "[embed]"
            else:
                content = "[empty]"
        lines.append(f"{msg.author.display_name}: {content[:200]}")
    return f"Last {len(lines)} message(s) in #{channel.name}:\n" + "\n".join(lines)


async def run_vex_tool(
    bot: commands.Bot,
    guild: discord.Guild,
    text_channel_id: Optional[int],
    name: str,
    args: dict[str, Any],
    speaker_id: Optional[int] = None,
) -> str:
    """Execute a VE.X. tool by name and return its string result."""
    music_cog = bot.get_cog("MusicCog")
    speaker = guild.get_member(speaker_id) if speaker_id else None
    bot_uid = bot.user.id if bot.user else None

    if name == "remember_fact":
        return add_fact(str(args.get("fact", "")))
    if name == "forget_fact":
        return remove_fact(str(args.get("keyword", "")))

    if name == "list_channels":
        return await _handle_list_channels(guild, speaker)
    if name == "list_voice_members":
        return await _handle_list_voice_members(guild, speaker)
    if name == "read_channel_messages":
        return await _handle_read_channel_messages(
            guild,
            str(args.get("channel_name", "")).strip(),
            int(args.get("limit", 10) or 10),
            speaker,
        )

    if name == "send_channel_message":
        channel_name = str(args.get("channel_name", "")).strip()
        message = str(args.get("message", "")).strip()
        if not message:
            return "Missing message text."
        channel, err = find_text_channel(guild, channel_name)
        if err or channel is None:
            return err
        if guild.me and not channel.permissions_for(guild.me).send_messages:
            return f"I don't have permission to send messages in #{channel.name}."
        if speaker and not channel.permissions_for(speaker).send_messages:
            return f"You don't have permission to send messages in #{channel.name}."
        await channel.send(
            message[:1900],
            allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True),
        )
        return f"Sent message to #{channel.name}."

    if name == "disconnect_voice_member":
        member_name = str(args.get("member_name", "")).strip()
        member, err = find_voice_member(guild, member_name, bot_uid)
        if err or member is None or not member.voice or not member.voice.channel:
            return err or f"User '{member_name}' is not in a voice channel."
        if guild.me and not member.voice.channel.permissions_for(guild.me).move_members:
            return "I don't have permission to disconnect members from voice."
        if (
            speaker
            and speaker.id != member.id
            and not member.voice.channel.permissions_for(speaker).move_members
        ):
            return "You don't have permission to disconnect members from voice."
        await member.move_to(None, reason="Requested via VE.X. voice command")
        return f"Disconnected {member.display_name} from voice."

    if name == "move_voice_member":
        member_name = str(args.get("member_name", "")).strip()
        channel_name = str(args.get("channel_name", "")).strip()
        member, err = find_voice_member(guild, member_name, bot_uid)
        if err or member is None or not member.voice or not member.voice.channel:
            return err or f"User '{member_name}' is not in a voice channel."
        target_ch, ch_err = find_voice_channel(guild, channel_name)
        if ch_err or target_ch is None:
            return ch_err
        if guild.me and (
            not member.voice.channel.permissions_for(guild.me).move_members
            or not target_ch.permissions_for(guild.me).move_members
        ):
            return "I don't have permission to move members to that voice channel."
        if speaker and (
            not member.voice.channel.permissions_for(speaker).move_members
            or not target_ch.permissions_for(speaker).move_members
        ):
            return "You don't have permission to move members in voice."
        await member.move_to(target_ch, reason="Requested via VE.X. voice command")
        return f"Moved {member.display_name} to {target_ch.name}."

    if name == "mute_voice_member":
        member_name = str(args.get("member_name", "")).strip()
        muted = bool(args.get("muted", True))
        member, err = find_voice_member(guild, member_name, bot_uid)
        if err or member is None or not member.voice or not member.voice.channel:
            return err or f"User '{member_name}' is not in a voice channel."
        if guild.me and not member.voice.channel.permissions_for(guild.me).mute_members:
            return "I don't have permission to mute members in voice."
        if speaker and not member.voice.channel.permissions_for(speaker).mute_members:
            return "You don't have permission to mute members in voice."
        await member.edit(mute=muted, reason="Requested via VE.X. voice command")
        action = "Server muted" if muted else "Server unmuted"
        return f"{action} {member.display_name}."

    if name in ("play_music", "skip_music", "stop_music", "set_volume", "get_music_queue"):
        if music_cog is None:
            return "Music module is not loaded."
        if name == "play_music":
            query = str(args.get("query", "")).strip()
            return (
                await music_cog.voice_play(guild, query, text_channel_id)
                if query
                else "Missing song query."
            )
        if name == "skip_music":
            count = int(args.get("count", 1) or 1)
            skip_all = bool(args.get("all", False))
            return music_cog.voice_skip(guild, count=count, skip_all=skip_all)
        if name == "stop_music":
            return music_cog.voice_stop(guild)
        if name == "set_volume":
            return music_cog.voice_set_volume(guild, int(args.get("level", 100)))
        if name == "get_music_queue":
            return music_cog.voice_get_queue(guild)

    return f"Unknown tool: {name}"


async def execute_vex_tool(
    bot: commands.Bot,
    guild: discord.Guild,
    text_channel_id: Optional[int],
    session: Any,
    fc: types.FunctionCall,
    speaker_id: Optional[int] = None,
) -> None:
    name = fc.name or ""
    args = dict(fc.args or {})
    try:
        result = await run_vex_tool(bot, guild, text_channel_id, name, args, speaker_id=speaker_id)
    except Exception as exc:
        logger.exception("VE.X. tool %s failed", name)
        result = f"Tool error: {exc}"

    logger.info("VE.X. tool %s(%s) -> %s", name, args, result)
    coordinator = getattr(bot, "coordinator", None)
    if coordinator is not None:
        await coordinator.send_log(guild, f"**VE.X.** `{name}` → {result}")
    try:
        await session.send_tool_response(
            function_responses=[
                types.FunctionResponse(id=fc.id, name=name, response={"result": result})
            ]
        )
    except Exception:
        logger.exception("Failed to send tool response for %s", name)
