"""Provider de IA usando Google Gemini.

O SDK 'google-genai' e importado de forma lazy — nao e dependencia
obrigatoria de quem roda o bot sem IA.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re

from .base import AIProvider

log = logging.getLogger("melodybot.ai.gemini")

_PROMPT = """Voce e um DJ especialista. Monte uma playlist de {count} musicas \
que combinem com este momento/humor:

"{mood}"

{context_block}

Regras:
- Responda SOMENTE com um array JSON de strings, cada uma no formato "Artista - Musica".
- Musicas reais e conhecidas. Variedade de artistas.
- Nada de texto fora do JSON.

Exemplo de resposta: ["Artista A - Musica 1", "Artista B - Musica 2"]"""


# Segundos por tentativa de chamada ao Gemini.
_ATTEMPT_TIMEOUT = 25


class GeminiAIProvider(AIProvider):
    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-3.6-flash") -> None:
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY nao configurado.")

        try:
            from google import genai  # noqa: PLC0415
        except ImportError as exc:
            raise RuntimeError(
                "Pacote 'google-genai' nao instalado. Rode: pip install google-genai"
            ) from exc

        self._client = genai.Client(api_key=api_key)
        self._model = model

    async def suggest_tracks(
        self, mood: str, count: int, context: list[str] | None = None
    ) -> list[str]:
        context_block = ""

        if context:
            recent = ", ".join(context[:15])
            context_block = (
                f"O servidor costuma ouvir: {recent}. "
                "Use isso para acertar o gosto, sem repetir exatamente as mesmas."
            )

        prompt = _PROMPT.format(
            count=count,
            mood=mood,
            context_block=context_block,
        )

        loop = asyncio.get_running_loop()

        # Primeira tentativa imediata.
        # Se o Gemini estiver temporariamente indisponivel,
        # espera progressivamente antes de tentar novamente.
        delays = (0, 2, 5, 10)

        for attempt, delay in enumerate(delays, start=1):
            if delay:
                log.warning(
                    "Gemini indisponivel. Nova tentativa em %ss "
                    "(tentativa %d/%d).",
                    delay,
                    attempt,
                    len(delays),
                )
                await asyncio.sleep(delay)

            try:
                # Teto por tentativa: com o modelo sobrecarregado, a chamada
                # chegava a 2 min antes do 503 e o /vibe ficava "pensando".
                response = await asyncio.wait_for(
                    loop.run_in_executor(
                        None,
                        lambda: self._client.models.generate_content(
                            model=self._model,
                            contents=prompt,
                        ),
                    ),
                    timeout=_ATTEMPT_TIMEOUT,
                )

                text = response.text or ""

                log.info(
                    "Chamada Gemini concluida com sucesso "
                    "(modelo=%s, tentativa=%d/%d).",
                    self._model,
                    attempt,
                    len(delays),
                )

                return self._parse(text, count)

            except Exception as exc:  # noqa: BLE001
                if attempt < len(delays):
                    log.warning(
                        "Falha na chamada Gemini "
                        "(modelo=%s, tentativa=%d/%d): %s",
                        self._model,
                        attempt,
                        len(delays),
                        exc,
                    )
                else:
                    log.warning(
                        "Falha na chamada Gemini após %d tentativas "
                        "(modelo=%s): %s",
                        len(delays),
                        self._model,
                        exc,
                    )

        return []

    @staticmethod
    def _parse(text: str, count: int) -> list[str]:
        # Extrai o primeiro array JSON da resposta.
        match = re.search(r"\[.*\]", text, re.DOTALL)

        if not match:
            return []

        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return []

        tracks = [
            str(item).strip()
            for item in data
            if str(item).strip()
        ]

        return tracks[:count]
