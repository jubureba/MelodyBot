#!/usr/bin/env bash
# Deploy no servidor: atualiza o codigo da branch e recria os containers.
# Usado pelo GitHub Actions (job deploy do CI); pode ser rodado a mao.
set -euo pipefail

BRANCH="${1:-main}"
cd "$(dirname "$0")/.."

git fetch --prune origin
# A copia do servidor nao recebe commits: segue sempre o remoto. Falha (sem
# perder nada) se houver arquivo versionado alterado a mao no servidor.
git checkout -B "$BRANCH" "origin/$BRANCH"

files=(-f docker-compose.yml)
# Liga os cookies (montados gravaveis) quando o arquivo existe no host.
if [ -f data/youtube/cookies.txt ]; then
  files+=(-f docker-compose.cookies.yml)
fi

docker compose "${files[@]}" up -d --build --remove-orphans
docker image prune -f >/dev/null
docker compose "${files[@]}" ps
echo "Deploy ok: $(git log -1 --oneline)"
