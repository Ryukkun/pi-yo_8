from pi_yo_8.sources.matcher import score_youtube_candidate, select_best_youtube_candidate


def test_select_prefers_topic_and_matching_duration_over_cover():
    candidates = [
        {
            "id": "cover1",
            "title": "きゅうくらりん / 歌ってみた (cover)",
            "url": "https://www.youtube.com/watch?v=cover1",
            "channel": "歌い手チャンネル",
            "duration": 218,
        },
        {
            "id": "topic1",
            "title": "きゅうくらりん",
            "url": "https://www.youtube.com/watch?v=topic1",
            "channel": "いよわ - Topic",
            "duration": 217,
        },
    ]

    selected = select_best_youtube_candidate(
        candidates,
        target_title="きゅうくらりん",
        target_artist="いよわ",
        target_duration=217.0,
    )
    assert selected is not None
    best, _ = selected
    assert best["id"] == "topic1"


def test_select_avoids_one_hour_loop_and_shorts():
    candidates = [
        {
            "id": "loop1h",
            "title": "熱異常 【1時間耐久】",
            "url": "https://www.youtube.com/watch?v=loop1h",
            "channel": "耐久チャンネル",
            "duration": 3600,
        },
        {
            "id": "short1",
            "title": "熱異常 #shorts",
            "url": "https://www.youtube.com/watch?v=short1",
            "channel": "切り抜き",
            "duration": 15,
        },
        {
            "id": "orig1",
            "title": "熱異常 / いよわ feat.足立レイ",
            "url": "https://www.youtube.com/watch?v=orig1",
            "channel": "いよわ/ iyowa",
            "duration": 242,
        },
    ]

    selected = select_best_youtube_candidate(
        candidates,
        target_title="熱異常",
        target_artist="いよわ",
        target_duration=242.0,
    )
    assert selected is not None
    best, _ = selected
    assert best["id"] == "orig1"


def test_select_skips_channel_tab_entry():
    candidates = [
        {
            "_type": "url",
            "ie_key": "YoutubeTab",
            "url": "https://www.youtube.com/channel/UCLz6MG2kx_0xeaW0LowYnMQ",
            "title": "いよわ/ iyowa",
            "channel": "いよわ/ iyowa",
        },
        {
            "_type": "url",
            "ie_key": "Youtube",
            "id": "vid1",
            "url": "https://www.youtube.com/watch?v=vid1",
            "title": "IMAWANOKIWA / いよわ",
            "duration": 256,
        },
    ]

    selected = select_best_youtube_candidate(
        candidates,
        target_title="IMAWANOKIWA",
        target_artist="いよわ",
        target_duration=256.0,
    )
    assert selected is not None
    best, _ = selected
    assert best["id"] == "vid1"


def test_target_title_with_live_or_remix_is_not_penalized():
    cand_live = {
        "id": "live1",
        "title": "My Song (Live) - Artist",
        "url": "https://www.youtube.com/watch?v=live1",
        "channel": "Artist",
        "duration": 210,
    }
    cand_plain = {
        "id": "plain1",
        "title": "My Song - Artist",
        "url": "https://www.youtube.com/watch?v=plain1",
        "channel": "Artist",
        "duration": 210,
    }

    score_live = score_youtube_candidate(
        cand_live,
        target_title="My Song (Live)",
        target_artist="Artist",
        target_duration=210.0,
    )
    score_plain = score_youtube_candidate(
        cand_plain,
        target_title="My Song (Live)",
        target_artist="Artist",
        target_duration=210.0,
    )
    assert score_live > score_plain


def test_select_handles_missing_duration_and_artist_gracefully():
    candidates = [
        {
            "id": "v1",
            "title": "Some Song",
            "url": "https://www.youtube.com/watch?v=v1",
        },
    ]
    selected = select_best_youtube_candidate(
        candidates,
        target_title="Some Song",
        target_artist=None,
        target_duration=None,
    )
    assert selected is not None
    best, _ = selected
    assert best["id"] == "v1"


def test_multi_artist_matches_individual_artist_channel():
    candidates = [
        {
            "id": "unofficial",
            "title": "Collab Song",
            "url": "https://www.youtube.com/watch?v=unofficial",
            "channel": "Random Reuploader",
            "duration": 200,
        },
        {
            "id": "official",
            "title": "Collab Song",
            "url": "https://www.youtube.com/watch?v=official",
            "channel": "Artist B - Topic",
            "duration": 200,
        },
    ]
    selected = select_best_youtube_candidate(
        candidates,
        target_title="Collab Song",
        target_artist="Artist A, Artist B",
        target_duration=200.0,
    )
    assert selected is not None
    best, _ = selected
    assert best["id"] == "official"
