#!/usr/bin/env bash
# Envia os cookies do YouTube exportados no navegador do Windows para o servidor,
# via GitHub (secret YOUTUBE_COOKIES + workflow update-cookies.yml).
#
# Uso (no WSL):  bash scripts/update-cookies.sh            # pega o export mais novo
#                bash scripts/update-cookies.sh arquivo.txt
# Requer gh logado com a conta dona do repositorio.
set -euo pipefail

REPO="${MELODYBOT_REPO:-jubureba/MelodyBot}"

if [ $# -ge 1 ]; then
  src="$1"
else
  win_user="$(cmd.exe /c "echo %USERNAME%" 2>/dev/null | tr -d '\r')"
  downloads="/mnt/c/Users/${win_user}/Downloads"
  # Export mais recente da extensao (www.youtube.com_cookies*.txt ou cookies*.txt).
  src="$(ls -t "$downloads"/*cookies*.txt 2>/dev/null | head -1 || true)"
  [ -n "$src" ] || { echo "Nenhum *cookies*.txt em $downloads" >&2; exit 1; }
fi

echo "Arquivo: $src ($(date -r "$src" '+%d/%m/%Y %H:%M'))"
tmp="$(mktemp)"
trap 'shred -u "$tmp" 2>/dev/null || rm -f "$tmp"' EXIT
head -1 "$src" | tr -d '\r' | grep -q 'Netscape HTTP Cookie File' \
  || { echo "Arquivo fora do formato Netscape" >&2; exit 1; }
# So os cookies de youtube.com saem da maquina: exports do navegador inteiro
# trariam sessoes de outros sites. Remove CRLF dos exports do Windows.
{
  echo "# Netscape HTTP Cookie File"
  tr -d '\r' < "$src" | awk -F'\t' 'NF >= 7 && $1 ~ /(^|\.)youtube\.com$/'
} > "$tmp"
n="$(($(wc -l < "$tmp") - 1))"
[ "$n" -gt 0 ] || { echo "Nao ha cookies de youtube.com no arquivo" >&2; exit 1; }
echo "Cookies de youtube.com: $n (demais dominios descartados)"

gh secret set YOUTUBE_COOKIES -R "$REPO" < "$tmp"
gh workflow run update-cookies.yml -R "$REPO"
echo "Enviado. Acompanhe: gh run list -R $REPO -w update-cookies.yml -L 1"

read -r -p "Apagar o arquivo exportado do Windows (contem a sessao)? [S/n] " ans
if [ "${ans:-S}" != "n" ] && [ "${ans:-S}" != "N" ]; then
  rm -f -- "$src" && echo "Apagado: $src"
fi
