"""Bot setup, on_ready, and on_message routing."""

from __future__ import annotations

import discord
import httpx
from discord.ext import commands

from .api import api_post
from .config import COMMAND_PREFIX, DISCORD_TOKEN
from .dashboard import run_dashboard
from .events import watch_events
from .formatting import extract_session_id
from .sessions import launch_session, poll_session, resume_session
from .state import BotState


def create_bot() -> commands.Bot:
    intents = discord.Intents.default()
    intents.message_content = True
    bot = commands.Bot(command_prefix=COMMAND_PREFIX, intents=intents, help_command=None)
    bot.state = BotState()  # type: ignore[attr-defined]
    return bot


async def setup_bot(bot: commands.Bot):
    """Load cogs and register event handlers."""
    state: BotState = bot.state  # type: ignore[attr-defined]

    await bot.load_extension("flint_discord.cogs.sessions")
    await bot.load_extension("flint_discord.cogs.admin")
    await bot.load_extension("flint_discord.cogs.tasks")

    @bot.event
    async def on_ready():
        print(f"Bot connected as {bot.user}")
        from .config import FLINT_SERVER_URL
        print(f"Flint server: {FLINT_SERVER_URL}")
        await bot.tree.sync()
        print("Slash commands synced")
        await state.rehydrate(bot)
        # Restart poll loops for rehydrated sessions
        for sid in list(state.tracked_sessions):
            bot.loop.create_task(poll_session(state, sid))
        bot.loop.create_task(watch_events(state, bot))
        bot.loop.create_task(run_dashboard(state, bot))

    @bot.event
    async def on_message(message: discord.Message):
        if message.author == bot.user:
            return
        if message.content.startswith(COMMAND_PREFIX):
            await bot.process_commands(message)
            return

        is_dm = isinstance(message.channel, discord.DMChannel)
        is_mentioned = bot.user in message.mentions if bot.user else False

        is_reply = False
        ref_msg: discord.Message | None = None
        if message.reference and message.reference.message_id:
            try:
                ref_msg = await message.channel.fetch_message(message.reference.message_id)
                if ref_msg.author == bot.user:
                    is_reply = True
            except discord.NotFound:
                pass

        is_in_thread = False
        thread_sid: str | None = None
        if isinstance(message.channel, discord.Thread):
            for sid, info in state.tracked_sessions.items():
                if info.get("thread") and info["thread"].id == message.channel.id:
                    is_in_thread = True
                    thread_sid = sid
                    break

        if not is_dm and not is_mentioned and not is_reply and not is_in_thread:
            return

        prompt = message.content
        if bot.user:
            prompt = prompt.replace(f"<@{bot.user.id}>", "").strip()
        if not prompt:
            return await message.reply("Send me a message and I'll pass it to Claude!")

        # Reply to a question -> answer the request
        if is_reply and ref_msg and ref_msg.id in state.question_messages:
            qinfo = state.question_messages[ref_msg.id]
            async with message.channel.typing():
                resp = await api_post(f"/orbh/sessions/{qinfo['session_id']}/respond", {"text": prompt})
                if resp and resp.get("status") == "responded":
                    await message.add_reaction("\u2705")
                    if qinfo.get("type") == "deferred":
                        await api_post(
                            f"/orbh/sessions/{qinfo['session_id']}/resume",
                            {"prompt": f"Your deferred question has been answered: {prompt}"},
                        )
                else:
                    error = resp.get("error", "Failed to respond") if resp else "Server error"
                    await message.reply(f"Error: {error}")
            return

        # Reply to a session embed -> resume
        if is_reply and ref_msg:
            resume_id = extract_session_id(ref_msg)
            if resume_id:
                async with message.channel.typing():
                    await resume_session(state, resume_id, prompt, message.channel, message, bot)
                return

        # Message in a tracked thread -> resume
        if is_in_thread and thread_sid:
            async with message.channel.typing():
                await resume_session(state, thread_sid, prompt, message.channel, message, bot)
            return

        # New session
        async with message.channel.typing():
            try:
                await launch_session(state, prompt, message.channel, message, bot)
            except httpx.ConnectError:
                await message.reply("Cannot connect to Flint server. Is it running?\n`flint server start`")
            except Exception as e:
                await message.reply(f"Error: {e}")


def run():
    bot = create_bot()

    @bot.event
    async def setup_hook():
        await setup_bot(bot)

    bot.run(DISCORD_TOKEN)
