#!/bin/bash
# Install and start Krawl in Standalone mode (SQLite, port 5000) beside Loki.
# Uses Docker when it is installed, because ghcr.io/blessedrebus/krawl publishes
# linux/arm64. Otherwise installs a native Python 3.13 virtualenv and the
# loki-krawl.service systemd unit. Raspberry Pi OS Lite 64-bit (Trixie) ships
# Python 3.13.
#
# Usage:
#   bash scripts/setup_krawl_pi.sh
#
# Optional environment:
#   KRAWL_DASHBOARD_SECRET_PATH   default: loki-krawl
#   KRAWL_DASHBOARD_PASSWORD      default: generated and printed once
#   KRAWL_INSTALL_DIR             default: /opt/krawl
#   LOKI_DIR                      default: /opt/loki
#   KRAWL_METHOD                  docker or native (default: docker if available)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
INSTALL_DIR="${KRAWL_INSTALL_DIR:-/opt/krawl}"
LOKI_DIR="${LOKI_DIR:-/opt/loki}"
SECRET_PATH="${KRAWL_DASHBOARD_SECRET_PATH:-loki-krawl}"
SECRET_PATH="${SECRET_PATH#/}"
PASSWORD="${KRAWL_DASHBOARD_PASSWORD:-}"
METHOD="${KRAWL_METHOD:-}"
KRAWL_REPO="https://github.com/BlessedRebuS/Krawl.git"

if [ -z "$PASSWORD" ]; then
    PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(18))')"
fi

if [ -z "$METHOD" ]; then
    if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
        METHOD="docker"
    else
        METHOD="native"
    fi
fi

echo "[KRAWL] Installing Krawl standalone with method: $METHOD"
sudo mkdir -p "$INSTALL_DIR/data" "$INSTALL_DIR/logs" "$INSTALL_DIR/backups"
sudo cp "$REPO_DIR/deploy/krawl/config.yaml" "$INSTALL_DIR/config.yaml"

ENV_FILE="$INSTALL_DIR/krawl.env"
sudo tee "$ENV_FILE" >/dev/null <<EOF
KRAWL_DASHBOARD_SECRET_PATH=/$SECRET_PATH
KRAWL_DASHBOARD_PASSWORD=$PASSWORD
KRAWL_MODE=standalone
KRAWL_PORT=5000
KRAWL_AI_ENABLED=false
KRAWL_METRICS_ENABLED=true
CONFIG_LOCATION=$INSTALL_DIR/config.yaml
EOF
sudo chmod 600 "$ENV_FILE"

sync_loki_secret() {
    local config_file="$LOKI_DIR/config.toml"
    if [ ! -f "$config_file" ]; then
        config_file="$REPO_DIR/config.toml"
    fi
    if [ ! -f "$config_file" ]; then
        echo "[KRAWL] Loki config.toml not found; set dashboard_secret_path = \"$SECRET_PATH\" yourself."
        return
    fi
    sudo python3 - "$config_file" "$SECRET_PATH" <<'PY'
import sys
from pathlib import Path

path = Path(sys.argv[1])
secret = sys.argv[2]
lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
in_section = False
updated = False
for index, line in enumerate(lines):
    stripped = line.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        in_section = stripped == "[main.plugins.krawl_honeypot]"
        continue
    if in_section and stripped.startswith("dashboard_secret_path"):
        prefix = line[: len(line) - len(line.lstrip())]
        newline = "\n" if line.endswith("\n") else ""
        lines[index] = f'{prefix}dashboard_secret_path = "{secret}"{newline}'
        updated = True
        break
if updated:
    path.write_text("".join(lines), encoding="utf-8")
    print(f"[KRAWL] Set dashboard_secret_path in {path}")
else:
    print(f"[KRAWL] dashboard_secret_path was not found in {path}")
PY
}

install_docker() {
    sudo cp "$REPO_DIR/deploy/krawl/docker-compose.yml" "$INSTALL_DIR/docker-compose.yml"
    # krawl.env already lives in $INSTALL_DIR (written above); only copy when it differs
    # (a self-copy fails under GNU cp and would abort the docker install).
    if [ "$ENV_FILE" != "$INSTALL_DIR/krawl.env" ]; then
        sudo cp "$ENV_FILE" "$INSTALL_DIR/krawl.env"
    fi
    sudo mkdir -p "$INSTALL_DIR/data" "$INSTALL_DIR/logs"
    sudo chown -R 1000:1000 "$INSTALL_DIR/data" "$INSTALL_DIR/logs" || true
    echo "[KRAWL] Pulling ghcr.io/blessedrebus/krawl:latest (linux/arm64 is published)"
    sudo docker compose -f "$INSTALL_DIR/docker-compose.yml" --project-directory "$INSTALL_DIR" pull
    sudo docker compose -f "$INSTALL_DIR/docker-compose.yml" --project-directory "$INSTALL_DIR" up -d
}

install_native() {
    if ! command -v python3 >/dev/null 2>&1; then
        echo "[KRAWL] python3 is required." >&2
        exit 1
    fi
    local version
    version="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
    python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 13) else 1)' || {
        echo "[KRAWL] Krawl needs Python 3.13 or newer. Found $version." >&2
        exit 1
    }
    sudo apt-get update
    sudo apt-get install -y python3-venv python3-dev build-essential git
    if [ ! -d "$INSTALL_DIR/src/.git" ]; then
        sudo git clone --depth 1 "$KRAWL_REPO" "$INSTALL_DIR/src"
    else
        sudo git -C "$INSTALL_DIR/src" pull --ff-only || true
    fi
    sudo cp "$INSTALL_DIR/config.yaml" "$INSTALL_DIR/src/config.yaml"
    if [ ! -x "$INSTALL_DIR/venv/bin/python" ]; then
        sudo python3 -m venv "$INSTALL_DIR/venv"
    fi
    sudo "$INSTALL_DIR/venv/bin/pip" install --upgrade pip
    sudo "$INSTALL_DIR/venv/bin/pip" install -r "$INSTALL_DIR/src/requirements.txt"
    if ! id krawl >/dev/null 2>&1; then
        sudo useradd --system --home "$INSTALL_DIR" --shell /usr/sbin/nologin krawl
    fi
    sudo chown -R krawl:krawl "$INSTALL_DIR"
    sudo tee /etc/systemd/system/loki-krawl.service >/dev/null <<EOF
[Unit]
Description=Krawl standalone web honeypot for Loki
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=krawl
Group=krawl
WorkingDirectory=$INSTALL_DIR/src
EnvironmentFile=$ENV_FILE
Environment=MALLOC_ARENA_MAX=2
ExecStart=$INSTALL_DIR/venv/bin/uvicorn app:app --app-dir $INSTALL_DIR/src/src --host 0.0.0.0 --port 5000 --workers 1 --limit-concurrency 64 --backlog 64 --no-server-header --no-access-log
Restart=on-failure
RestartSec=3
MemoryMax=768M

[Install]
WantedBy=multi-user.target
EOF
    sudo systemctl daemon-reload
    sudo systemctl enable --now loki-krawl.service
}

case "$METHOD" in
    docker) install_docker ;;
    native) install_native ;;
    *)
        echo "[KRAWL] KRAWL_METHOD must be docker or native." >&2
        exit 1
        ;;
esac

sync_loki_secret

echo "[KRAWL] Waiting for metrics..."
ok=0
for _ in $(seq 1 30); do
    if curl -fsS "http://127.0.0.1:5000/$SECRET_PATH/metrics" >/dev/null 2>&1; then
        ok=1
        break
    fi
    sleep 2
done

echo "[KRAWL] Dashboard path: /$SECRET_PATH"
echo "[KRAWL] Dashboard password: $PASSWORD"
echo "[KRAWL] Metrics: http://127.0.0.1:5000/$SECRET_PATH/metrics"
if [ "$ok" -eq 1 ]; then
    echo "[KRAWL] Metrics endpoint is responding."
else
    echo "[KRAWL] Metrics endpoint did not respond yet. Check logs." >&2
fi
echo "[KRAWL] Restart Loki so it picks up the dashboard secret path:"
echo "  cd $LOKI_DIR && git pull --ff-only && sudo systemctl restart loki.service"
