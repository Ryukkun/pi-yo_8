import logging
import re
import unicodedata
from typing import Any

_log = logging.getLogger(__name__)

_NON_VIDEO_YT_URL_PATTERNS = (
    "youtube.com/channel/",
    "youtube.com/@",
    "youtube.com/c/",
    "youtube.com/user/",
    "youtube.com/playlist",
)

_PENALTY_RULES: tuple[tuple[re.Pattern[str], float], ...] = (
    # カラオケ・オフボーカル系
    (
        re.compile(
            r"\b(?:karaoke|off\s*vocal|instrumental|inst\.?)\b|カラオケ|オフボーカル|インスト"
        ),
        -45.0,
    ),
    # 加工・耐久・ショート系
    (
        re.compile(
            r"\b(?:nightcore|slowed|reverb|sped\s*up|8d\s*audio|medley|shorts?)\b"
            r"|1時間|耐久|メドレー|切り抜き"
        ),
        -45.0,
    ),
    # カバー・演奏・リミックス系
    (
        re.compile(
            r"\b(?:cover|covers|covered|piano|acoustic|remix|mashup)\b"
            r"|歌ってみた|弾いてみた|ピアノ|アレンジ|マッシュアップ"
        ),
        -35.0,
    ),
    # ライブ・短縮・リアクション系
    (
        re.compile(
            r"\b(?:live|reaction|short\s*ver\.?|tv\s*size)\b|ライブ|反応|弾き語り|tvサイズ"
        ),
        -20.0,
    ),
)

_TOKEN_SPLIT_RE = re.compile(r"[\s\-_/\\|()\[\]{}【】「」『』.,!?&+:;\"']+")


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower().strip()


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_SPLIT_RE.split(_normalize(text)) if len(tok) >= 2}


def _split_artists(artist: str | None) -> list[str]:
    if not artist:
        return []
    parts = re.split(r"[,&/×・]|\bfeat\.?\b|\bft\.?\b", _normalize(artist))
    return [p.strip() for p in parts if p.strip()]


def _extract_candidate_url(candidate: dict[str, Any]) -> str | None:
    url = candidate.get("webpage_url") or candidate.get("original_url") or candidate.get("url")
    return str(url) if url else None


def _is_playable_candidate(candidate: dict[str, Any]) -> bool:
    ie_key = str(candidate.get("ie_key") or candidate.get("extractor_key") or "").lower()
    if ie_key == "youtubetab":
        return False

    entry_url = _extract_candidate_url(candidate) or ""
    return bool(entry_url) and not any(pattern in entry_url for pattern in _NON_VIDEO_YT_URL_PATTERNS)


def _score_duration(candidate_duration: Any, target_duration: float | None) -> float:
    if target_duration is None or not isinstance(candidate_duration, (int, float)):
        return 0.0

    cand_sec = float(candidate_duration)
    diff = abs(cand_sec - target_duration)
    score = 0.0
    if diff <= 3.0:
        score += 50.0
    elif diff <= 8.0:
        score += 35.0
    elif diff <= 15.0:
        score += 15.0
    elif diff <= 30.0:
        score += 0.0
    elif diff <= 60.0:
        score -= 25.0
    else:
        score -= 60.0

    if cand_sec < 30.0 and target_duration >= 60.0:
        score -= 30.0
    return score


def _score_channel(candidate: dict[str, Any], artists: list[str]) -> float:
    raw_channel = candidate.get("channel") or candidate.get("uploader") or ""
    channel = _normalize(str(raw_channel))
    if not channel:
        return 0.0

    is_topic = channel.endswith("- topic")
    artist_matched = any(a in channel for a in artists)

    score = 0.0
    if is_topic and artist_matched:
        score += 40.0
    elif is_topic:
        score += 20.0
    elif artist_matched:
        score += 25.0

    if "vevo" in channel or "official" in channel:
        score += 10.0
    return score


def _score_title_and_keywords(
    candidate_title: str,
    candidate_channel: str,
    target_title: str,
    artists: list[str],
) -> float:
    norm_cand = _normalize(candidate_title)
    norm_target = _normalize(target_title)
    if not norm_cand or not norm_target:
        return 0.0

    score = 0.0
    if norm_target in norm_cand:
        score += 25.0
    else:
        target_tokens = _tokenize(target_title)
        cand_tokens = _tokenize(candidate_title)
        if target_tokens:
            ratio = len(target_tokens & cand_tokens) / len(target_tokens)
            if ratio >= 0.5:
                score += 15.0 * ratio
            else:
                score -= 20.0

    norm_channel = _normalize(candidate_channel)
    if artists and any(a in norm_cand or a in norm_channel for a in artists):
        score += 15.0

    for pattern, penalty in _PENALTY_RULES:
        if pattern.search(norm_cand) and not pattern.search(norm_target):
            score += penalty

    return score


def score_youtube_candidate(
    candidate: dict[str, Any],
    *,
    target_title: str,
    target_artist: str | None = None,
    target_duration: float | None = None,
    rank_index: int = 0,
) -> float:
    """外部トラックに対する YouTube 検索候補の適合度スコアを算出する"""
    artists = _split_artists(target_artist)
    cand_title = str(candidate.get("title") or "")
    cand_channel = str(candidate.get("channel") or candidate.get("uploader") or "")

    score = _score_duration(candidate.get("duration"), target_duration)
    score += _score_channel(candidate, artists)
    score += _score_title_and_keywords(cand_title, cand_channel, target_title, artists)
    score -= rank_index * 2.0
    return score


def select_best_youtube_candidate(
    candidates: list[dict[str, Any]],
    *,
    target_title: str,
    target_artist: str | None = None,
    target_duration: float | None = None,
) -> tuple[dict[str, Any], float] | None:
    """再生可能な候補リストから最もスコアの高い YouTube 候補とスコアを返す"""
    best_candidate: dict[str, Any] | None = None
    best_score = float("-inf")

    for idx, candidate in enumerate(candidates):
        if not _is_playable_candidate(candidate):
            continue

        candidate_url = _extract_candidate_url(candidate)
        score = score_youtube_candidate(
            candidate,
            target_title=target_title,
            target_artist=target_artist,
            target_duration=target_duration,
            rank_index=idx,
        )
        _log.info(
            f"YouTube candidate for '{target_title}' #{idx + 1}: "
            f"score={score:.1f}, title='{candidate.get('title')}', url={candidate_url}"
        )
        if score > best_score:
            best_score = score
            best_candidate = candidate

    if best_candidate is None:
        return None
    return best_candidate, best_score
