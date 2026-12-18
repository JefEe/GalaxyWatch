import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
import time

TYPES = {0:'total',1:'economy',2:'research',3:'military',4:'destroyed',6:'lost',7:'lifeform'}

def parse_xml(payload):
    root = ET.fromstring(payload)
    rows = {}
    for p in root.iter('player'):
        if {'id','score','position'} <= p.attrib.keys():
            rows[int(p.attrib['id'])] = [int(p.attrib['score']),int(p.attrib['position'])]
    return root.attrib.get('timestamp'),rows
 
def collect(session, base_url):
 
    url = urlparse(base_url)
 
    if (
        url.scheme != 'https'
        or not url.hostname
        or not url.hostname.endswith('.ogame.gameforge.com')
    ):
        raise ValueError('Invalid Gameforge host')
 
    result = {}
    times = {}
 
    print(
        f"Starting collection: {base_url}",
        flush=True
    )
 
    for code, label in TYPES.items():
 
        start = time.perf_counter()
 
        print(
            f"Downloading type={code} ({label})...",
            flush=True
        )
 
        response = session.get(
            base_url.rstrip('/') + '/api/highscore.xml',
            params={
                'category': 1,
                'type': code
            },
            timeout=(10, 60)
        )
 
        response.raise_for_status()
 
        stamp, rows = parse_xml(response.content)
 
        if not rows:
            raise ValueError(
                f'Empty category {code}'
            )
 
        times[str(code)] = stamp
 
        for player_id, pair in rows.items():
            result.setdefault(
                player_id, {}
            )[label] = pair
 
        elapsed = time.perf_counter() - start
 
        print(
            f"Completed type={code}: "
            f"{len(rows)} players "
            f"in {elapsed:.2f}s",
            flush=True
        )
 
    print(
        f"All downloads completed: "
        f"{len(result)} unique players",
        flush=True
    )
 
    return result, times

def collect_players(session, base_url):

    url = base_url.rstrip("/") + "/api/players.xml"

    response = session.get(
        url,
        timeout=(10, 60)
    )

    response.raise_for_status()

    root = ET.fromstring(response.content)

    players = {}

    for player in root.findall("player"):

        player_id = int(player.attrib["id"])

        players[player_id] = {
            "name": player.attrib.get("name"),
            "alliance_id": player.attrib.get("alliance"),
            "status": player.attrib.get("status")
        }

    print(
        f"Player information retrieved: {len(players)}",
        flush=True
    )

    return players

def persist(conn, universe, slot, data, times):

    import time
    from psycopg.types.json import Jsonb

    start = time.perf_counter()

    universe_id = universe["id"]

    print(
        f"[{universe_id}] Starting database persistence "
        f"for {len(data)} players",
        flush=True
    )

    with conn.transaction():

        with conn.cursor() as cur:

            # -----------------------------------------
            # 1. Register universe
            # -----------------------------------------

            cur.execute("""
                INSERT INTO universes (
                    id,
                    name,
                    base_url
                )
                VALUES (%s, %s, %s)

                ON CONFLICT (id)
                DO UPDATE SET
                    name = EXCLUDED.name,
                    base_url = EXCLUDED.base_url
            """, (
                universe_id,
                universe["name"],
                universe["base_url"]
            ))

            # -----------------------------------------
            # 2. Prevent duplicate hourly collection
            # -----------------------------------------

            cur.execute("""
                SELECT id
                FROM runs
                WHERE universe_id = %s
                  AND slot = %s
            """, (
                universe_id,
                slot
            ))

            if cur.fetchone():

                print(
                    f"[{universe_id}] "
                    f"Collection already exists",
                    flush=True
                )

                return 0

            # -----------------------------------------
            # 3. Create temporary staging table
            # -----------------------------------------

            cur.execute("""
                CREATE TEMP TABLE staging_players (
                    player_id BIGINT PRIMARY KEY,
                    scores JSONB NOT NULL
                ) ON COMMIT DROP
            """)

            # -----------------------------------------
            # 4. Bulk upload using PostgreSQL COPY
            # -----------------------------------------

            copy_start = time.perf_counter()

            with cur.copy("""
                COPY staging_players (
                    player_id,
                    scores
                )
                FROM STDIN
            """) as copy:

                for player_id, scores in data.items():

                    copy.write_row((
                        player_id,
                        Jsonb(scores)
                    ))

            print(
                f"[{universe_id}] COPY completed: "
                f"{len(data)} players in "
                f"{time.perf_counter() - copy_start:.2f}s",
                flush=True
            )

            # -----------------------------------------
            # 5. Bulk upsert players
            # -----------------------------------------

            cur.execute("""
                INSERT INTO players (
                    universe_id,
                    player_id,
                    last_seen
                )

                SELECT
                    %s,
                    player_id,
                    %s
                FROM staging_players

                ON CONFLICT (
                    universe_id,
                    player_id
                )

                DO UPDATE SET
                    last_seen = EXCLUDED.last_seen
            """, (
                universe_id,
                slot
            ))

            print(
                f"[{universe_id}] "
                f"Player records updated",
                flush=True
            )

            # -----------------------------------------
            # 6. Identify changed players
            # -----------------------------------------

            cur.execute("""
                CREATE TEMP TABLE staging_changes
                ON COMMIT DROP
                AS

                SELECT
                    s.player_id,
                    s.scores

                FROM staging_players s

                LEFT JOIN LATERAL (

                    SELECT h.scores

                    FROM history h

                    WHERE h.universe_id = %s
                      AND h.player_id = s.player_id

                    ORDER BY h.slot DESC

                    LIMIT 1

                ) previous ON TRUE

                WHERE previous.scores IS DISTINCT FROM s.scores
            """, (
                universe_id,
            ))

            cur.execute("""
                SELECT COUNT(*)
                FROM staging_changes
            """)

            changed_count = cur.fetchone()[0]

            print(
                f"[{universe_id}] "
                f"Changed players: {changed_count}",
                flush=True
            )

            # -----------------------------------------
            # 7. Register collection run
            # -----------------------------------------

            cur.execute("""
                INSERT INTO runs (
                    universe_id,
                    slot,
                    source_times,
                    player_count,
                    changed_count
                )

                VALUES (
                    %s,
                    %s,
                    %s,
                    %s,
                    %s
                )

                RETURNING id
            """, (
                universe_id,
                slot,
                Jsonb(times),
                len(data),
                changed_count
            ))

            run_id = cur.fetchone()[0]

            # -----------------------------------------
            # 8. Bulk insert changed history
            # -----------------------------------------

            cur.execute("""
                INSERT INTO history (
                    universe_id,
                    player_id,
                    slot,
                    run_id,
                    scores
                )

                SELECT
                    %s,
                    player_id,
                    %s,
                    %s,
                    scores

                FROM staging_changes
            """, (
                universe_id,
                slot,
                run_id
            ))

            print(
                f"[{universe_id}] "
                f"Historical records inserted",
                flush=True
            )

    # Transaction committed successfully

    elapsed = time.perf_counter() - start

    print(
        f"[{universe_id}] "
        f"Persistence completed in {elapsed:.2f}s",
        flush=True
    )

    return changed_count

def main():
    import psycopg
    import requests
    if not os.getenv('DATABASE_URL'):
        raise SystemExit('DATABASE_URL is missing')
    universes=json.loads(Path('config/universes.json').read_text())
    slot=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)
    errors=[]
    with psycopg.connect(os.environ['DATABASE_URL'],autocommit=True,connect_timeout=15) as conn:
        conn.execute(Path('sql/schema.sql').read_text())
        with requests.Session() as session:
            session.headers['User-Agent']='ogame-history/1.0'
            for universe in universes:
                if not universe.get('enabled',True):
                    continue
                try:
                    data,times=collect(session,universe['base_url'])
                    changed=persist(conn,universe,slot,data,times)
                    print(f"{universe['id']}: players={len(data)}, changed={changed}")
                except Exception as exc:
                    errors.append(universe['id'])
                    print(f"ERROR {universe['id']}: {exc}")
    if errors:
        raise SystemExit('Failed: '+', '.join(errors))
if __name__=='__main__':
    main()
