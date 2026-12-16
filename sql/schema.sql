CREATE TABLE IF NOT EXISTS universes (id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS players (universe_id TEXT NOT NULL REFERENCES universes(id), player_id BIGINT NOT NULL, last_seen TIMESTAMPTZ NOT NULL, PRIMARY KEY(universe_id,player_id));
CREATE TABLE IF NOT EXISTS runs (id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY, universe_id TEXT NOT NULL REFERENCES universes(id), slot TIMESTAMPTZ NOT NULL, source_times JSONB NOT NULL, player_count INTEGER NOT NULL, changed_count INTEGER NOT NULL, UNIQUE(universe_id,slot));
CREATE TABLE IF NOT EXISTS history (universe_id TEXT NOT NULL, player_id BIGINT NOT NULL, slot TIMESTAMPTZ NOT NULL, run_id BIGINT NOT NULL REFERENCES runs(id), scores JSONB NOT NULL, PRIMARY KEY(universe_id,player_id,slot), FOREIGN KEY(universe_id,player_id) REFERENCES players(universe_id,player_id));
CREATE INDEX IF NOT EXISTS history_latest ON history(universe_id,player_id,slot DESC);
