# Deploy do MelodyBot (24/7)

Um bot de música fica **sempre ligado** (é um worker, não um site que dorme).
Abaixo, o caminho gratuito mais durável e a alternativa em VPS.

## Opção recomendada: Oracle Cloud — Always Free

A Oracle oferece uma VM ARM "Always Free" que **não dorme** e é suficiente
para 1 bot pequeno. Passos:

1. Crie a conta em https://www.oracle.com/cloud/free/ e provisione uma
   instância **VM.Standard.A1.Flex** (Ubuntu 22.04), dentro do Always Free.
2. Instale Docker na VM:
   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER   # relogue depois
   ```
3. Envie o projeto (git clone do repo) e crie o `.env` a partir do
   `.env.example`, preenchendo as chaves (veja abaixo).
4. Suba:
   ```bash
   docker compose up -d --build
   ```
5. Logs: `docker compose logs -f`

O SQLite é persistido no volume `melodybot-data`, então planos e histórico
sobrevivem a reinícios.

## Deploy automático (GitHub Actions)

Todo push na `main` roda lint e testes e, se passarem, o job `deploy` do
`.github/workflows/ci.yml` entra na VM por SSH e executa `scripts/deploy.sh`:
atualiza o código para `origin/main` e recria os containers (com o override
de cookies quando `data/youtube/cookies.txt` existe). Também dá para rodar
manualmente em Actions → CI → *Run workflow*, ou no servidor com
`bash scripts/deploy.sh main`.

Secrets do repositório (ambiente `production`):

| Secret | Conteúdo |
| --- | --- |
| `DEPLOY_HOST` | IP público da VM |
| `DEPLOY_USER` | usuário SSH (`ubuntu`) |
| `DEPLOY_APP_DIR` | pasta do projeto na VM (`/home/ubuntu/MelodyBot`) |
| `DEPLOY_SSH_KEY` | chave privada exclusiva do deploy |
| `DEPLOY_KNOWN_HOSTS` | saída de `ssh-keyscan` da VM (fixa a identidade do host) |
| `YOUTUBE_COOKIES` | opcional, `cookies.txt` para o workflow de cookies |

O `.env` do servidor não é versionado nem sobrescrito pelo deploy.

## Cookies automáticos

1. Exporte uma vez os cookies (passo a passo em *Manual: cookies*, abaixo).
2. Envie pelo GitHub, sem SSH. Exportando no navegador do **Windows**, rode no
   WSL (pega o `*cookies*.txt` mais novo de `C:\Users\<você>\Downloads`,
   converte CRLF, valida, envia e oferece apagar o arquivo):
   ```bash
   bash scripts/update-cookies.sh            # ou: bash scripts/update-cookies.sh caminho/cookies.txt
   ```
   Equivale a `gh secret set YOUTUBE_COOKIES -R jubureba/MelodyBot < cookies.txt`
   seguido de `gh workflow run update-cookies.yml -R jubureba/MelodyBot`.
3. A partir daí o próprio bot mantém a sessão: grava de volta os cookies
   renovados pelo YouTube a cada consulta (`YTDL_COOKIES_PERSIST=1`) e faz um
   keep-alive a cada 6 h (`YTDL_COOKIES_KEEPALIVE_HOURS`). Se a sessão cair, o
   log mostra `Keep-alive dos cookies do YouTube falhou`; repita o passo 2.

O login no Google não é automatizado: exige senha, 2FA e captcha, e o YouTube
derruba a sessão de contas usadas por robôs.

## YouTube: “Sign in to confirm you're not a bot”

Essa resposta vem do YouTube exigindo autenticação do acesso do servidor.

### Automático: provedor de PO Token (recomendado, sem cookies)

O `docker-compose.yml` já sobe o container `bgutil-provider`
(`brainicism/bgutil-ytdlp-pot-provider`) e o bot usa o plugin
`bgutil-ytdlp-pot-provider` (em `requirements.txt`) para gerar os PO Tokens
sozinho, direto no servidor. Nada para exportar ou enviar.

- `YTDL_POT_PROVIDER_URL=http://bgutil-provider:4416` (já definido no compose).
  O container não publica porta no host, pois o servidor não tem autenticação.
- Fora do Docker: `docker run -d --init -p 127.0.0.1:4416:4416 brainicism/bgutil-ytdlp-pot-provider`
  e `YTDL_POT_PROVIDER_URL=http://127.0.0.1:4416`.
- Conferir: `docker compose logs bgutil-provider` e, no bot, a linha
  `Generating a ... PO Token` ao tocar uma faixa.
- O token não garante liberar IPs de datacenter marcados pelo YouTube. Se ainda
  aparecer "Sign in to confirm you're not a bot", use cookies (abaixo) como
  complemento.

### Manual: cookies

Cookies válidos podem ajudar, mas não garantem que o YouTube libere o IP.

1. Siga o [guia oficial do yt-dlp](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies):
   abra uma nova janela anônima/privada e faça login no YouTube. Na mesma aba,
   navegue para `https://www.youtube.com/robots.txt`, mantendo somente essa aba
   anônima aberta. Exporte os cookies de `youtube.com` no **formato Netscape**
   usando uma extensão recomendada na FAQ do yt-dlp. Feche a janela anônima e
   não reabra essa sessão no navegador: abas abertas fazem o YouTube rotacionar
   os cookies. Não use a combinação `--cookies` com `--cookies-from-browser`
   para essa exportação, pois ela captura a sessão normal, não a anônima.
   Cookies dão acesso à sessão da conta: não os envie no Discord nem os comite.
   O guia alerta para risco de banimento temporário ou permanente da conta;
   use autenticação somente quando necessário e considere uma conta descartável.
2. No servidor, dentro da pasta do projeto, crie `data/youtube` e coloque o
   arquivo exportado em `data/youtube/cookies.txt`:
   ```bash
   mkdir -p data/youtube
   chmod 700 data/youtube
   # Transfira o arquivo exportado para data/youtube/cookies.txt antes de continuar.
   chmod 600 data/youtube/cookies.txt
   ```
3. Com Docker, ative o arquivo adicional de Compose:
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.cookies.yml up -d --build
   ```
   Ele monta `data/youtube` com escrita (o bot salva os cookies renovados), configura o caminho dentro do
   container e deixa o yt-dlp escolher o cliente. O volume do SQLite é preservado.
   Use os mesmos dois argumentos `-f` nas próximas atualizações do serviço.
4. Sem Docker, configure no `.env` e reinicie o bot:
   ```dotenv
   YTDL_PLAYER_CLIENT=
   YTDL_COOKIES_FILE=data/youtube/cookies.txt
   ```
5. Tente tocar novamente. Quando os cookies expirarem, substitua o arquivo:
   o bot o relê na próxima consulta, sem precisar reiniciar.

Um caminho explícito inexistente ou um arquivo inválido agora gera uma mensagem
de configuração. Sem caminho configurado, `data/cookies.txt` continua sendo
usado automaticamente se existir. No Docker padrão, `/app/data` é um volume
nomeado; copiar cookies para `data/` no host não os coloca nesse volume.

Se o bloqueio continuar com cookies recém-exportados, confira o guia acima e
atualize a imagem com `docker compose -f docker-compose.yml -f docker-compose.cookies.yml build --no-cache`,
seguido do comando `up -d` com os mesmos arquivos. O YouTube também pode manter
restrições sobre a conta ou o IP do servidor.

A documentação trata cookies de conta como necessários para conteúdo que exige
login (por exemplo, vídeos privados ou com restrição de idade). Eles não são uma
solução universal para bloqueios. Para problemas com os clientes padrão, a página
também recomenda `mweb` com um PO Token, conforme o
[guia de PO Token](https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide).

## Variáveis de ambiente (`.env`)

Obrigatória:
- `DISCORD_TOKEN` — token do bot (Discord Developer Portal).

Opcionais (features Premium/IA):
- `PAYMENT_PROVIDER=mercadopago` + `MERCADOPAGO_ACCESS_TOKEN` — habilita `/premium`.
- `AI_PROVIDER=gemini` + `GEMINI_API_KEY` — habilita `/vibe` e `/autoplay`.
- `PAYMENT_WEBHOOK_BASE_URL` — URL pública desta VM (para o webhook de pagamento).

> Sem as opcionais, o bot roda normal no plano Free. Nunca comite chaves.

## Webhook de pagamento

Se usar pagamento, o Mercado Pago precisa alcançar
`https://SEU_HOST/webhook/mercadopago`. Na Oracle/VPS, exponha a porta
(`WEBHOOK_PORT`, padrão 8080) e configure `PAYMENT_WEBHOOK_BASE_URL` com o
domínio/IP público. Para HTTPS, use um proxy (Caddy/Nginx) na frente.

## Alternativa: VPS barata

Qualquer VPS (Hetzner, Contabo, DigitalOcean) roda o mesmo `docker compose`.
É a opção mais previsível se o Always Free da Oracle não estiver disponível na
sua região.

## Sobre Fly.io / Railway / Render

- **Fly.io**: não tem mais free tier permanente (apenas trial); depois é
  pay-as-you-go (centavos para 1 bot).
- **Railway / Render**: free tiers costumam dormir/limitar horas, o que
  interrompe a reprodução. Não recomendados para bot de música 24/7.
