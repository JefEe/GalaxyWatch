const fs = require('fs');
const { Client } = require('pg');
const { XMLParser } = require('fast-xml-parser');

const DEFAULT_HOURS = Number(process.env.HOURS || 48);

const sql = `
WITH bounds AS (
  SELECT max(slot) AS end_at, max(slot) - make_interval(hours => $2) AS start_at
  FROM history WHERE universe_id = $1
),
data AS (
  SELECT player_id, slot, (scores::jsonb->'total'->>0)::numeric AS points
  FROM history WHERE universe_id = $1
),
changes AS (
  SELECT player_id, slot, points,
         points - lag(points) OVER (PARTITION BY player_id ORDER BY slot) AS diff
  FROM data
),
summary AS (
  SELECT player_id,
         (array_agg(points ORDER BY slot DESC))[1] AS points,
         max(slot) FILTER (WHERE diff > 0) AS last_increase,
         min(slot) AS first_seen
  FROM changes GROUP BY player_id
)
SELECT s.player_id, s.points,
       floor(extract(epoch FROM b.end_at - coalesce(s.last_increase, s.first_seen)) / 3600)::int AS idle,
       s.last_increase IS NULL AS at_least
FROM summary s CROSS JOIN bounds b
WHERE coalesce(s.last_increase, s.first_seen) <= b.start_at
ORDER BY s.points DESC`;

const parser = new XMLParser({
  ignoreAttributes: false,
  attributeNamePrefix: '',
  isArray: name => name === 'player' || name === 'planet'
});

async function loadXml(baseUrl, file) {
  const res = await fetch(`${baseUrl.replace(/\/+$/, '')}/api/${file}`);
  if (!res.ok) throw new Error(`${file}: HTTP ${res.status}`);
  return parser.parse(await res.text());
}

// One query per universe over a single connection, closed before the XML downloads
async function queryAll(universes) {
  const db = new Client({ connectionString: process.env.DATABASE_URL });
  await db.connect();
  const results = new Map();
  try {
    for (const u of universes) {
      const { rows } = await db.query(sql, [u.id, u.hours ?? DEFAULT_HOURS]);
      results.set(u.id, rows);
    }
  } finally {
    await db.end();
  }
  return results;
}

async function writeReport(u, rows) {
  const hours = u.hours ?? DEFAULT_HOURS;
  const players = new Map(
    (await loadXml(u.base_url, 'players.xml')).players.player.map(p => [p.id, p]));

  const planets = new Map();
  for (const p of (await loadXml(u.base_url, 'universe.xml')).universe.planet) {
    if (!planets.has(p.player)) planets.set(p.player, []);
    planets.get(p.player).push(p.coords);
  }

  const lines = [
    `# ${u.name} - no points gained for ${hours}+ hours - created ${new Date().toISOString()}`,
    'player_id\tname\tstatus\tpoints\thours_without_gain\tplanets'
  ];

  for (const r of rows) {
    const id = String(r.player_id);
    const p = players.get(id);
    const status = p?.status ?? '';
    if (status.includes('v')) continue;   // skip vacation mode

    const coords = (planets.get(id) ?? [])
      .sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    const idle = r.idle > hours ? `${r.at_least ? '>=' : ''}${r.idle}` : '';

    lines.push([id, p?.name ?? '(unknown)', status, r.points, idle,
                coords.join(', ')].join('\t'));
  }

  fs.writeFileSync(`output/${u.id}.txt`, lines.join('\n') + '\n');
}

async function main() {
  const universes = JSON.parse(fs.readFileSync('config/universes.json', 'utf8'))
    .filter(u => u.enabled && (!process.env.UNIVERSE || u.id === process.env.UNIVERSE))
    .map(u => ({ ...u, hours: Number(process.env.HOURS_OVERRIDE) || u.hours }));
  const results = await queryAll(universes);
  fs.mkdirSync('output', { recursive: true });

  for (const u of universes) {
    try {
      await writeReport(u, results.get(u.id));
      console.log(`${u.id}: done`);
    } catch (err) {
      console.error(`${u.id}:`, err);
      process.exitCode = 1;   // carry on with the other universes
    }
  }
}

main().catch(err => { console.error(err); process.exit(1); });
