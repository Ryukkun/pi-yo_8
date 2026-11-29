import asyncio
import logging
import time
from typing import TYPE_CHECKING, Any

from discord import ActionRow, Button, Embed, Message, NotFound, SelectMenu

from pi_yo_8.core.snapshot import PlaybackSnapshot
from pi_yo_8.core.types import SENDABLE_CHANNEL_TYPES, SendableChannels
from pi_yo_8.core.url import UrlAnalyzer
from pi_yo_8.gui.utils import (
    EmbedTemplates,
    calculate_days_ago_text,
    format_large_number,
    format_seconds_to_time,
)
from pi_yo_8.gui.view import PlayerControlsView, send_play_option_message

if TYPE_CHECKING:
    from pi_yo_8.services.session import GuildSession

_log = logging.getLogger(__name__)


class EmbedController:
    def __init__(self, guild_session: "GuildSession") -> None:
        self.guild_session = guild_session
        self.latest_action_time = 0.0
        self.last_update_time = 0.0
        self.latest_action_channel: SendableChannels | None = None
        self.main_display: Message | None = None
        self.options_display: Message | None = None
        self._scheduled_task: asyncio.Task[None] | None = None
        self._refresh_lock = asyncio.Lock()
        self._was_active_playback: bool = False
        self._was_active_extraction: bool = False

    def record_channel_activity(self, channel: Any | None = None) -> None:
        self.latest_action_time = time.time()
        if isinstance(channel, SENDABLE_CHANNEL_TYPES):
            self.latest_action_channel = channel

    def schedule_update(self, delay: float = 10.0) -> None:
        """
        指定秒数後の更新を予約する。
        実行時に前回の実際の更新から delay 秒経っていなければ、
        前回の更新から delay 秒後になるよう自動調整して待機する。
        """
        if self._scheduled_task and not self._scheduled_task.done():
            return

        async def _runner() -> None:
            try:
                while True:
                    target_time = self.last_update_time + delay
                    now = time.time()
                    wait_sec = target_time - now
                    if wait_sec > 0.05:
                        await asyncio.sleep(min(wait_sec, delay))
                    else:
                        break
                await self.refresh_main_display()
            except asyncio.CancelledError:
                pass
            finally:
                self._scheduled_task = None

        try:
            loop = asyncio.get_running_loop()
            self._scheduled_task = loop.create_task(_runner())
        except RuntimeError:
            pass

    async def create_and_send_main_display(self) -> None:
        async with self._refresh_lock:
            await self._create_and_send_main_display_locked()

    async def _create_and_send_main_display_locked(self) -> None:
        try:
            self.last_update_time = time.time()
            channel = self.latest_action_channel
            if not channel:
                return

            embeds = await self.build_main_embeds()
            play_option = False
            if self.main_display:
                try:
                    await self.main_display.delete()
                except NotFound:
                    pass
                except Exception as e:
                    _log.warning(f"Failed to delete previous main_display: {e}")
                self.main_display = None

            if self.options_display:
                try:
                    await self.options_display.delete()
                    play_option = True
                except NotFound:
                    pass
                except Exception as e:
                    _log.warning(f"Failed to delete previous options_display: {e}")
                self.options_display = None

            self.main_display = await channel.send(
                embeds=embeds, view=PlayerControlsView(self.guild_session)
            )
            self.options_display = (
                await send_play_option_message(channel, self.guild_session)
                if play_option
                else None
            )
        except Exception:
            _log.info(f"Embed.create_and_send_main_display - {self.guild_session.guild.name}", exc_info=True)

    async def refresh_main_display(self) -> None:
        async with self._refresh_lock:
            self.last_update_time = time.time()
            channel = self.latest_action_channel
            if not channel:
                return

            # 既存の main_display が同じチャンネルの最下部にある場合は last_message キャッシュの有無に関わらず更新
            last_message_id = getattr(channel, "last_message_id", None)
            if self.main_display and self.main_display.channel.id == channel.id:
                is_at_bottom = last_message_id == self.main_display.id or (
                    self.options_display is not None and last_message_id == self.options_display.id
                )
                if is_at_bottom and await self._update_main_display(self.main_display):
                    return

            if last_message := channel.last_message:
                if self.guild_session.bot.user and self.guild_session.bot.user.id == last_message.author.id:
                    if last_message.embeds:
                        if embed_color := last_message.embeds[-1].colour:
                            if (
                                embed_color.value == EmbedTemplates.get_persistent_color().value
                                and self.main_display
                                and self.main_display.channel.id == channel.id
                            ):
                                if await self._update_main_display(self.main_display):
                                    return

                            if embed_color.value == EmbedTemplates.get_player_color().value:
                                if (
                                    self.main_display
                                    and self.main_display.id != last_message.id
                                ):
                                    try:
                                        await self.main_display.delete()
                                    except NotFound:
                                        pass
                                    except Exception as e:
                                        _log.warning(f"Failed to delete stale main_display: {e}")
                                self.main_display = last_message
                                if await self._update_main_display(last_message):
                                    return
            await self._create_and_send_main_display_locked()

    async def _update_main_display(self, target_message: Message) -> bool:
        embeds = await self.build_main_embeds()
        view = PlayerControlsView(self.guild_session)
        change_view = False
        components = target_message.components

        select_count = 0
        for row in components:
            if isinstance(row, ActionRow):
                for child in row.children:
                    if isinstance(child, SelectMenu):
                        select_count += 1
                        if child.placeholder == '履歴':
                            expected_opts = view.history_select_opt
                            expected_disabled = len(expected_opts) == 1 and expected_opts[0].value == 'none'
                            if child.disabled != expected_disabled:
                                change_view = True
                        else:
                            expected_opts = view.select_opt
                        if [opt.to_dict() for opt in expected_opts] != [opt.to_dict() for opt in child.options]:
                            change_view = True
                    elif isinstance(child, Button) and child.label in ('▶', 'II'):
                        if view.pause_play.label != child.label:
                            change_view = True
        if select_count != 2:
            change_view = True

        try:
            if change_view:
                self.main_display = await target_message.edit(embeds=embeds, view=view)
            else:
                # API節約: Embed内容に変化がなければ送信をスキップ
                if [e.to_dict() for e in target_message.embeds] == [e.to_dict() for e in embeds]:
                    return True
                self.main_display = await target_message.edit(embeds=embeds)
            return True
        except NotFound:
            if self.main_display and self.main_display.id == target_message.id:
                self.main_display = None
            return False
        except Exception as e:
            _log.warning(f"Embed._update_main_display failed - {self.guild_session.guild.name}: {e}")
            return True

    async def build_main_embed(self) -> Embed:
        snap = self.guild_session.get_snapshot()
        return self.render_embed_from_snapshot(snap)

    async def build_main_embeds(self) -> list[Embed]:
        snap = self.guild_session.get_snapshot()
        return self.render_embeds_from_snapshot(snap)

    def render_embeds_from_snapshot(self, snap: PlaybackSnapshot) -> list[Embed]:
        embeds: list[Embed] = []
        error_lines: list[str] = []
        if snap.stop_reason:
            error_lines.append(f"**再生停止**\n```\n{snap.stop_reason}\n```")
        for status in snap.statuses:
            if status.recent_errors:
                display_name = f"[{status.name}]({status.url})" if UrlAnalyzer(status.url).is_url else status.name
                header = f"{status.type_name}: {display_name}" if display_name else status.type_name
                errs = "\n".join(status.recent_errors)
                error_lines.append(f"**{header}**\n```\n{errs}\n```")

        if error_lines:
            desc = "\n".join(error_lines)
            if len(desc) > 3900:
                desc = desc[:3900] + "\n..."
            embeds.append(EmbedTemplates.create_failure_embed(title="ログ", description=desc))

        embeds.append(self.render_embed_from_snapshot(snap))
        return embeds

    def render_embed_from_snapshot(self, snap: PlaybackSnapshot) -> Embed:
        if snap.track:
            embed = Embed(title=snap.track.title, url=snap.track.web_url, colour=EmbedTemplates.get_player_color())
            if snap.track.thumbnail_url:
                embed.set_thumbnail(url=snap.track.thumbnail_url)
            if snap.track.uploader:
                embed.set_author(name=snap.track.uploader, url=snap.track.uploader_url or None)

            descriptions: list[str] = []
            if snap.track.view_count:
                descriptions.append(f'{format_large_number(snap.track.view_count)} 回再生')
            if snap.track.upload_date:
                descriptions.append(calculate_days_ago_text(snap.track.upload_date))
                descriptions.append(snap.track.upload_date)
            if descriptions:
                embed.description = '　'.join(descriptions) + "\n\u200B"

            if snap.is_playing_playlist and snap.playlist_title:
                playlist_title = snap.playlist_title
                playlist_url = snap.playlist_url or ""
                embed.add_field(
                    name="Playlist",
                    value=f"[{playlist_title}]({playlist_url})" if UrlAnalyzer(playlist_url).is_url else playlist_title,
                    inline=True,
                )
        else:
            embed = Embed(title='`_(:3」∠)_`', colour=EmbedTemplates.get_player_color())

        extracting_infos: list[str] = []
        for status in snap.statuses:
            if status.is_running:
                display_name = f"[{status.name}]({status.url})" if UrlAnalyzer(status.url).is_url else status.name
                type_name = status.type_name
                extracting_infos.append(f"{type_name}:{display_name}" if display_name else type_name)

        if extracting_infos:
            embed.add_field(name="解析中...", value="\n".join(extracting_infos), inline=True)

        if snap.track and snap.duration:
            bar_length = 28
            play_time = int(snap.timer)
            unit_time = snap.duration / bar_length
            progress_bar = ''
            progress_blocks = [' ', '▏', '▎', '▍', '▌', '▋', '▋', '▊', '▉', '█']
            for step in range(bar_length):
                time_offset = step * unit_time
                if time_offset <= play_time < (time_offset + unit_time):
                    level = int((play_time - time_offset) / unit_time * 9)
                    progress_bar += progress_blocks[min(level, 9)]
                elif time_offset <= play_time:
                    progress_bar += '█'
                else:
                    progress_bar += ' '
            formatted_play_time = format_seconds_to_time(play_time)
            formatted_duration = format_seconds_to_time(snap.duration)
            embed.add_field(
                name="\u200B",
                value=f'` {formatted_play_time} | {progress_bar} | {formatted_duration} `',
                inline=False,
            )

        return embed

    async def task_loop(self) -> None:
        try:
            now = time.time()
            snap = self.guild_session.get_snapshot()

            has_active_extraction = any(s.is_running for s in snap.statuses)
            is_active_playback = snap.has_audio_data and not snap.is_paused

            was_active = self._was_active_playback or self._was_active_extraction
            is_active = is_active_playback or has_active_extraction
            self._was_active_playback = is_active_playback
            self._was_active_extraction = has_active_extraction

            # 停止・一時停止・解析完了直後の場合、状態変化をUI（ボタンや進捗バー）に反映するため必ず1回更新を行う
            if was_active and not is_active:
                await self.refresh_main_display()
                return

            # 解析中は進行状況を迅速に反映 (5秒)
            if has_active_extraction:
                interval = 5.0
            elif is_active_playback:
                # 放置時間に応じて更新間隔を動的に延長 (10秒 〜 最大60秒)
                idle_time = now - self.latest_action_time
                if idle_time < 30:
                    interval = 10.0   # 操作直後: 10秒間隔
                elif idle_time < 120:
                    interval = 20.0   # 2分未満: 20秒間隔
                elif idle_time < 300:
                    interval = 30.0   # 5分未満: 30秒間隔
                else:
                    interval = 60.0   # 5分以上放置: 最大60秒間隔
            else:
                # 停止中・一時停止中は自動更新不要
                return

            # 前回の更新から interval 秒以上経過していれば更新を実行
            if (now - self.last_update_time) >= interval:
                await self.refresh_main_display()
        except Exception:
            _log.info(f"EmbedController.task_loop - {self.guild_session.guild.name}", exc_info=True)
