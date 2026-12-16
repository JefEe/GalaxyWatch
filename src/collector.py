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

def persist(conn, universe, slot, data, times):
    with conn.transaction():
        with conn.cursor() as cur:
            cur.execute('INSERT INTO universes(id,name,base_url) VALUES (%s,%s,%s) ON CONFLICT(id) DO UPDATE SET name=excluded.name,base_url=excluded.base_url',(universe['id'],universe['name'],universe['base_url']))
            cur.execute('SELECT 1 FROM runs WHERE universe_id=%s AND slot=%s',(universe['id'],slot))
            if cur.fetchone():
                return 0
            cur.execute('SELECT DISTINCT ON (player_id) player_id,scores FROM history WHERE universe_id=%s ORDER BY player_id,slot DESC',(universe['id'],))
            previous = dict(cur.fetchall())
            changed = [(pid,stats) for pid,stats in data.items() if previous.get(pid)!=stats]
            cur.execute('INSERT INTO runs(universe_id,slot,source_times,player_count,changed_count) VALUES (%s,%s,%s::jsonb,%s,%s) RETURNING id',(universe['id'],slot,json.dumps(times),len(data),len(changed)))
            run_id=cur.fetchone()[0]
            for pid in data:
                cur.execute('INSERT INTO players(universe_id,player_id,last_seen) VALUES (%s,%s,%s) ON CONFLICT(universe_id,player_id) DO UPDATE SET last_seen=excluded.last_seen',(universe['id'],pid,slot))
            for pid,stats in changed:
                cur.execute('INSERT INTO history(universe_id,player_id,slot,run_id,scores) VALUES (%s,%s,%s,%s,%s::jsonb)',(universe['id'],pid,slot,run_id,json.dumps(stats)))
    return len(changed)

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
