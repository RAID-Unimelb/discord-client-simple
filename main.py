"""
Simple Discord bot that connects to a Flint server.
Sends user messages to POST /sessions and replies with Claude's response.
Reply to a bot message to continue that session.

Usage:
    uv run main.py
"""

import io
import os
import re

import discord
import httpx
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
FLINT_SERVER_URL = os.environ.get("FLINT_SERVER_URL", "http://127.0.0.1:7433")
MAX_TURNS = int(os.environ.get("MAX_TURNS", "10"))

# Embed description limit is 4096, regular message limit is 2000
EMBED_LIMIT = 4096

# Pattern to extract session ID from embed footer
SESSION_ID_PATTERN = re.compile(r"session: ([0-9a-f\-]{36})")

intents = discord.Intents.default()
intents.message_content = True

client = discord.Client(intents=intents)


@client.event
async def on_ready():
    print(f"Bot connected as {client.user}")
    print(f"Flint server: {FLINT_SERVER_URL}")


def extract_session_id(message: discord.Message) -> str | None:
    """Extract session ID from a bot message's embed footer."""
    for embed in message.embeds:
        if embed.footer and embed.footer.text:
            match = SESSION_ID_PATTERN.search(embed.footer.text)
            if match:
                return match.group(1)
    return None


def build_reply(reply_text: str, session_id: str):
    """Return (embed, file) tuple based on response length."""

    footer_text = f"session: {session_id}"

    if len(reply_text) <= EMBED_LIMIT:
        embed = discord.Embed(description=reply_text, color=0x6B5CE7)
        embed.set_footer(text=footer_text)
        return embed, None

    # Too long for embed — send summary in embed + full response as file
    preview = reply_text[:200] + "..."
    embed = discord.Embed(
        description=f"{preview}\n\n*Full response attached as file.*",
        color=0x6B5CE7,
    )
    embed.set_footer(text=footer_text)
    file = discord.File(
        fp=io.StringIO(reply_text),
        filename="response.md",
    )
    return embed, file


@client.event
async def on_message(message: discord.Message):
    if message.author == client.user:
        return

    is_dm = isinstance(message.channel, discord.DMChannel)
    is_mentioned = client.user in message.mentions if client.user else False

    # Check if this is a reply to one of our messages
    is_reply_to_bot = False
    resume_session_id = None
    if message.reference and message.reference.message_id:
        try:
            ref_msg = await message.channel.fetch_message(message.reference.message_id)
            if ref_msg.author == client.user:
                is_reply_to_bot = True
                resume_session_id = extract_session_id(ref_msg)
        except discord.NotFound:
            pass

    if not is_dm and not is_mentioned and not is_reply_to_bot:
        return

    prompt = message.content
    if client.user:
        prompt = prompt.replace(f"<@{client.user.id}>", "").strip()

    if not prompt:
        await message.reply("Send me a message and I'll ask Claude!")
        return

    async with message.channel.typing():
        try:
            payload: dict = {"prompt": prompt, "maxTurns": MAX_TURNS}
            if resume_session_id:
                payload["sessionId"] = resume_session_id

            async with httpx.AsyncClient(timeout=httpx.Timeout(600.0)) as http:
                response = await http.post(
                    f"{FLINT_SERVER_URL}/sessions",
                    json=payload,
                )

            if response.status_code != 200:
                error = response.json().get("error", "Unknown error")
                await message.reply(f"Server error: {error}")
                return

            data = response.json()
            reply_text = data.get("response", "No response from Claude.")
            session_id = data.get("sessionId", "unknown")

            embed, file = build_reply(reply_text, session_id)

            if file:
                await message.reply(embed=embed, file=file)
            else:
                await message.reply(embed=embed)

        except httpx.ConnectError:
            await message.reply(
                "Cannot connect to Flint server. Is it running?\n"
                f"`flint server start` at the Flint workspace."
            )
        except Exception as e:
            await message.reply(f"Error: {e}")


if __name__ == "__main__":
    client.run(DISCORD_TOKEN)
