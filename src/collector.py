import json
import logging
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import psycopg
import requests
from psycopg.types.json import Jsonb

TYPES = {0: 'total', 1: 'economy', 2: 'research', 3: 'military',
         4: 'destroyed', 6: 'lost', 7: 'lifeform'}
LOG = logging.getLogger('GalaxyWatch')


def validate_url(base_url):
    parsed = urlparse(base_url)
    if (parsed.scheme != 'https' or not parsed.hostname
            or not parsed.hostname.endswith('.ogame.gameforge.com')
            or parsed.username or parsed.password or parsed.port
            or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError(f'Invalid OGame server URL: {base_url}')


def request_xml(session, url, **kwargs):
    response = session.get(url, timeout=(10, 30), **kwargs)
    response.raise_for_status()
    return ET.fromstring(response.content)


def collect(session, base_url):
    validate_url(base_url)
    scores, source_times = {}, {}
    for code, label in TYPES.items():
        started = time.perf_counter()
        root = request_xml(session, base_url.rstrip('/') + '/api/highscore.xml',
                           params={'category': 1, 'type': code})
        rows = 0
        for player in root.iter('player'):
            a = player.attrib
            if {'id', 'score', 'position'} <= a.keys():
                scores.setdefault(int(a['id']), {})[label] = [int(a['score']), int(a['position'])]
                rows += 1
        if not rows:
            raise ValueError(f'Empty highscore type={code} from {base_url}')
        source_times[str(code)] = root.attrib.get('timestamp')
        LOG.info('type=%s %s: %s players in %.2fs', code, label, rows,
                 time.perf_counter() - started)
    return scores, source_times


def collect_players(session, base_url):
    validate_url(base_url)
    root = request_xml(session, base_url.rstrip('/') + '/api/players.xml')
    players = {}
    for element in root.iter('player'):
        a = element.attrib
        if 'id' not in a:
            continue
        alliance = a.get('alliance')
        players[int(a['id'])] = {
            'name': a.get('name'),
            'alliance_id': int(alliance) if alliance else None,
            'status': a.get('status'),
        }
    if not players:
        raise ValueError(f'Empty players.xml from {base_url}')
    LOG.info('players.xml: %s identities', len(players))
    return players


def initialize_database(conn):
    # Existing schema is retained, including its current indexes and constraints.
    schema = Path('sql/schema.sql').read_text(encoding='utf-8')
    with conn.transaction():
        conn.execute(schema)
        conn.execute('ALTER TABLE players ADD COLUMN IF NOT EXISTS player_name TEXT')
        conn.execute('ALTER TABLE players ADD COLUMN IF NOT EXISTS alliance_id BIGINT')
        conn.execute('ALTER TABLE players ADD COLUMN IF NOT EXISTS status TEXT')
        conn.execute('''CREATE TABLE IF NOT EXISTS player_identity_history (
            universe_id TEXT NOT NULL,
            player_id BIGINT NOT NULL,
            changed_at TIMESTAMPTZ NOT NULL,
            player_name TEXT,
            alliance_id BIGINT,
            status TEXT,
            PRIMARY KEY (universe_id, player_id, changed_at),
            FOREIGN KEY (universe_id, player_id)
                REFERENCES players(universe_id, player_id)
        )''')
        conn.execute('''CREATE INDEX IF NOT EXISTS identity_history_latest
            ON player_identity_history(universe_id, player_id, changed_at DESC)''')
    LOG.info('Database schema ready')


def persist(conn, universe, slot, scores, source_times, player_info):
    """Stage via COPY, then set-based upserts and change-only history in one transaction."""
    started = time.perf_counter()
    uid = universe['id']
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute('''INSERT INTO universes(id, name, base_url)
                VALUES (%s,%s,%s) ON CONFLICT(id) DO UPDATE SET
                name=EXCLUDED.name, base_url=EXCLUDED.base_url''',
                (uid, universe['name'], universe['base_url']))
            # Idempotent for workflow retries in the same UTC hour.
            cur.execute('SELECT id FROM runs WHERE universe_id=%s AND slot=%s', (uid, slot))
            if cur.fetchone():
                LOG.info('%s: already collected this UTC hour', uid)
                return 0

            cur.execute('''CREATE TEMP TABLE gw_stage (
                player_id BIGINT PRIMARY KEY, scores JSONB NOT NULL,
                player_name TEXT, alliance_id BIGINT, status TEXT,
                has_identity BOOLEAN NOT NULL
            ) ON COMMIT DROP''')
            with cur.copy('''COPY gw_stage
                (player_id,scores,player_name,alliance_id,status,has_identity)
                FROM STDIN''') as copy:
                for pid, values in scores.items():
                    info = player_info.get(pid)
                    copy.write_row((pid, Jsonb(values),
                                    info.get('name') if info else None,
                                    info.get('alliance_id') if info else None,
                                    info.get('status') if info else None,
                                    info is not None))
            LOG.info('%s: staged %s players in %.2fs', uid, len(scores),
                     time.perf_counter() - started)

            # Detect identity changes BEFORE overwriting current player details.
            cur.execute('''CREATE TEMP TABLE gw_identity_changes ON COMMIT DROP AS
                SELECT s.player_id,s.player_name,s.alliance_id,s.status
                FROM gw_stage s
                LEFT JOIN players p ON p.universe_id=%s AND p.player_id=s.player_id
                WHERE s.has_identity AND s.player_name IS NOT NULL
                  AND (p.player_id IS NULL OR
                    ROW(p.player_name,p.alliance_id,p.status) IS DISTINCT FROM
                    ROW(s.player_name,s.alliance_id,s.status))''', (uid,))

            cur.execute('''INSERT INTO players
                (universe_id,player_id,last_seen,player_name,alliance_id,status)
                SELECT %s,player_id,%s,player_name,alliance_id,status FROM gw_stage
                ON CONFLICT(universe_id,player_id) DO UPDATE SET
                    last_seen=EXCLUDED.last_seen,
                    player_name=CASE WHEN
                        (SELECT has_identity FROM gw_stage s
                         WHERE s.player_id=EXCLUDED.player_id)
                        THEN EXCLUDED.player_name ELSE players.player_name END,
                    alliance_id=CASE WHEN
                        (SELECT has_identity FROM gw_stage s
                         WHERE s.player_id=EXCLUDED.player_id)
                        THEN EXCLUDED.alliance_id ELSE players.alliance_id END,
                    status=CASE WHEN
                        (SELECT has_identity FROM gw_stage s
                         WHERE s.player_id=EXCLUDED.player_id)
                        THEN EXCLUDED.status ELSE players.status END''', (uid, slot))

            cur.execute('''CREATE TEMP TABLE gw_score_changes ON COMMIT DROP AS
                SELECT s.player_id,s.scores FROM gw_stage s
                LEFT JOIN LATERAL (
                    SELECT h.scores FROM history h
                    WHERE h.universe_id=%s AND h.player_id=s.player_id
                    ORDER BY h.slot DESC LIMIT 1
                ) prev ON TRUE
                WHERE prev.scores IS DISTINCT FROM s.scores''', (uid,))
            cur.execute('SELECT count(*) FROM gw_score_changes')
            changed = cur.fetchone()[0]
            cur.execute('''INSERT INTO runs
                (universe_id,slot,source_times,player_count,changed_count)
                VALUES (%s,%s,%s,%s,%s) RETURNING id''',
                (uid, slot, Jsonb(source_times), len(scores), changed))
            run_id = cur.fetchone()[0]
            cur.execute('''INSERT INTO history(universe_id,player_id,slot,run_id,scores)
                SELECT %s,player_id,%s,%s,scores FROM gw_score_changes''',
                (uid, slot, run_id))
            cur.execute('''INSERT INTO player_identity_history
                (universe_id,player_id,changed_at,player_name,alliance_id,status)
                SELECT %s,player_id,%s,player_name,alliance_id,status
                FROM gw_identity_changes''', (uid, slot))
            identity_changes = cur.rowcount
    LOG.info('%s: committed %s score changes, %s identity changes in %.2fs',
             uid, changed, identity_changes, time.perf_counter() - started)
    return changed


def main():
    database_url = os.getenv('DATABASE_URL')
    if not database_url:
        raise SystemExit('DATABASE_URL GitHub secret is missing')
    universes = json.loads(Path('config/universes.json').read_text(encoding='utf-8'))
    slot = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    failures = []
    with psycopg.connect(database_url, autocommit=True, connect_timeout=15) as conn:
        initialize_database(conn)
        with requests.Session() as session:
            session.headers['User-Agent'] = 'GalaxyWatch/1.0 (OGame public statistics)'
            for universe in universes:
                if not universe.get('enabled', True):
                    continue
                try:
                    LOG.info('Starting %s', universe['id'])
                    scores, source_times = collect(session, universe['base_url'])
                    identities = collect_players(session, universe['base_url'])
                    persist(conn, universe, slot, scores, source_times, identities)
                except Exception:
                    LOG.exception('Collection failed: %s', universe['id'])
                    failures.append(universe['id'])
    if failures:
        raise SystemExit('Failed universes: ' + ', '.join(failures))


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
