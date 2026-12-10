import datetime
import sqlite3
import urllib.request
import xml.etree.ElementTree as ET

# Configuration: Replace with your server and community (e.g., s1-en, s190-de)
SERVER = "s279-en"
BASE_URL = f"https://{SERVER}about:sanitized"
DB_PATH = "ogame_hourly.db"


def init_db():
  conn = sqlite3.connect(DB_PATH)
  cursor = conn.cursor()
  cursor.execute("""
        CREATE TABLE IF NOT EXISTS hourly_stats (
            api_timestamp INTEGER,
            recorded_utc TEXT,
            player_id INTEGER,
            player_name TEXT,
            status TEXT,
            alliance_id INTEGER,
            total_points INTEGER,
            total_rank INTEGER,
            destroyed_points INTEGER,
            destroyed_rank INTEGER,
            PRIMARY KEY (api_timestamp, player_id)
        )
    """)
  cursor.execute(
      "CREATE INDEX IF NOT EXISTS idx_player ON hourly_stats(player_id)"
  )
  conn.commit()
  return conn


def fetch_xml(endpoint):
  url = f"{BASE_URL}/{endpoint}"
  req = urllib.request.Request(url, headers={"User-Agent": "OGameHourlyBot/1.0"})
  with urllib.request.urlopen(req, timeout=30) as response:
    return ET.fromstring(response.read())


def log_hourly_snapshot():
  conn = init_db()
  cursor = conn.cursor()

  # 1. Fetch Total Highscore (type=0) to check API cache timestamp
  hs_total = fetch_xml("highscore.xml?category=1&type=0")
  api_ts = int(hs_total.attrib.get("timestamp", 0))

  # Skip if this exact hourly snapshot is already logged
  cursor.execute(
      "SELECT 1 FROM hourly_stats WHERE api_timestamp = ? LIMIT 1", (api_ts,)
  )
  if cursor.fetchone():
    now_utc = datetime.datetime.now(datetime.timezone.utc).isoformat()
    print(f"[{now_utc}] Snapshot {api_ts} already logged. Skipping.")
    conn.close()
    return

  # 2. Fetch Military Destroyed Highscore (type=6)
  hs_destroyed = fetch_xml("highscore.xml?category=1&type=6")
  destroyed_map = {}
  for p in hs_destroyed.findall("player"):
    pid = int(p.attrib["id"])
    destroyed_map[pid] = {
        "score": int(p.attrib["score"]),
        "position": int(p.attrib["position"]),
    }

  # 3. Fetch Players XML (names, statuses, alliance IDs)
  players_root = fetch_xml("players.xml")
  players = {}
  for p in players_root.findall("player"):
    pid = int(p.attrib["id"])
    players[pid] = {
        "name": p.attrib.get("name", ""),
        "status": p.attrib.get("status", ""),
        "alliance": int(p.attrib["alliance"]) if "alliance" in p.attrib else None,
    }

  recorded_utc = datetime.datetime.fromtimestamp(
      api_ts, tz=datetime.timezone.utc
  ).isoformat()

  rows = []
  for p in hs_total.findall("player"):
    pid = int(p.attrib["id"])
    total_score = int(p.attrib["score"])
    total_pos = int(p.attrib["position"])

    pdata = players.get(pid, {"name": "Unknown", "status": "", "alliance": None})
    ddata = destroyed_map.get(pid, {"score": 0, "position": None})

    rows.append((
        api_ts,
        recorded_utc,
        pid,
        pdata["name"],
        pdata["status"],
        pdata["alliance"],
        total_score,
        total_pos,
        ddata["score"],
        ddata["position"],
    ))

  cursor.executemany(
      """
        INSERT OR IGNORE INTO hourly_stats 
        (api_timestamp, recorded_utc, player_id, player_name, status, alliance_id,
         total_points, total_rank, destroyed_points, destroyed_rank)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """,
      rows,
  )

  conn.commit()
  conn.close()
  print(f"[{recorded_utc}] Saved {len(rows)} records (API TS: {api_ts}).")


if __name__ == "__main__":
  log_hourly_snapshot()
