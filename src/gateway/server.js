import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import express from 'express';
import { createProxyMiddleware } from 'http-proxy-middleware';
import jwt from 'jsonwebtoken';
import swaggerUi from 'swagger-ui-express';

const PORT = Number(process.env.PORT ?? 8080);
const CATALOG_URL = process.env.CATALOG_URL ?? 'http://localhost:8000';
const PRESETS_URL = process.env.PRESETS_URL ?? 'http://localhost:3000';
const ASSISTANT_URL = process.env.ASSISTANT_URL ?? 'http://localhost:8001';
const JWT_SECRET = process.env.JWT_SECRET ?? 'dev-jwt-secret-change-me';
const INTERNAL_TOKEN = process.env.INTERNAL_TOKEN ?? 'dev-internal-token';
const TOKEN_LIFETIME = '8h';

const app = express();

/* ---------- Authentication ----------
 * The gateway is the only place that issues and checks JWTs.
 * For every request it removes any identity headers sent by the browser and, if the
 * token is valid, adds trusted ones (x-user-id, x-username) plus the internal token,
 * so the services know the request really comes from the gateway.
 */
const IDENTITY_HEADERS = ['x-user-id', 'x-username', 'x-internal-token'];

function isProtected(req) {
  const { method, path } = req;
  if (path.startsWith('/api/auth/')) return false;
  if (path.startsWith('/api/presets')) return method !== 'GET' || req.query.mine === 'true';
  if (path.startsWith('/api/songs/import')) return true;
  if (path.startsWith('/api/songs/')) return method === 'DELETE';
  if (path.startsWith('/api/assistant/suggest')) return true;
  if (path === '/api/seed') return true;
  return false;
}

app.use((req, res, next) => {
  for (const header of IDENTITY_HEADERS) delete req.headers[header];
  const auth = req.get('authorization') ?? '';
  if (auth.startsWith('Bearer ')) {
    try {
      const payload = jwt.verify(auth.slice(7), JWT_SECRET);
      req.user = { id: payload.sub, username: payload.username };
      req.headers['x-user-id'] = req.user.id;
      req.headers['x-username'] = req.user.username;
    } catch {
      return res.status(401).json({ error: 'Your session is not valid or has expired. Log in again.' });
    }
  }
  req.headers['x-internal-token'] = INTERNAL_TOKEN;
  if (isProtected(req) && !req.user) return res.status(401).json({ error: 'Log in first' });
  next();
});

const internalHeaders = (req) => ({
  'Content-Type': 'application/json',
  'x-internal-token': INTERNAL_TOKEN,
  ...(req.user ? { 'x-user-id': req.user.id, 'x-username': req.user.username } : {}),
});

async function authenticate(req, res, endpoint) {
  try {
    const response = await fetch(`${PRESETS_URL}/auth/${endpoint}`, {
      method: 'POST',
      headers: internalHeaders(req),
      body: JSON.stringify(req.body ?? {}),
    });
    const data = await response.json();
    if (!response.ok) return res.status(response.status).json(data);
    const token = jwt.sign({ sub: data.id, username: data.username }, JWT_SECRET, { expiresIn: TOKEN_LIFETIME });
    res.status(endpoint === 'register' ? 201 : 200).json({ token, user: data });
  } catch (error) {
    res.status(502).json({ error: `Service not reachable: ${error.code ?? error.message}` });
  }
}

app.post('/api/auth/register', express.json(), (req, res) => authenticate(req, res, 'register'));
app.post('/api/auth/login', express.json(), (req, res) => authenticate(req, res, 'login'));
app.get('/api/auth/me', (req, res) => (req.user ? res.json({ user: req.user }) : res.status(401).json({ error: 'Not logged in' })));

/* ---------- Routing to the services ---------- */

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
    const presetsResponse = await fetch(`${PRESETS_URL}/presets?song_id=${id}`, {
      method: 'DELETE',
      headers: internalHeaders(req),
    });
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

const post = async (url, headers) => {
  const response = await fetch(url, { method: 'POST', headers });
  if (!response.ok) throw new Error(`${url} answered ${response.status}`);
  return response.json();
};

app.post('/api/seed', async (req, res) => {
  try {
    const [songs, amps] = await Promise.all([
      post(`${CATALOG_URL}/songs/seed`),
      post(`${PRESETS_URL}/amps/seed`, internalHeaders(req)),
    ]);
    res.json({ songs, amps });
  } catch (error) {
    res.status(502).json({ error: error.message });
  }
});

/* ---------- API documentation (OpenAPI + Swagger UI) ---------- */

const openapi = JSON.parse(readFileSync(new URL('./openapi.json', import.meta.url), 'utf8'));
app.get('/openapi.json', (req, res) => res.json(openapi));
// After a successful login or register in /docs, the token is applied automatically (no copy and paste).
const swaggerOptions = {
  persistAuthorization: true,
  responseInterceptor: (response) => {
    if (/\/api\/auth\/(login|register)$/.test(response.url) && response.obj?.token) {
      window.ui.preauthorizeApiKey('bearerAuth', response.obj.token);
    }
    return response;
  },
};
app.use('/docs', swaggerUi.serve, swaggerUi.setup(openapi, { customSiteTitle: 'ToneAtlas API', swaggerOptions }));

const publicDir = fileURLToPath(new URL('./public', import.meta.url));
app.use(express.static(publicDir));

app.listen(PORT, () => {
  console.log(`Gateway listening on http://localhost:${PORT}`);
});
