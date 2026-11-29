import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pi_yo_8.core.track import StreamInfo, Track
from pi_yo_8.services.player_service import PlayerService
from pi_yo_8.sources.lazy_playlist import LazyPlaylist


@pytest.mark.asyncio
async def test_seek_or_skip_parsing():
    mock_audio = MagicMock()
    mock_audio.timer = 30.0
    mock_audio.seek_by_seconds = AsyncMock()

    service = PlayerService("TestGuild", mock_audio)

    # Relative seconds: "10"
    await service.seek_or_skip("10")
    mock_audio.seek_by_seconds.assert_called_with(10)

    # Relative unit: "5m" -> 300s
    await service.seek_or_skip("5m")
    mock_audio.seek_by_seconds.assert_called_with(300)

    # Relative negative unit: "-30s" -> -30s
    await service.seek_or_skip("-30s")
    mock_audio.seek_by_seconds.assert_called_with(-30)

    # Absolute time: "1:00" -> 60s total, timer is 30s -> seek 30s
    await service.seek_or_skip("1:00")
    mock_audio.seek_by_seconds.assert_called_with(30)

    # Absolute time: "1:00:00" -> 3600s total, timer is 30s -> seek 3570s
    await service.seek_or_skip("1:00:00")
    mock_audio.seek_by_seconds.assert_called_with(3570)


@pytest.mark.asyncio
async def test_lazy_playlist_does_not_preload_immediately():
    async def empty_gen():
        if False:
            yield {}

    first_entry = {
        "id": "vid1",
        "title": "Song 1",
        "url": "https://www.youtube.com/watch?v=vid1",
        "duration": 180,
        "playlist_title": "PL",
        "playlist_webpage_url": "https://www.youtube.com/playlist?list=PL1",
    }
    with patch("pi_yo_8.sources.lazy_playlist.ensure_track_playable", AsyncMock()) as preload_mock:
        pl = LazyPlaylist(first_entry, empty_gen())
        await pl.decompress_task
        pl.entries.append(Track(id="vid2", title="Song 2", web_url="https://www.youtube.com/watch?v=vid2"))
        await pl.update_next_indexes()
        await asyncio.sleep(0)

    preload_mock.assert_not_called()


@pytest.mark.asyncio
async def test_maybe_preload_next_track_timing_and_conditions():
    current_track = Track(
        id="vid1",
        title="Current",
        web_url="https://www.youtube.com/watch?v=vid1",
        duration=180.0,
        stream_info=StreamInfo(url="https://example.com/1"),
    )
    next_track = Track(id="vid2", title="Next", web_url="https://www.youtube.com/watch?v=vid2")

    mock_audio = MagicMock()
    mock_audio.has_audio_data.return_value = True
    mock_audio.is_paused.return_value = False
    mock_audio.track = current_track
    mock_audio.timer = 100.0
    mock_audio.speed.get.return_value = 1.0

    service = PlayerService("TestGuild", mock_audio)
    service.queue.play_queue.extend([current_track, next_track])

    with patch("pi_yo_8.services.player_service.ensure_track_playable", AsyncMock(return_value=True)) as preload_mock:
        # 残り80秒 -> 先読みしない
        assert service.maybe_preload_next_track(threshold_seconds=15.0) is False
        await asyncio.sleep(0)
        preload_mock.assert_not_called()

        # duration不明 -> 先読みしない
        current_track.duration = None
        mock_audio.timer = 170.0
        assert service.maybe_preload_next_track(threshold_seconds=15.0) is False

        # 単曲ループON -> 先読みしない
        current_track.duration = 180.0
        service.status.set(loop=True)
        assert service.maybe_preload_next_track(threshold_seconds=15.0) is False
        service.status.set(loop=False)

        # レート制限フラグが立っている次曲は再試行しない
        next_track.rate_limited = True
        mock_audio.timer = 170.0
        mock_audio.speed.get.return_value = 1.0
        assert service.maybe_preload_next_track(threshold_seconds=15.0) is False
        next_track.rate_limited = False

        # 2倍速で残り25秒(実時間12.5秒 <= 15秒) -> 次の1曲を先読みする
        mock_audio.timer = 155.0
        mock_audio.speed.get.return_value = 2.0
        assert service.maybe_preload_next_track(threshold_seconds=15.0) is True
        await asyncio.sleep(0)
        preload_mock.assert_awaited_once_with(next_track, on_status=service.on_status_report)
