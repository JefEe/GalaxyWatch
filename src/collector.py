import json
import os
import time
import logging
import requests
import psycopg
import xml.etree.ElementTree as ET

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from psycopg.types.json import Jsonb


# ============================================================
# CONFIGURATION
# ============================================================

TYPES = {
    0: "total",
    1: "economy",
    2: "research",
    3: "military",
    4: "destroyed",
    6: "lost",
    7: "lifeform"
}

DATABASE_URL = os.environ.get("DATABASE_URL")

CONFIG_FILE = Path("config/universes.json")
SCHEMA_FILE = Path("sql/schema.sql")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger("GalaxyWatch")


# ============================================================
# UTILITIES
# ============================================================

def log(message):
    logger.info(message)


def validate_base_url(base_url):

    parsed = urlparse(base_url)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or not parsed.hostname.endswith(
            ".ogame.gameforge.com"
        )
    ):
        raise ValueError(
            f"Invalid OGame API host: {base_url}"
        )


# ============================================================
# XML PARSING
# ============================================================

def parse_xml(payload):

    root = ET.fromstring(payload)

    timestamp = root.attrib.get("timestamp")

    rows = {}

    for player in root.iter("player"):

        attributes = player.attrib

        if not {
            "id",
            "score",
            "position"
        }.issubset(attributes):
            continue

        player_id = int(attributes["id"])

        rows[player_id] = [
            int(attributes["score"]),
            int(attributes["position"])
        ]

    return timestamp, rows


# ============================================================
# COLLECT HIGHSCORES
# ============================================================

def collect(session, base_url):

    validate_base_url(base_url)

    result = {}
    times = {}

    log(
        f"Starting highscore collection: {base_url}"
    )

    for code, label in TYPES.items():

        start = time.perf_counter()

        log(
            f"Downloading type={code} ({label})"
        )

        response = session.get(
            base_url.rstrip("/")
            + "/api/highscore.xml",
            params=
