"""Regressoes de autenticacao do extrator, sem acessar YouTube ou Discord."""

from unittest.mock import MagicMock

import pytest

from melodybot.music import track


@pytest.fixture
def extractor(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("YTDL_COOKIES_FILE", raising=False)
    monkeypatch.delenv("YTDL_PLAYER_CLIENT", raising=False)
    monkeypatch.delenv("YTDL_POT_PROVIDER_URL", raising=False)
    factory = MagicMock()
    monkeypatch.setattr(track.yt_dlp, "YoutubeDL", factory)
    return factory


def test_cookies_added_after_first_query_are_loaded(extractor, tmp_path):
    track._extract_info("first")
    jar = extractor.return_value.__enter__.return_value.cookiejar
    jar.load.assert_not_called()
    (tmp_path / "data").mkdir()
    (tmp_path / "data/cookies.txt").write_text("# Netscape HTTP Cookie File\n")
    track._extract_info("second")
    jar.load.assert_called_once_with(
        "data/cookies.txt", ignore_discard=True, ignore_expires=True
    )
    assert extractor.call_count == 2
    # Sem cookiefile nos params, o yt-dlp nao salva no mount somente leitura.
    assert "cookiefile" not in extractor.call_args.args[0]
    assert "extractor_args" not in extractor.call_args.args[0]


def test_explicit_missing_cookie_file_reports_configuration_error(extractor, monkeypatch):
    monkeypatch.setenv("YTDL_COOKIES_FILE", "missing.txt")
    with pytest.raises(track.TrackResolveError, match="não foi encontrado"):
        track._extract_info("query")
    extractor.assert_not_called()


def test_invalid_cookies_report_actionable_error(extractor, tmp_path, monkeypatch):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("invalid")
    monkeypatch.setenv("YTDL_COOKIES_FILE", str(cookies))
    ytdl = extractor.return_value.__enter__.return_value
    ytdl.cookiejar.load.side_effect = ValueError("invalid cookies")
    with pytest.raises(track.TrackResolveError, match="formato Netscape"):
        track._extract_info("query")
    ytdl.extract_info.assert_not_called()


async def test_antibot_error_explains_authentication(extractor):
    ytdl = extractor.return_value.__enter__.return_value
    ytdl.extract_info.side_effect = RuntimeError(
        "ERROR: [youtube] fRnmaJSZlr4: Sign in to confirm you’re not a bot."
    )
    with pytest.raises(track.TrackResolveError, match="YTDL_COOKIES_FILE"):
        await track.resolve_query("https://www.youtube.com/watch?v=fRnmaJSZlr4", 1)


async def test_successful_search_still_returns_track(extractor):
    ytdl = extractor.return_value.__enter__.return_value
    ytdl.extract_info.return_value = {
        "entries": [{"title": "Musica", "url": "https://audio.example", "duration": 60}]
    }
    result = await track.resolve_query("Musica", 123)
    assert result.title == "Musica"
    assert result.url == "https://audio.example"
    assert result.requester_id == 123


async def test_pot_provider_url_is_passed_to_ytdlp(extractor, monkeypatch):
    monkeypatch.setenv("YTDL_POT_PROVIDER_URL", "http://bgutil-provider:4416")
    ytdl = extractor.return_value.__enter__.return_value
    ytdl.extract_info.return_value = {"title": "M", "url": "https://a.example"}
    await track.resolve_query("Musica", 1)
    args = extractor.call_args.args[0]["extractor_args"]
    assert args["youtubepot-bgutilhttp"] == {"base_url": ["http://bgutil-provider:4416"]}


async def test_no_extractor_args_without_pot_provider_or_client(extractor):
    ytdl = extractor.return_value.__enter__.return_value
    ytdl.extract_info.return_value = {"title": "M", "url": "https://a.example"}
    await track.resolve_query("Musica", 1)
    assert "extractor_args" not in extractor.call_args.args[0]
