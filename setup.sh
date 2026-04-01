#!/usr/bin/env bash
# BirdWatch one-command setup for Raspberry Pi
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

echo "============================================================"
echo "  BirdWatch Setup"
echo "============================================================"

# 1. System packages
echo ""
echo "[1/6] Installing system packages..."
sudo apt-get update -qq
sudo apt-get install -y \
    python3-pip \
    python3-venv \
    git \
    libopencv-dev \
    libatlas-base-dev \
    libhdf5-dev \
    libjpeg-dev \
    libopenjp2-7-dev

# 2. Python virtual environment
echo ""
echo "[2/6] Creating Python virtual environment..."
if [ ! -d "venv" ]; then
    python3 -m venv venv
    echo "  Created venv/"
else
    echo "  venv/ already exists — skipping creation"
fi

echo "  Installing Python dependencies (this may take several minutes on Pi)..."
venv/bin/pip install --upgrade pip --quiet
venv/bin/pip install -r requirements.txt

# 3. Data directories
echo ""
echo "[3/6] Creating data directories..."
mkdir -p data/photos
echo "  data/ and data/photos/ ready"

# 4. Environment file
echo ""
echo "[4/6] Setting up environment file..."
if [ ! -f ".env" ]; then
    cp .env.example .env
    echo "  Created .env from .env.example"
    echo "  ** IMPORTANT: Edit .env and fill in your API keys before starting **"
else
    echo "  .env already exists — skipping"
fi

# 5. Systemd services
echo ""
echo "[5/6] Installing systemd services..."
sudo cp systemd/birdwatch-capture.service /etc/systemd/system/
sudo cp systemd/birdwatch-web.service     /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable birdwatch-capture.service
sudo systemctl enable birdwatch-web.service
echo "  Services installed and enabled (not started yet — set env vars first)"

# 6. Print instructions
echo ""
echo "[6/6] Setup complete!"
echo ""
echo "============================================================"
echo "  NEXT STEPS"
echo "============================================================"
echo ""
echo "  1. Edit your API keys in .env:"
echo "       nano /home/pi/birdwatch/.env"
echo ""
echo "  2. Start the services:"
echo "       sudo systemctl start birdwatch-capture"
echo "       sudo systemctl start birdwatch-web"
echo ""
echo "  3. Check status:"
echo "       sudo systemctl status birdwatch-capture"
echo "       sudo systemctl status birdwatch-web"
echo ""
echo "  4. View logs:"
echo "       journalctl -u birdwatch-capture -f"
echo "       journalctl -u birdwatch-web -f"
echo ""
echo "  5. Access dashboard (local network):"
echo "       http://$(hostname -I | awk '{print $1}'):8000"
echo ""
echo "  6. Install Tailscale for remote access:"
echo "       curl -fsSL https://tailscale.com/install.sh | sh"
echo "       sudo tailscale up"
echo "     Then access via: http://<your-pi-tailscale-ip>:8000"
echo ""
echo "  7. Run capture pipeline manually for testing:"
echo "       venv/bin/python main.py --mock --log-level DEBUG"
echo ""
echo "============================================================"
