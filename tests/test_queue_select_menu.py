from unittest.mock import MagicMock

import pytest

from pi_yo_8.core.playlist import Playlist
from pi_yo_8.core.queue import PlayQueue
from pi_yo_8.core.track import Track
from pi_yo_8.gui.view import QueueSelectMenu


@pytest.mark.asyncio
@pytest.mark.parametrize(("remaining", "queued"), [(23, "ABC"), (24, "AB"), (24, "ABC"), (25, "ABC")])
async def test_queue_menu_keeps_the_first_two_queued_tracks_at_the_limit(remaining: int, queued: str):
    playlist = Playlist("Current", "http://pl")
    playlist.entries = [Track(str(i), f"Track {i}", f"http://{i}") for i in range(remaining)]
    await playlist.update_next_indexes()
    queue = PlayQueue()
    queue.play_queue.append(playlist)
    queue.play_queue.extend(Track(name, name, f"http://{name}") for name in queued)

    options = QueueSelectMenu(MagicMock(), queue).options

    assert [opt.value for opt in options] == [str(i) for i in range(23)] + ["q:1", "q:2"]
    assert options[-2].label.endswith("A")
    assert options[-1].label.endswith("B")


@pytest.mark.asyncio
async def test_queue_menu_does_not_repeat_a_visible_track_before_a_playlist():
    queue = PlayQueue()
    queue.play_queue.extend(
        [
            Track("current", "Current", "http://current"),
            Track("next", "Next", "http://next"),
            Playlist("Later", "http://later"),
        ]
    )

    options = QueueSelectMenu(MagicMock(), queue).options

    assert [opt.value for opt in options] == ["0", "1", "q:2"]
