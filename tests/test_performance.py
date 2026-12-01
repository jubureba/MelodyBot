"""Otimizacoes de latencia/CPU: cache de buscas, Opus direto e retomada."""
import time
from unittest.mock import MagicMock

import discord
import pytest

from melodybot.music import player as player_mod
from melodybot.music import track
from melodybot.music.filters import AudioFilter, ffmpeg_options


@pytest.fixture
def extractor(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for var in ("YTDL_COOKIES_FILE", "YTDL_PLAYER_CLIENT", "YTDL_POT_PROVIDER_URL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("YTDL_PROCESS_POOL", "0")
    track.clear_cache()
    factory = MagicMock()
    monkeypatch.setattr(track.yt_dlp, "YoutubeDL", factory)
    yield factory
    track.clear_cache()


def _info(url="https://audio.example/x"):
    return {"entries": [{"title": "Musica", "url": url, "duration": 60, "acodec": "opus"}]}


async def test_repeated_search_uses_cache(extractor):
    ytdl = extractor.return_value.__enter__.return_value
    ytdl.extract_info.return_value = _info()
    first = await track.resolve_query("Musica  Boa", 1)
    second = await track.resolve_query("musica boa", 2)
    assert ytdl.extract_info.call_count == 1
    assert second.url == first.url
    assert second.requester_id == 2
    assert second.acodec == "opus"


async def test_expired_stream_url_is_not_cached(extractor):
    ytdl = extractor.return_value.__enter__.return_value
    expired = int(time.time()) + 60  # menos que a margem de seguranca
    ytdl.extract_info.return_value = _info(f"https://rr1.googlevideo.com/v?expire={expired}")
    await track.resolve_query("Musica", 1)
    await track.resolve_query("Musica", 1)
    assert ytdl.extract_info.call_count == 2


def test_cache_ttl_follows_expire_param():
    expire = int(time.time()) + 6 * 3600
    ttl = track._cache_ttl(f"https://rr1.googlevideo.com/v?expire={expire}")
    assert ttl == track._CACHE_MAX_TTL


def _track(acodec="opus"):
    return track.Track(
        title="t", url="https://a.example", webpage_url="w", duration=10,
        thumbnail=None, requester_id=1, acodec=acodec,
    )


def test_opus_without_filter_is_passed_through(monkeypatch):
    opus = MagicMock()
    monkeypatch.setattr(discord, "FFmpegOpusAudio", opus)
    track.make_audio_source(_track(), volume=1.0)
    assert opus.call_args.kwargs["codec"] == "copy"


@pytest.mark.parametrize(
    ("acodec", "volume", "audio_filter"),
    [("mp4a.40.2", 1.0, AudioFilter.NONE), ("opus", 0.5, AudioFilter.NONE),
     ("opus", 1.0, AudioFilter.BASSBOOST)],
)
def test_reencodes_when_needed(monkeypatch, acodec, volume, audio_filter):
    opus = MagicMock()
    pcm = MagicMock()
    monkeypatch.setattr(discord, "FFmpegOpusAudio", opus)
    monkeypatch.setattr(discord, "FFmpegPCMAudio", pcm)
    monkeypatch.setattr(discord, "PCMVolumeTransformer", MagicMock())
    track.make_audio_source(_track(acodec), volume=volume, audio_filter=audio_filter)
    opus.assert_not_called()
    pcm.assert_called_once()


def test_start_offset_seeks_input():
    assert "-ss 42.50" in ffmpeg_options(AudioFilter.NONE, start=42.5)["before_options"]
    assert "-ss" not in ffmpeg_options(AudioFilter.NONE)["before_options"]


def _player(vc):
    guild = MagicMock()
    guild.voice_client = vc
    return player_mod.GuildPlayer(guild)


def test_filter_change_resumes_from_current_position(monkeypatch):
    vc = MagicMock()
    vc.is_playing.return_value = True
    p = _player(vc)
    p.current = _track()
    p._offset, p._started_at = 30.0, time.monotonic() - 10
    assert p.apply_filter(AudioFilter.BASSBOOST)
    assert p.queue[0].title == "t"
    assert 39.5 < p._resume_at < 41.0
    vc.stop.assert_called_once()


def test_pause_does_not_count_as_played():
    vc = MagicMock()
    vc.is_playing.return_value = True
    vc.is_paused.return_value = True
    p = _player(vc)
    # Tocou 5 s, ficou pausado 20 s e voltou agora.
    p._offset, p._started_at = 0.0, time.monotonic() - 25
    p.pause()
    p._paused_at -= 20
    p.resume()
    assert 4.5 < p.position < 6.0


def test_stop_bumps_generation():
    p = _player(MagicMock())
    before = p.generation
    p.stop()
    assert p.generation == before + 1


def test_process_pool_starts_and_stops(monkeypatch):
    monkeypatch.setenv("YTDL_PROCESS_POOL", "1")
    try:
        executor = track._get_executor()
        assert executor.submit(track._noop).result(timeout=60) is None
    finally:
        track.shutdown()
