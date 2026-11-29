import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pi_yo_8.core.snapshot import PlaybackSnapshot
from pi_yo_8.core.track import StreamInfo, Track
from pi_yo_8.engine.mixer import MultiTrackVoiceClient
from pi_yo_8.gui.controller import EmbedController
from pi_yo_8.services.player_service import PlayerService
from pi_yo_8.sources.lazy_playlist import LazyPlaylist
from pi_yo_8.sources.resolver import TrackResolver
from pi_yo_8.sources.status import StatusManager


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


@pytest.mark.asyncio
async def test_consecutive_quick_ends_stop_playback_and_resume_with_play_button():
    tracks = [
        Track(
            id=f"v{i}",
            title=f"Song {i}",
            web_url=f"https://www.youtube.com/watch?v=v{i}",
            stream_info=StreamInfo(url=f"https://example.com/{i}"),
        )
        for i in range(4)
    ]

    mock_audio = MagicMock()
    mock_audio.has_audio_data.return_value = False
    mock_audio.play = AsyncMock()
    on_track_change = MagicMock()

    service = PlayerService("TestGuild", mock_audio, on_track_change=on_track_change)
    service.queue.play_queue.extend(tracks)

    with patch("pi_yo_8.services.player_service.ensure_track_playable", AsyncMock(return_value=True)):
        # 1回目・2回目の即終了 -> 次曲へ進む
        service.last_played_url = tracks[0].stream_info.url  # type: ignore[union-attr]
        await service.play_loop(played_url=service.last_played_url, played_at=time.time() - 0.1)
        assert service.queue.get_current_raw() is tracks[1]
        assert service.stop_reason is None

        service.last_played_url = tracks[1].stream_info.url  # type: ignore[union-attr]
        await service.play_loop(played_url=service.last_played_url, played_at=time.time() - 0.1)
        assert service.queue.get_current_raw() is tracks[2]
        assert service.stop_reason is None

        # 3回目の即終了 -> スキップせず停止し、stop_reasonが設定される
        mock_audio.play.reset_mock()
        mock_audio.pause.reset_mock()
        service.last_played_url = tracks[2].stream_info.url  # type: ignore[union-attr]
        await service.play_loop(played_url=service.last_played_url, played_at=time.time() - 0.1)

        assert service.queue.get_current_raw() is tracks[2]
        assert service.stop_reason is not None
        assert "3回連続" in service.stop_reason
        mock_audio.play.assert_not_called()
        mock_audio.pause.assert_called_once()

        # ▶ ボタン（resume_or_play）で停止理由をクリアして現在位置から再開
        await service.resume_or_play()
        assert service.stop_reason is None
        assert service._consecutive_quick_ends == 0
        mock_audio.play.assert_awaited_once()
        assert mock_audio.play.await_args.args[0] is tracks[2]


@pytest.mark.asyncio
async def test_consecutive_quick_ends_stops_even_in_single_track_loop():
    track = Track(
        id="v1",
        title="Loop Song",
        web_url="https://www.youtube.com/watch?v=v1",
        stream_info=StreamInfo(url="https://example.com/1"),
    )
    mock_audio = MagicMock()
    mock_audio.play = AsyncMock()

    service = PlayerService("TestGuild", mock_audio)
    service.status.set(loop=True)
    service.queue.play_queue.append(track)

    with patch("pi_yo_8.services.player_service.ensure_track_playable", AsyncMock(return_value=True)):
        for _ in range(3):
            await service.play_loop(played_url=track.stream_info.url, played_at=time.time() - 0.1)  # type: ignore[union-attr]

    assert service.stop_reason is not None
    assert mock_audio.play.await_count == 2
    mock_audio.pause.assert_called_once()


def test_render_embeds_includes_stop_reason():
    session = MagicMock()
    controller = EmbedController(session)
    snap = PlaybackSnapshot(stop_reason="再生が3回連続で失敗したため停止しました。")

    embeds = controller.render_embeds_from_snapshot(snap)
    assert len(embeds) == 2
    assert embeds[0].title == "ログ"
    assert embeds[0].description is not None
    assert "再生停止" in embeds[0].description
    assert "3回連続で失敗" in embeds[0].description


@pytest.mark.asyncio
async def test_enqueue_search_playlist_does_not_loop():
    mock_audio = MagicMock()
    mock_audio.has_audio_data.return_value = False

    async def empty_gen():
        if False:
            yield {}

    first_entry = {
        "id": "vid1",
        "title": "Song 1",
        "url": "https://www.youtube.com/watch?v=vid1",
        "duration": 180,
        "playlist_title": "iyowa",
        "playlist_webpage_url": "ytsearch30:iyowa",
    }
    pl = LazyPlaylist(first_entry, empty_gen())
    await pl.decompress_task

    service = PlayerService("TestGuild", mock_audio)
    service.play_loop = AsyncMock()

    with patch.object(TrackResolver, "resolve", AsyncMock(return_value=(pl, None))):
        await service.enqueue("iyowa")

    assert pl.status.loop_pl is False
    assert service.status is pl.status
    assert service.status.loop_pl is False


@pytest.mark.asyncio
async def test_resolver_skips_channel_entry_at_head():
    async def fake_gen():
        yield {
            "_type": "url",
            "ie_key": "YoutubeTab",
            "url": "https://www.youtube.com/channel/UCLz6MG2kx_0xeaW0LowYnMQ",
            "title": "いよわ/ iyowa",
            "channel": "いよわ/ iyowa",
            "playlist": "iyowa",
            "playlist_title": "iyowa",
            "playlist_webpage_url": "ytsearch30:iyowa",
        }
        yield {
            "_type": "url",
            "ie_key": "Youtube",
            "id": "OVwCr2MESfo",
            "url": "https://www.youtube.com/watch?v=OVwCr2MESfo",
            "title": "IMAWANOKIWA",
            "duration": 256,
            "playlist": "iyowa",
            "playlist_title": "iyowa",
            "playlist_webpage_url": "ytsearch30:iyowa",
        }

    mock_extractor = MagicMock()
    mock_extractor.extract_raw_info.return_value = (fake_gen(), StatusManager(""))

    with patch("pi_yo_8.sources.resolver.YTDLPManager.get_extractor", return_value=mock_extractor):
        result, _ = await TrackResolver.resolve("iyowa")

    assert isinstance(result, LazyPlaylist)
    await result.decompress_task
    assert len(result.entries) == 1
    assert result.entries[0].title == "IMAWANOKIWA"


def test_mixer_no_opus_silence_before_speaking():
    loop = asyncio.new_event_loop()
    try:
        guild = MagicMock()
        guild.name = "TestGuild"
        vc = MagicMock()
        client = MultiTrackVoiceClient(guild, vc, loop)

        track = MagicMock()
        read_calls = 0

        def fake_read_bytes() -> None:
            nonlocal read_calls
            read_calls += 1

        track.read_bytes.side_effect = fake_read_bytes
        track.is_paused.side_effect = lambda: read_calls >= 2
        client.tracks.append(track)

        client._run_loop()
        vc.send_audio_packet.assert_not_called()
    finally:
        loop.close()


@pytest.mark.asyncio
async def test_select_history_finished_playlist_restarts_from_head():
    mock_audio = MagicMock()
    mock_audio.is_paused.return_value = False

    async def empty_gen():
        if False:
            yield {}

    first_entry = {
        "id": "vid1",
        "title": "Song 1",
        "url": "https://www.youtube.com/watch?v=vid1",
        "duration": 180,
        "playlist_title": "iyowa",
        "playlist_webpage_url": "ytsearch30:iyowa",
    }
    pl = LazyPlaylist(first_entry, empty_gen())
    await pl.decompress_task
    # 最後まで再生済みの状態にする
    assert await pl.next(1) == 1
    assert list(pl.next_indexes) == []

    service = PlayerService("TestGuild", mock_audio)
    service.queue.play_history.append(pl)
    service.play_loop = AsyncMock()

    await service.select_history("hist:0")

    assert service.queue.get_current_raw() is pl
    assert list(pl.next_indexes) == [0]
    assert service.status is pl.status
