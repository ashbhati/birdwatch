# BirdWatch

A Raspberry Pi bird feeder monitoring system that identifies bird species, detects squirrels, and alerts you to rare visitors — all running locally on the Pi with Claude AI for species identification.

## How it works

```
PIR motion sensor triggers
  → Camera burst (5 frames)
  → YOLOv8-nano: is there an animal? (local, no API cost)
  → pHash dedup: is this a new/different frame?
  → Claude Haiku: species ID, squirrel flag, description
  → SQLite: store visit, update species stats
  → Rare visitor check: seen < 3 times in 30 days?
  → 8 PM daily summary via Pushover
```

Two-stage local filtering means Claude is only called when genuinely needed, keeping API costs low.

## Features

- Per-species visit counts with deduplication (same bird sitting = 1 visit, not 300)
- Squirrel detection with dedicated daily counter
- Rare visitor detection with hero photo archiving
- Daylight-only operation (sunrise/sunset calculated for your location)
- Web dashboard accessible on your local network or remotely via Tailscale
- Daily Pushover notification summary at 8 PM
- 30-day photo retention (rare bird photos kept forever)

---

## Hardware requirements

| Component | Recommended | Notes |
|-----------|-------------|-------|
| Raspberry Pi | Pi 4 (2 GB+ RAM) | Pi 3 is too slow for YOLOv8-nano |
| Camera | Pi Camera Module v2 or v3 | USB webcams also work as fallback |
| PIR sensor | HC-SR501 or similar | Any 3.3V/5V PIR with digital output |
| Storage | 32 GB microSD (Class 10) | Photos accumulate over time |
| Power | Official Pi 4 USB-C PSU (3A) | Underpowering causes random crashes |

### Wiring the PIR sensor

```
PIR sensor  →  Raspberry Pi
VCC         →  Pin 2  (5V)
GND         →  Pin 6  (GND)
DATA/OUT    →  Pin 11 (GPIO 17)  ← configurable in config.yaml
```

---

## Software setup

**Python 3.9 or later is required** (Pi OS Bullseye ships with 3.9; Bookworm ships with 3.11).

### 1. Flash Raspberry Pi OS

Use **Raspberry Pi OS Lite (64-bit)** — no desktop needed. Flash with [Raspberry Pi Imager](https://www.raspberrypi.com/software/), enable SSH and set your WiFi credentials in the imager before flashing.

### 2. Enable the camera

On **Raspberry Pi OS Bullseye or later** (recommended), the camera is enabled by default — no `raspi-config` step needed. Verify it works:

```bash
libcamera-hello --list-cameras
# Should list your camera (e.g. "imx219" for Camera Module v2)
```

On **Buster or earlier** (legacy only):
```bash
sudo raspi-config
# Interface Options → Camera → Enable
# Reboot when prompted
```

### 3. Clone and install

```bash
git clone https://github.com/ashbhati/birdwatch.git /home/pi/birdwatch
cd /home/pi/birdwatch
bash setup.sh
```

`setup.sh` will:
- Install system dependencies (`python3-venv`, `libopencv-dev`, etc.)
- Create a Python virtual environment and install all packages
- Create `data/` and `data/photos/` directories
- Install and enable the systemd services
- Print next steps

### 4. Configure

`setup.sh` creates `.env` from `.env.example` automatically. Open it and fill in your API keys:

```bash
nano .env
```

```env
ANTHROPIC_API_KEY=sk-ant-...        # https://console.anthropic.com
PUSHOVER_APP_TOKEN=your_token       # https://pushover.net (create an app)
PUSHOVER_USER_KEY=your_user_key     # found on your Pushover dashboard
```

Edit `config.yaml` to set your location, PIR GPIO pin, and preferences:

```yaml
location:
  city: Boston, MA          # display name only
  latitude: 42.3601         # your actual coordinates
  longitude: -71.0589
  timezone: America/New_York

pir:
  gpio_pin: 17              # GPIO pin your PIR DATA wire is connected to
  cooldown_seconds: 8       # minimum seconds between captures

rare_bird:
  threshold_visits_30_days: 3   # seen fewer than this = rare visitor alert
```

Find your coordinates: [latlong.net](https://www.latlong.net)
Find your timezone string: [List of tz database time zones](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones)

### 5. Start the services

```bash
sudo systemctl start birdwatch-capture
sudo systemctl start birdwatch-web
```

Check they're running:
```bash
sudo systemctl status birdwatch-capture
sudo systemctl status birdwatch-web

# Live logs:
journalctl -u birdwatch-capture -f
```

### 6. View the dashboard

On your local network, open a browser and go to:
```
http://raspberrypi.local:8000
```

If that doesn't resolve, find the Pi's IP address (`hostname -I`) and use that instead:
```
http://192.168.x.x:8000
```

---

## Remote access from anywhere (Tailscale)

Tailscale creates a private VPN so you can reach your Pi from anywhere without opening ports.

**On the Pi:**
```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
# Follow the auth link printed in the terminal
```

**On your laptop/phone:**
Install Tailscale from [tailscale.com/download](https://tailscale.com/download) and sign in with the same account.

Once connected, your Pi will appear in the Tailscale network. Access the dashboard at:
```
http://raspberrypi:8000
```
(or use the Tailscale IP shown in `tailscale status`)

---

## Physical placement tips

- Mount the Pi **inside a weatherproof enclosure** if outdoors — only the camera lens and PIR sensor need line-of-sight to the feeder
- Position the camera **2–4 feet from the feeder** at a slight downward angle for best identification shots
- Aim the PIR sensor to cover the feeder zone — typical detection angle is 120°, range 7 m
- Avoid pointing the camera into direct sunlight; a north or east-facing setup works best
- A **circular polarizing filter** on the camera reduces glare from bird feathers

---

## API keys and costs

| Service | What it's used for | Cost |
|---------|-------------------|------|
| [Anthropic](https://console.anthropic.com) | Species identification via Claude Haiku | ~$0.01–0.05/day typical |
| [Pushover](https://pushover.net) | Daily summary notifications | Free (30-day trial), then $4.99 one-time |

Claude Haiku is the cheapest Claude model and handles bird ID well. The two-stage local filter (YOLO + pHash dedup) typically reduces Claude API calls by 90%+ compared to sending every motion-triggered frame.

The YOLO model (`yolov8n.pt`, ~6 MB) is auto-downloaded on first run. If your Pi has no internet access, pre-download it on another machine:
```bash
pip install ultralytics
python -c "from ultralytics import YOLO; YOLO('yolov8n.pt')"
# then copy yolov8n.pt to /home/pi/birdwatch/
```

---

## Development / testing on a Mac or Linux machine

You can run the full pipeline in mock mode without a Pi, camera, or PIR sensor:

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # add your ANTHROPIC_API_KEY
python main.py --mock --log-level DEBUG
```

Mock mode:
- Generates synthetic camera frames (coloured frames with timestamp text overlay)
- Auto-fires a fake PIR trigger every 30 seconds
- Calls the real Claude API (requires `ANTHROPIC_API_KEY`)

Run the web dashboard in a second terminal:
```bash
uvicorn web.app:app --reload
# Open http://localhost:8000
```

---

## Project structure

```
birdwatch/
├── main.py                    # Capture pipeline entry point
├── config.yaml                # All settings
├── .env.example               # API key template
├── requirements.txt
├── setup.sh                   # One-command Pi installer
│
├── capture/
│   ├── camera.py              # picamera2 / OpenCV / mock abstraction
│   ├── pir.py                 # PIR GPIO handler (queue-based, race-free)
│   └── pipeline.py            # Main orchestration loop
│
├── detection/
│   ├── local_model.py         # YOLOv8-nano animal detector
│   └── frame_dedup.py         # pHash frame deduplication
│
├── vision/
│   └── claude_client.py       # Claude Haiku vision API
│
├── storage/
│   ├── database.py            # SQLite (WAL mode)
│   └── photo_manager.py       # Photo save + retention
│
├── notifications/
│   ├── pushover_client.py     # Pushover HTTP client
│   └── scheduler.py           # APScheduler daily summary
│
├── web/
│   ├── app.py                 # FastAPI dashboard
│   ├── static/                # CSS / JS assets
│   └── templates/             # Jinja2 HTML templates
│       ├── base.html          # Shared layout and navigation
│       ├── dashboard.html     # Today's stats + recent visits
│       ├── history.html       # 30-day history
│       ├── archive.html       # Rare birds gallery
│       └── species.html       # All-time species frequency
│
└── systemd/
    ├── birdwatch-capture.service
    └── birdwatch-web.service
```

---

## Troubleshooting

**Camera not detected**
```bash
libcamera-hello --list-cameras   # modern Pi OS (Bullseye+)
ls /dev/video*                   # USB webcam fallback
```
Make sure you're on Pi OS Bullseye or later and `picamera2` is installed (`sudo apt install -y python3-picamera2`).

**PIR triggering constantly (false positives)**
- Increase `cooldown_seconds` in `config.yaml` (default 8s)
- Lower the PIR sensitivity potentiometer (the orange pot on the HC-SR501)
- Check that `confidence_threshold` in `config.yaml` is at least 0.3 — the local YOLO filter will discard frames with no animal even if the PIR fires

**Dashboard not loading**
```bash
sudo systemctl status birdwatch-web
journalctl -u birdwatch-web -n 50
```
Check that port 8000 isn't blocked by a firewall (`sudo ufw status`).

**"No module named picamera2"**
```bash
sudo apt install -y python3-picamera2
# or inside the venv:
pip install picamera2
```

**YOLO model download fails (no internet on Pi)**
See the "API keys and costs" section above for how to pre-download `yolov8n.pt`.

---

## License

MIT
