"""Representacao de uma faixa e extracao de metadados via yt-dlp."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

import discord
import yt_dlp

from .filters import AudioFilter, ffmpeg_options

# Opcoes do yt-dlp: pega so o melhor audio, sem baixar o arquivo (streaming).
_YTDL_OPTS: dict = {
    # Tolerante: prioriza audio puro, mas aceita qualquer melhor formato
    # disponivel (o FFmpeg extrai so o audio).
    "format": "bestaudio/bestaudio*/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "default_search": "ytsearch",
    "skip_download": True,
}

def _extract_info(query: str) -> dict | None:
    # Uma instancia por consulta: recarrega cookies renovados e evita compartilhar
    # estado mutavel entre buscas de servidores diferentes.
    opts = dict(_YTDL_OPTS)
    extractor_args: dict = {}
    client = os.getenv("YTDL_PLAYER_CLIENT", "").strip()
    if client:
        extractor_args["youtube"] = {"player_client": [client]}
    # PO Token automatico: o plugin bgutil-ytdlp-pot-provider (pip) busca os
    # tokens neste servidor HTTP (container bgutil-provider). Sem cookie manual.
    pot_url = os.getenv("YTDL_POT_PROVIDER_URL", "").strip()
    if pot_url:
        extractor_args["youtubepot-bgutilhttp"] = {"base_url": [pot_url]}
    if extractor_args:
        opts["extractor_args"] = extractor_args
    configured_path = os.getenv("YTDL_COOKIES_FILE", "").strip()
    cookie_path = configured_path or "data/cookies.txt"
    if configured_path and not os.path.isfile(cookie_path):
        raise TrackResolveError(
            "O arquivo de cookies configurado não foi encontrado. "
            "O administrador precisa conferir YTDL_COOKIES_FILE e o volume do Docker."
        )
    with yt_dlp.YoutubeDL(opts) as ytdl:
        if os.path.isfile(cookie_path):
            try:
                # Carrega sem cookiefile nos params: nao grava de volta no arquivo,
                # permitindo mounts somente leitura e consultas concorrentes.
                ytdl.cookiejar.load(cookie_path, ignore_discard=True, ignore_expires=True)
            except Exception as exc:
                raise TrackResolveError(
                    "Não consegui ler os cookies do YouTube. O administrador precisa "
                    "conferir as permissões e exportar novamente no formato Netscape."
                ) from exc
        return ytdl.extract_info(query, download=False)


@dataclass
class Track:
    title: str
    url: str  # URL de streaming (audio)
    webpage_url: str  # link "humano" (ex: pagina do YouTube)
    duration: int  # segundos
    thumbnail: str | None
    requester_id: int

    @property
    def duration_str(self) -> str:
        if not self.duration:
            return "ao vivo"
        minutes, seconds = divmod(self.duration, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}:{minutes:02d}:{seconds:02d}"
        return f"{minutes}:{seconds:02d}"


class TrackResolveError(Exception):
    """Erro ao resolver uma busca/URL em uma faixa tocavel."""


async def resolve_query(query: str, requester_id: int) -> Track:
    """Resolve uma busca textual ou URL em um Track pronto para tocar."""
    loop = asyncio.get_running_loop()
    try:
        data = await loop.run_in_executor(
            None, _extract_info, query
        )
    except TrackResolveError:
        raise
    except Exception as exc:  # noqa: BLE001 - yt-dlp lanca varios tipos
        if "sign in to confirm" in str(exc).lower() and "bot" in str(exc).lower():
            raise TrackResolveError(
                "O YouTube bloqueou o acesso do bot e está exigindo autenticação. "
                "O administrador precisa conferir o provedor de PO Token "
                "(YTDL_POT_PROVIDER_URL) ou, se o IP estiver marcado, configurar "
                "cookies em YTDL_COOKIES_FILE (veja DEPLOY.md)."
            ) from exc
        raise TrackResolveError(str(exc)) from exc

    if data is None:
        raise TrackResolveError("Nenhum resultado encontrado.")

    # Buscas retornam uma lista em "entries".
    if "entries" in data:
        entries = [e for e in data["entries"] if e]
        if not entries:
            raise TrackResolveError("Nenhum resultado encontrado.")
        data = entries[0]

    stream_url = data.get("url")
    if not stream_url:
        raise TrackResolveError("Nao foi possivel obter o audio dessa faixa.")

    return Track(
        title=data.get("title", "Desconhecido"),
        url=stream_url,
        webpage_url=data.get("webpage_url", query),
        duration=int(data.get("duration") or 0),
        thumbnail=data.get("thumbnail"),
        requester_id=requester_id,
    )


def make_audio_source(
    track: Track,
    volume: float = 0.5,
    audio_filter: AudioFilter = AudioFilter.NONE,
) -> discord.AudioSource:
    """Cria a fonte de audio FFmpeg para um Track, com filtro opcional."""
    source = discord.FFmpegPCMAudio(track.url, **ffmpeg_options(audio_filter))
    return discord.PCMVolumeTransformer(source, volume=volume)
