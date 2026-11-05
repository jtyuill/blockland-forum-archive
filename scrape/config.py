"""Configuration for the Blockland Forums archaeological crawl."""
from __future__ import annotations

import os

BASE = "https://forum.blockland.us/index.php"
HOME = "https://forum.blockland.us/"

# Identify the crawler honestly.  robots.txt is empty; we still crawl politely.
USER_AGENT = (
    "FDAC-ArchivalBot/1.0 (UTK Foundations of Digital Archaeology course project; "
    "single-host, rate-limited, resumable)"
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
RAW = os.path.join(DATA, "raw")
DB_PATH = os.path.join(DATA, "forum.db")
LOG_DIR = os.path.join(ROOT, "logs")

DEFAULT_RATE = float(os.environ.get("BL_RATE", "6"))     # requests / second
DEFAULT_WORKERS = int(os.environ.get("BL_WORKERS", "6"))
TIMEOUT = (10, 40)
# Failed fetches back off exponentially (capped at 1h); 12 attempts ~= 7h of
# tolerance for a forum outage before a URL is parked as 'failed'.
MAX_ATTEMPTS = 12

# Boards that are small, historically singular, or otherwise high value:
# capture *whole threads* rather than just the opening page.
CURATED_BOARDS = {
    41,  # Development (announcements / patch history)
    45,  # April Fools 2016 (time capsule)
    13, 16,  # AoT boards (dead game, closed community)
    43, 44,  # Game Modes / Environment Files
    24, 35, 37,  # Music / Maps / Faces, Decals, Prints
    3, 26,  # Help / Mapping Help
    9, 19, 14, 31,  # Clan Discussion / Forum Games / Off Topic / Drama
    34,  # Add-Ons (material culture; 4,456 topics / 197,870 posts — tractable)
}
# Every curated board is captured whole, subject to the per-thread size guard.
FULL_CAPTURE_BOARDS = CURATED_BOARDS

POSTS_PER_PAGE = 15
TOPICS_PER_PAGE = 20
