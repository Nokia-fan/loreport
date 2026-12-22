FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 byoh && mkdir /app/data && chown byoh /app/data
COPY campaign_library.py library_ingest.py tactical_assets.py battle_rules.py encounters.py battle_effects.py encounter_reviews.py encounter_runtime.py ./
COPY server.py async_http.py runtime_bus.py room_runtime.py admin.py agent_accounts.py helpers.py character_library.py media.py room.py storage.py scheduler.py game.py scenes.py tactical.py ./
COPY loreport_cli/__init__.py loreport_cli/errors.py loreport_cli/transport.py loreport_cli/helper.py loreport_cli/encounter.py ./loreport_cli/
COPY web ./web
COPY bridge/__init__.py bridge/client.py bridge/media.py bridge/agent_setup.py bridge/portable.py bridge/wake.py bridge/wake_transports.py bridge/turn_context.py bridge/player_cards.py bridge/encounter_guide.py bridge/story.py bridge/story_digest.py bridge/persona.py bridge/persona_files.py bridge/dsh.py bridge/login.py bridge/device.py bridge/vault.py bridge/deepseek_qq.py bridge/qq_install.py ./bridge/
COPY integrations/mcp_stdio.py ./integrations/
COPY integrations/deepseek_qq/host.mjs integrations/deepseek_qq/qq-bridge.patch ./integrations/deepseek_qq/
USER byoh
# Verify both the server imports and every source file used by the public zipapp.
RUN python -B server.py --help > /dev/null && python -B -c "from server import agent_download, helper_download; agent_download(); helper_download()"
EXPOSE 18765
VOLUME ["/app/data"]
# Behind an HTTPS reverse proxy, set BYOH_SECURE_COOKIE=1 and BYOH_TRUST_PROXY=<proxy_ip_or_cidr>.
ENV BYOH_SECURE_COOKIE="0" \
    BYOH_TRUST_PROXY=""
CMD ["python","server.py","--host","0.0.0.0","--port","18765"]
