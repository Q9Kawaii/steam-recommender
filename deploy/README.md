# Deploy (Docker + existing nginx)

Target: Ubuntu VM that already runs nginx (80/443) and Docker. The app runs in a container on `127.0.0.1:8010`; nginx proxies `steam.yashdingar.in` to it. Nothing else is touched.

1. DNS: add an `A` record `steam` -> VM public IP (leave root/www alone).
2. Upload the project (no `.env`, no `.venv`):
   `scp -r backend deploy Dockerfile .dockerignore user@VM:~/steam-recommender-src/`
3. On the VM, create the env file:
   ```
   sudo mkdir -p /opt/steam-recommender
   sudo nano /opt/steam-recommender/.env
   ```
   ```
   STEAM_API_KEY=...
   SESSION_SECRET=...   # openssl rand -hex 32
   BASE_URL=https://steam.yashdingar.in
   ITAD_API_KEY=        # optional
   ```
4. Deploy (safe to re-run; it is also the update command):
   ```
   cd ~/steam-recommender-src && sudo bash deploy/deploy.sh
   ```
   It builds the image, replaces the container, waits for `/api/health`, installs the nginx site only if missing, and reloads nginx only if `nginx -t` passes.
5. HTTPS (once): `sudo certbot --nginx -d steam.yashdingar.in`

Data (SQLite cache) lives in `/opt/steam-recommender/data` (owned by uid 10001). Logs: `docker logs -f steam-recommender`.
