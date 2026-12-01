"""Representacao de uma faixa e extracao de metadados via yt-dlp."""

from __future__ import annotations

import asyncio
import fcntl
import logging
import multiprocessing
import os
import time
from concurrent.futures import Executor, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from urllib.parse import parse_qs, urlparse

import discord
import yt_dlp

from .filters import AudioFilter, ffmpeg_options

log = logging.getLogger("melodybot.music.track")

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
                # Carrega sem cookiefile nos params: a gravacao de volta e feita
                # por _persist_cookies, atomica e serializada entre consultas.
                ytdl.cookiejar.load(cookie_path, ignore_discard=True, ignore_expires=True)
            except Exception as exc:
                raise TrackResolveError(
                    "Não consegui ler os cookies do YouTube. O administrador precisa "
                    "conferir as permissões e exportar novamente no formato Netscape."
                ) from exc
            info = ytdl.extract_info(query, download=False)
            _persist_cookies(ytdl, cookie_path)
            return info
        return ytdl.extract_info(query, download=False)


def _persist_cookies(ytdl: yt_dlp.YoutubeDL, cookie_path: str) -> None:
    """Grava de volta os cookies renovados pelo YouTube durante a consulta.

    Mantem a sessao viva no servidor sem reenviar o arquivo. Desligue com
    YTDL_COOKIES_PERSIST=0 (ex.: mount somente leitura). Escrita atomica.
    """
    if os.getenv("YTDL_COOKIES_PERSIST", "1").strip() in ("0", "false", "no"):
        return
    directory = os.path.dirname(os.path.abspath(cookie_path))
    if not os.access(cookie_path, os.W_OK) or not os.access(directory, os.W_OK):
        return
    tmp_path = f"{cookie_path}.tmp"
    # Lock de arquivo: vale entre os processos de extracao.
    with open(f"{cookie_path}.lock", "a") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        try:
            original = os.stat(cookie_path)
            ytdl.cookiejar.save(tmp_path, ignore_discard=True, ignore_expires=True)
            os.chmod(tmp_path, 0o600)
            try:
                os.chown(tmp_path, original.st_uid, original.st_gid)
            except PermissionError:
                pass
            os.replace(tmp_path, cookie_path)
        except Exception:  # noqa: BLE001 - nao derruba a consulta por isso
            log.warning("Nao consegui salvar os cookies renovados", exc_info=True)
            if os.path.exists(tmp_path):
                os.remove(tmp_path)


# Video curto e estavel usado so para manter a sessao do YouTube ativa.
_KEEPALIVE_QUERY = "https://www.youtube.com/watch?v=jNQXAC9IVRw"


async def cookies_keepalive() -> None:
    """Consulta periodica que renova os cookies e avisa no log se expiraram.

    Intervalo em YTDL_COOKIES_KEEPALIVE_HOURS (padrao 6; 0 desliga). So roda
    quando ha arquivo de cookies.
    """
    try:
        hours = float(os.getenv("YTDL_COOKIES_KEEPALIVE_HOURS", "6"))
    except ValueError:
        hours = 6.0
    if hours <= 0:
        return
    loop = asyncio.get_running_loop()
    while True:
        cookie_path = os.getenv("YTDL_COOKIES_FILE", "").strip() or "data/cookies.txt"
        if os.path.isfile(cookie_path):
            try:
                await _run_extraction(loop, _KEEPALIVE_QUERY)
                log.info("Keep-alive dos cookies do YouTube ok")
            except Exception as exc:  # noqa: BLE001
                log.error(
                    "Keep-alive dos cookies do YouTube falhou; renove os cookies "
                    "(workflow update-cookies): %s",
                    str(exc)[:200],
                )
        await asyncio.sleep(hours * 3600)


@dataclass
class Track:
    title: str
    url: str  # URL de streaming (audio)
    webpage_url: str  # link "humano" (ex: pagina do YouTube)
    duration: int  # segundos
    thumbnail: str | None
    requester_id: int
    # Codec do audio (ex.: "opus"); permite repassar sem recodificar.
    acodec: str | None = None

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


# --- Extracao fora do processo do bot ---
# O yt-dlp e pesado em CPU (Python + Deno). Rodando em outro processo, com
# prioridade baixa, ele nao disputa o GIL com a thread que envia o audio ao
# Discord (causa de voz picotando enquanto alguem adiciona musica).

_executor: ProcessPoolExecutor | None = None


def _worker_init() -> None:
    try:
        os.nice(int(os.getenv("YTDL_WORKER_NICE", "10")))
    except (OSError, ValueError):
        pass


def _noop() -> None:
    return None


def _get_executor() -> Executor | None:
    """Pool de processos de extracao; None usa threads (YTDL_PROCESS_POOL=0)."""
    global _executor
    if os.getenv("YTDL_PROCESS_POOL", "1").strip() in ("0", "false", "no"):
        return None
    if _executor is None:
        try:
            workers = max(1, int(os.getenv("YTDL_WORKERS", "1")))
        except ValueError:
            workers = 1
        # 1 worker por padrao: cada extracao sobe um Deno (~300 MB de RAM).
        _executor = ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_worker_init,
        )
    return _executor


def warmup() -> None:
    """Sobe o processo de extracao antes do primeiro /play."""
    executor = _get_executor()
    if executor is not None:
        executor.submit(_noop)


def shutdown() -> None:
    global _executor
    if _executor is not None:
        _executor.shutdown(wait=False, cancel_futures=True)
        _executor = None


def _extract_trimmed(query: str) -> dict:
    """Extrai e devolve so os campos usados (leve para trafegar entre processos)."""
    try:
        data = _extract_info(query)
    except TrackResolveError:
        raise
    except Exception as exc:  # noqa: BLE001 - excecoes do yt-dlp nem sempre serializam
        raise RuntimeError(str(exc)) from None
    if data is None:
        raise TrackResolveError("Nenhum resultado encontrado.")
    if "entries" in data:
        entries = [e for e in data["entries"] if e]
        if not entries:
            raise TrackResolveError("Nenhum resultado encontrado.")
        data = entries[0]
    return {
        "title": data.get("title", "Desconhecido"),
        "url": data.get("url"),
        "webpage_url": data.get("webpage_url"),
        "duration": int(data.get("duration") or 0),
        "thumbnail": data.get("thumbnail"),
        "acodec": data.get("acodec"),
    }


async def _run_extraction(loop: asyncio.AbstractEventLoop, query: str) -> dict:
    global _executor
    try:
        return await loop.run_in_executor(_get_executor(), _extract_trimmed, query)
    except BrokenProcessPool:
        # Worker morreu (ex.: falta de memoria): recria o pool e tenta uma vez.
        log.warning("Processo de extracao caiu; recriando")
        _executor = None
        return await loop.run_in_executor(_get_executor(), _extract_trimmed, query)


# --- Cache de buscas ---
# A URL de audio do YouTube vale por horas (parametro expire); repetir uma
# busca recente fica instantaneo.
_CACHE: dict[str, tuple[float, dict]] = {}
_CACHE_MAX = 200
_CACHE_MAX_TTL = 3 * 3600
_CACHE_MARGIN = 15 * 60


def _cache_ttl(url: str) -> float:
    try:
        expire = float(parse_qs(urlparse(url).query)["expire"][0])
    except (KeyError, IndexError, ValueError):
        return 30 * 60
    return min(expire - time.time() - _CACHE_MARGIN, _CACHE_MAX_TTL)


def _cache_get(key: str) -> dict | None:
    item = _CACHE.get(key)
    if item is None:
        return None
    expires_at, data = item
    if expires_at <= time.time():
        _CACHE.pop(key, None)
        return None
    return data


def _cache_put(key: str, data: dict) -> None:
    ttl = _cache_ttl(data["url"])
    if ttl <= 0:
        return
    if key not in _CACHE and len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (time.time() + ttl, data)


def clear_cache() -> None:
    _CACHE.clear()


def _cache_key(query: str) -> str:
    return " ".join(query.lower().split())


async def resolve_query(query: str, requester_id: int) -> Track:
    """Resolve uma busca textual ou URL em um Track pronto para tocar."""
    key = _cache_key(query)
    data = _cache_get(key)
    if data is None:
        data = await _resolve_uncached(query)
        _cache_put(key, data)
        if data.get("webpage_url"):
            _cache_put(_cache_key(data["webpage_url"]), data)
    return Track(
        title=data["title"],
        url=data["url"],
        webpage_url=data.get("webpage_url") or query,
        duration=data["duration"],
        thumbnail=data.get("thumbnail"),
        requester_id=requester_id,
        acodec=data.get("acodec"),
    )


async def _resolve_uncached(query: str) -> dict:
    loop = asyncio.get_running_loop()
    try:
        data = await _run_extraction(loop, query)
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
    if not data.get("url"):
        raise TrackResolveError("Nao foi possivel obter o audio dessa faixa.")
    return data


def make_audio_source(
    track: Track,
    volume: float = 1.0,
    audio_filter: AudioFilter = AudioFilter.NONE,
    start: float = 0.0,
) -> discord.AudioSource:
    """Cria a fonte de audio FFmpeg para um Track, com filtro opcional.

    Sem filtro, volume 100% e audio ja em Opus (caso comum no YouTube), o
    FFmpeg so repassa os pacotes: sem decodificar nem recodificar, quase sem
    CPU. Com filtro ou outro volume, decodifica para PCM e o volume muda ao
    vivo. ``start`` retoma a faixa a partir de N segundos.
    """
    opts = ffmpeg_options(audio_filter, start=start)
    passthrough = (
        audio_filter == AudioFilter.NONE
        and abs(volume - 1.0) < 1e-6
        and (track.acodec or "").startswith("opus")
    )
    if passthrough:
        return discord.FFmpegOpusAudio(track.url, codec="copy", **opts)
    source = discord.FFmpegPCMAudio(track.url, **opts)
    return discord.PCMVolumeTransformer(source, volume=volume)
