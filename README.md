# OGame history collector

Hourly GitHub Actions + Python + Neon PostgreSQL. One row per changed player state, with a separate record for every successful hourly universe collection. No database is committed to Git.

## Setup
1. Rotate the Neon password previously shared in chat.
2. Create a GitHub repository and upload these files, preserving `.github/workflows/collect.yml`.
3. GitHub > Settings > Secrets and variables > Actions: create `DATABASE_URL` with your **new direct Neon PostgreSQL connection URL**.
4. Edit `config/universes.json` to add more universes. IDs must be unique across locales and server numbers.
5. GitHub > Actions > OGame hourly collection > Run workflow. It creates the schema automatically and collects the first data.
6. Check results in Neon SQL Editor:

```sql
SELECT * FROM runs ORDER BY slot DESC LIMIT 10;
SELECT universe_id,player_id,slot,scores FROM history ORDER BY slot DESC LIMIT 10;
```

## Run locally

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
# export DATABASE_URL securely in your terminal
python -m src.collector
npm run build
```

## Schema and semantics
- `universes`: configured server identity.
- `players`: player IDs scoped to universe and last observed time.
- `runs`: one successful collection per universe per UTC hour, with source timestamps.
- `history`: JSONB object containing scores and ranking positions for all seven categories, inserted only when different from the latest stored state. Each metric is `[points, rank]`.
- Missing metric means absent from that category response, not zero.
- `type=3` represents military points, not necessarily only fleet-built points. Confirm `type=7` availability on your universe.
- Scheduled GitHub runs are best-effort and can be delayed or skipped. A rerun in the same UTC hour is ignored.
- For a larger number of universes, replace per-player SQL inserts with batch operations.

## Historical reconstruction

```sql
SELECT DISTINCT ON (player_id) player_id,scores,slot
FROM history
WHERE universe_id='en-279' AND slot <= now()
ORDER BY player_id,slot DESC;
```

The database is not deployed or connected by the offline tests. Test a real workflow run after configuring the GitHub secret.
