import asyncio
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from pi_yo_8.core.play_mode import PlayMode
from pi_yo_8.core.queue import PlayQueue
from pi_yo_8.core.snapshot import PlaybackSnapshot
from pi_yo_8.gui.controller import EmbedController
from pi_yo_8.gui.utils import EmbedTemplates


def _make_mock_session() -> MagicMock:
    session = MagicMock()
    session.guild.name = "TestGuild"
    session.bot.user.id = 999
    session.music.queue = PlayQueue()
    session.music.status = PlayMode()
    session.music.player_track.is_paused.return_value = True
    session.get_snapshot.return_value = PlaybackSnapshot()
    return session


def _make_mock_channel(channel_id: int = 100) -> MagicMock:
    channel = MagicMock()
    channel.id = channel_id
    channel.last_message = None
    channel.last_message_id = None
    return channel


@pytest.mark.asyncio
async def test_concurrent_refresh_main_display_sends_only_once():
    session = _make_mock_session()
    controller = EmbedController(session)
    channel = _make_mock_channel(100)
    controller.latest_action_channel = channel  # type: ignore[assignment]

    sent_messages: list[MagicMock] = []

    async def fake_send(**kwargs):
        await asyncio.sleep(0.02)
        msg = MagicMock()
        msg.id = 1000 + len(sent_messages)
        msg.channel = channel
        msg.author.id = 999
        msg.embeds = kwargs.get("embeds", [])
        msg.components = []
        msg.delete = AsyncMock()

        async def fake_edit(**edit_kwargs):
            if "embeds" in edit_kwargs:
                msg.embeds = edit_kwargs["embeds"]
            return msg

        msg.edit = AsyncMock(side_effect=fake_edit)
        channel.last_message = msg
        channel.last_message_id = msg.id
        sent_messages.append(msg)
        return msg

    channel.send = AsyncMock(side_effect=fake_send)

    await asyncio.gather(
        controller.refresh_main_display(),
        controller.refresh_main_display(),
        controller.refresh_main_display(),
    )

    assert len(sent_messages) == 1
    assert controller.main_display is sent_messages[0]
    sent_messages[0].delete.assert_not_called()


@pytest.mark.asyncio
async def test_refresh_updates_existing_when_last_message_cache_is_none():
    session = _make_mock_session()
    controller = EmbedController(session)
    channel = _make_mock_channel(100)
    controller.latest_action_channel = channel  # type: ignore[assignment]

    existing = MagicMock()
    existing.id = 555
    existing.channel = channel
    existing.embeds = []
    existing.components = []
    existing.delete = AsyncMock()

    edited_msg = MagicMock()
    edited_msg.id = 555
    edited_msg.channel = channel
    existing.edit = AsyncMock(return_value=edited_msg)

    controller.main_display = existing
    # キャッシュ(last_message)がNoneでもlast_message_idが一致していれば更新のみ行う
    channel.last_message = None
    channel.last_message_id = 555
    channel.send = AsyncMock()

    await controller.refresh_main_display()

    channel.send.assert_not_called()
    existing.delete.assert_not_called()
    existing.edit.assert_awaited_once()
    assert controller.main_display is edited_msg


@pytest.mark.asyncio
async def test_refresh_recreates_and_deletes_old_when_other_message_arrives():
    session = _make_mock_session()
    controller = EmbedController(session)
    channel = _make_mock_channel(100)
    controller.latest_action_channel = channel  # type: ignore[assignment]

    old_msg = MagicMock()
    old_msg.id = 555
    old_msg.channel = channel
    old_msg.delete = AsyncMock()
    controller.main_display = old_msg

    user_msg = MagicMock()
    user_msg.id = 777
    user_msg.author.id = 12345
    user_msg.embeds = []
    channel.last_message = user_msg
    channel.last_message_id = 777

    new_msg = MagicMock()
    new_msg.id = 888
    new_msg.channel = channel
    channel.send = AsyncMock(return_value=new_msg)

    await controller.refresh_main_display()

    old_msg.delete.assert_awaited_once()
    channel.send.assert_awaited_once()
    assert controller.main_display is new_msg


@pytest.mark.asyncio
async def test_update_main_display_does_not_duplicate_on_transient_edit_error():
    session = _make_mock_session()
    controller = EmbedController(session)
    channel = _make_mock_channel(100)
    controller.latest_action_channel = channel  # type: ignore[assignment]

    existing = MagicMock()
    existing.id = 555
    existing.channel = channel
    existing.author.id = 999
    existing.embeds = [discord.Embed(title="old", colour=EmbedTemplates.get_player_color())]
    existing.components = []
    existing.edit = AsyncMock(side_effect=RuntimeError("transient error"))

    controller.main_display = existing
    channel.last_message = existing
    channel.last_message_id = 555
    channel.send = AsyncMock()

    await controller.refresh_main_display()

    channel.send.assert_not_called()
    assert controller.main_display is existing
