import { fileURLToPath } from 'node:url';
import express from 'express';
import { createProxyMiddleware } from 'http-proxy-middleware';

const __filename = fileURLToPath(import.meta.url);
const PORT = Number(process.env.PORT ?? 8080);
const CATALOG_URL = process.env.CATALOG_URL ?? 'http://localhost:8000';
const PRESETS_URL = process.env.PRESETS_URL ?? 'http://localhost:3000';
const ASSISTANT_URL = process.env.ASSISTANT_URL ?? 'http://localhost:8001';

const app = express();

const proxy = (target, pathFilter, pathRewrite = { '^/api': '' }) =>
  createProxyMiddleware({
    target,
    pathFilter,
    changeOrigin: true,
    pathRewrite,
    on: {
      error: (error, req, res) => {
        res.writeHead(502, { 'Content-Type': 'application/json' });
        res.end(JSON.stringify({ error: `Service not reachable: ${error.code ?? error.message}` }));
      },
    },
  });

app.delete('/api/songs/:id', async (req, res) => {
  const { id } = req.params;
  if (!/^\d+$/.test(id)) return res.status(404).json({ error: 'Song not found' });
  try {
    const songResponse = await fetch(`${CATALOG_URL}/songs/${id}`, { method: 'DELETE' });
    if (songResponse.status === 404) return res.status(404).json({ error: 'Song not found' });
    if (!songResponse.ok) throw new Error(`catalog answered ${songResponse.status}`);
    const presetsResponse = await fetch(`${PRESETS_URL}/presets?song_id=${id}`, { method: 'DELETE' });
    if (!presetsResponse.ok) throw new Error(`song deleted, but presets answered ${presetsResponse.status}`);
    const { deleted } = await presetsResponse.json();
    res.json({ deleted_song: Number(id), deleted_presets: deleted });
  } catch (error) {
    res.status(502).json({ error: error.message });
  }
});

app.use(proxy(CATALOG_URL, '/api/songs'));
app.use(proxy(PRESETS_URL, ['/api/amps', '/api/presets']));
app.use(proxy(ASSISTANT_URL, '/api/assistant', { '^/api/assistant': '' }));

const check = async (url) => {
  try {
    const response = await fetch(`${url}/health`);
    return response.ok ? 'ok' : 'down';
  } catch {
    return 'down';
  }
};

app.get('/api/health', async (req, res) => {
  const [catalog, presets, assistant] = await Promise.all([check(CATALOG_URL), check(PRESETS_URL), check(ASSISTANT_URL)]);
  const allOk = catalog === 'ok' && presets === 'ok';
  res.status(allOk ? 200 : 503).json({ gateway: 'ok', catalog, presets, assistant });
});

const post = async (url) => {
  const response = await fetch(url, { method: 'POST' });
  if (!response.ok) throw new Error(`${url} answered ${response.status}`);
  return response.json();
};

app.post('/api/seed', async (req, res) => {
  try {
    const [songs, amps] = await Promise.all([
      post(`${CATALOG_URL}/songs/seed`),
      post(`${PRESETS_URL}/amps/seed`),
    ]);
    res.json({ songs, amps });
  } catch (error) {
    res.status(502).json({ error: error.message });
  }
});

const publicDir = fileURLToPath(new URL('./public', import.meta.url));
app.use(express.static(publicDir));

app.listen(PORT, () => {
  console.log(`Gateway listening on http://localhost:${PORT}`);
});