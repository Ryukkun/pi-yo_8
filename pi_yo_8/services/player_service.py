import asyncio
import logging
import re
import time
from collections.abc import Callable

from pi_yo_8.core.play_mode import PlayMode
from pi_yo_8.core.queue import PlayQueue
from pi_yo_8.core.track import Track
from pi_yo_8.engine.track_stream import AudioTrack
from pi_yo_8.sources.lazy_playlist import LazyPlaylist, ensure_track_playable
from pi_yo_8.sources.resolver import TrackResolver
from pi_yo_8.sources.status import StatusManager

_log = logging.getLogger(__name__)

re_skip = re.compile(r'^((-|)\d+)([hms])$')
re_skip_set_h = re.compile(r'^(\d+)[:;,](\d+)[:;,](\d+)$')
re_skip_set_m = re.compile(r'^(\d+)[:;,](\d+)$')


class PlayerService:
    MAX_CONSECUTIVE_QUICK_ENDS = 3
    QUICK_END_SECONDS = 1.0

    def __init__(
        self,
        guild_name: str,
        audio_track: AudioTrack,
        on_status_report: Callable[[StatusManager], None] | None = None,
        on_track_change: Callable[[], None] | None = None,
    ) -> None:
        self.guild_name = guild_name
        self.player_track = audio_track
        self.queue = PlayQueue()
        self.status = PlayMode()
        self.on_status_report = on_status_report
        self.on_track_change = on_track_change
        self.last_played_url: str | None = None
        self.last_played_time: float = 0.0
        self._consecutive_quick_ends: int = 0
        self.stop_reason: str | None = None

    def reset_failure_state(self) -> None:
        """連続失敗カウントと停止理由をリセットする。"""
        self._consecutive_quick_ends = 0
        self.stop_reason = None

    async def resume_or_play(self) -> None:
        """一時停止中なら再開し、停止状態でもキューに曲があれば現在位置から再生する。"""
        self.reset_failure_state()
        if self.player_track.has_audio_data():
            self.player_track.resume()
            return
        if self.queue.play_queue:
            await self.play_loop()
            if self.player_track.has_audio_data():
                self.player_track.resume()

    async def enqueue(self, query: str) -> None:
        if not query:
            await self.resume_or_play()
            return

        result, _ = await TrackResolver.resolve(query, on_status=self.on_status_report)
        if not result:
            return

        self.reset_failure_state()
        self.queue.play_queue.append(result)
        if len(self.queue.play_queue) == 1 and isinstance(result, LazyPlaylist):
            self.status = result.status
        if not self.player_track.has_audio_data():
            await self.play_loop()
        if self.player_track.has_audio_data():
            self.player_track.resume()

    async def play(self, query: str) -> None:
        if not query:
            await self.resume_or_play()
            return

        result, _ = await TrackResolver.resolve(query, on_status=self.on_status_report)
        if not result:
            return

        self.reset_failure_state()
        if self.queue.play_queue:
            await self._advance_and_update_status(ignore_playlist=True)
        self.queue.play_queue.appendleft(result)

        if isinstance(result, LazyPlaylist):
            self.status = result.status

        await self.play_loop()
        if self.player_track.has_audio_data():
            self.player_track.resume()

    async def get_current_playable_track(self) -> Track | None:
        raw = self.queue.get_current_raw()
        if not raw:
            return None
        if isinstance(raw, LazyPlaylist):
            track = await raw.get_current_track()
            if track is not None:
                return track
            if raw.next_indexes:
                idx = raw.next_indexes[0]
                if idx < len(raw.entries) and raw.entries[idx].rate_limited:
                    self.stop_reason = (
                        "yt-dlpへのリクエストが集中しているため一時的に停止しました。"
                        "少し待ってから ▶ で再開してください。"
                    )
                    return None
            await self._advance_and_update_status(1)
            return await self.get_current_playable_track()
        if isinstance(raw, Track):
            if await ensure_track_playable(raw, on_status=self.on_status_report):
                return raw
            if raw.rate_limited:
                _log.warning(f"{self.guild_name} : Track '{raw.title}' rate-limited. Stopping without skipping.")
                self.stop_reason = (
                    "yt-dlpへのリクエストが集中しているため一時的に停止しました。"
                    "少し待ってから ▶ で再開してください。"
                )
                return None
            # 再生不能なら次へスキップ
            await self.skip_tracks(1)
            return await self.get_current_playable_track()
        return None

    async def play_loop(self, played_url: str | None = None, played_at: float = 0.0) -> None:
        current_raw = self.queue.get_current_raw()
        if current_raw:
            url_match = (played_url is not None and self.last_played_url == played_url)
            elapsed = time.time() - played_at
            quick_end = (played_at > 0.0) and (elapsed <= self.QUICK_END_SECONDS)
            if played_at > 0.0:
                if quick_end:
                    self._consecutive_quick_ends += 1
                else:
                    self._consecutive_quick_ends = 0

            if self._consecutive_quick_ends >= self.MAX_CONSECUTIVE_QUICK_ENDS:
                self.stop_reason = (
                    f"再生が{self.MAX_CONSECUTIVE_QUICK_ENDS}回連続で失敗したため停止しました。"
                    "少し待ってから ▶ またはスキップで再開してください。"
                )
                _log.warning(
                    f"{self.guild_name} : Stopped playback after {self._consecutive_quick_ends} consecutive quick ends."
                )
                self.player_track.pause()
                if self.on_track_change:
                    self.on_track_change()
                return

            if not self.status.loop and (url_match or quick_end):
                if quick_end:
                    _log.warning(f"{self.guild_name} : Track ended abruptly ({elapsed:.3f}s). Advancing queue.")
                await self._advance_and_update_status()

        track = await self.get_current_playable_track()
        if track and track.is_stream_ready():
            self.stop_reason = None
            self.last_played_url = track.stream_info.url if track.stream_info else None
            self.last_played_time = time.time()
            _log.info(f"{self.guild_name} : Now Playing '{track.title}' [{track.web_url}] [Queue items: {len(self.queue.play_queue)}]")
            if self.on_track_change:
                self.on_track_change()

            loop = asyncio.get_running_loop()
            await self.player_track.play(
                track,
                after=lambda: asyncio.run_coroutine_threadsafe(
                    self.play_loop(self.last_played_url, self.last_played_time), loop
                )
            )
        else:
            _log.info(f"{self.guild_name} : Play loop finished - no more tracks to play.")
            self.player_track.pause()
            if self.on_track_change:
                self.on_track_change()

    def _sync_head_status(self) -> None:
        if self.queue.play_queue:
            head = self.queue.play_queue[0]
            if isinstance(head, LazyPlaylist):
                head.status.set(self.status.loop, self.status.loop_pl, self.status.random_pl)
                self.status = head.status

    async def _advance_and_update_status(self, count: int = 1, ignore_playlist: bool = False) -> bool:
        if count == 0:
            return bool(self.queue.play_queue)
        res = await self.queue.next(count, ignore_playlist)
        if res:
            self._sync_head_status()
        return res

    async def skip_tracks(self, count: int = 1) -> None:
        if count == 0:
            return
        self.reset_failure_state()
        res = await self._advance_and_update_status(count)
        if not res:
            return
        await self.play_loop()
        if self.player_track.has_audio_data() and self.player_track.is_paused():
            self.player_track.resume()

    async def skip_to_queue_index(self, target_index: int) -> None:
        if not self.queue.skip_to_queue_index(target_index):
            return
        self.reset_failure_state()
        self._sync_head_status()
        await self.play_loop()
        if self.player_track.has_audio_data() and self.player_track.is_paused():
            self.player_track.resume()

    async def select_history(self, action_value: str) -> None:
        if action_value.startswith("pl_rewind:"):
            steps = int(action_value.split(":", 1)[1])
            await self.skip_tracks(-steps)
            return

        if action_value.startswith("hist:"):
            hist_idx = int(action_value.split(":", 1)[1])
            if not self.queue.recall_history_item(hist_idx):
                return
            head = self.queue.get_current_raw()
            if isinstance(head, LazyPlaylist):
                self.status = head.status
                if not head.next_indexes:
                    if head.entries:
                        head.next_indexes.append(0)
                    await head.update_next_indexes()
            await self.play_loop()
            if self.player_track.is_paused():
                self.player_track.resume()

    def maybe_preload_next_track(self, threshold_seconds: float = 15.0) -> bool:
        """
        再生中の曲の残り時間が threshold_seconds 以下になったら次の1曲だけを先読みする。
        再生時間(duration)が不明な場合や単曲ループ中は先読みしない。
        """
        if not self.player_track.has_audio_data() or self.player_track.is_paused():
            return False
        if self.status.loop:
            return False

        current_track = self.player_track.track
        if not current_track or current_track.duration is None or current_track.duration <= 0:
            return False

        speed_val = max(0.1, float(self.player_track.speed.get()))
        remaining_seconds = (current_track.duration - self.player_track.timer) / speed_val
        if remaining_seconds > threshold_seconds:
            return False

        upcoming = self.queue.get_next_items(2)
        if len(upcoming) < 2:
            return False

        next_track = upcoming[1]
        if not isinstance(next_track, Track) or next_track is current_track:
            return False
        if next_track.is_stream_ready() or next_track.is_loading() or next_track.rate_limited:
            return False

        _log.info(f"{self.guild_name} : Preloading next track '{next_track.title}' (remaining={remaining_seconds:.1f}s)")
        asyncio.create_task(ensure_track_playable(next_track, on_status=self.on_status_report))
        return True

    async def seek_or_skip(self, skip_input: str | None) -> None:
        if not skip_input:
            await self.skip_tracks(1)
            return

        try:
            sec = int(skip_input)
        except ValueError:
            s_lower = skip_input.lower().strip()
            if res := re_skip.match(s_lower):
                val = int(res.group(1))
                unit = res.group(3)
                multipliers = {'h': 3600, 'm': 60, 's': 1}
                sec = val * multipliers[unit]
            elif res := re_skip_set_h.match(s_lower):
                h, m, s = int(res.group(1)), int(res.group(2)), int(res.group(3))
                sec = (h * 3600 + m * 60 + s) - int(self.player_track.timer)
            elif res := re_skip_set_m.match(s_lower):
                m, s = int(res.group(1)), int(res.group(2))
                sec = (m * 60 + s) - int(self.player_track.timer)
            else:
                return

        await self.player_track.seek_by_seconds(sec)
