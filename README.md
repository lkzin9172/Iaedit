---
title: Edit AI
emoji: 🎬
colorFrom: purple
colorTo: pink
sdk: docker
app_port: 7860
pinned: false
---

# Edit AI

Backend que gera edits em vídeo vertical a partir de um pedido em texto.

## Como subir (Hugging Face Spaces, grátis)

1. Suba estes arquivos num repositório do GitHub.
2. Em huggingface.co crie um **Space** novo, SDK **Docker**, e suba os mesmos arquivos (ou conecte pelo GitHub).
3. Em **Settings > Variables and secrets** adicione os Secrets:
   - `GEMINI_API_KEY` (grátis em aistudio.google.com)
   - `PEXELS_API_KEY` (opcional, grátis em pexels.com/api)
   - `APP_TOKEN` (opcional, uma senha sua para proteger o servidor)
4. Abra o link do Space: a página inicial já tem uma tela para testar.

## Endpoints (para o Bolt usar)

- `POST /jobs` com `{"prompt": "edit do Neymar"}` retorna `{"id": "..."}`
- `GET /jobs/{id}` retorna status, log e `video` quando pronto
- `GET /videos/{id}.mp4` baixa o vídeo
- `GET /health` confere se está tudo configurado

Se usar `APP_TOKEN`, envie o header `x-token` no `POST /jobs`.

## Música

Coloque arquivos .mp3 na pasta `music/` (só músicas que você tem direito de usar).

## Avisos

- O YouTube costuma bloquear downloads vindos de servidores. Se falhar, o app tenta o Pexels.
- Baixar vídeos de terceiros pode violar direitos autorais e os termos do YouTube. Use por sua conta e risco, e prefira conteúdo livre se for abrir para o público.
- O plano grátis é fraco: os edits ficam limitados a cerca de 45 segundos.
