// Fetch wrapper for the ParkEase API (spec 15.1).
// Every failure becomes an ApiError carrying the API's error envelope
// ({"error": {"code", "message", "details", "request_id"}}), so pages can show `message`.
// Signed-in calls (apiAuthed) send the access token and refresh it once if it has expired.
import { accessToken, refreshAccessToken } from './auth.js';

const BASE = '/api/v1';
const SEARCH_SESSION_KEY = 'parkease.search-session';

export class ApiError extends Error {
  constructor({ code, message, status, details = {}, requestId = null }) {
    super(message);
    this.name = 'ApiError';
    this.code = code;
    this.status = status;
    this.details = details;
    this.requestId = requestId;
  }
}

// One id per browser tab, so search analytics can group a session's searches (GEO-R2).
function searchSessionId() {
  try {
    let id = sessionStorage.getItem(SEARCH_SESSION_KEY);
    if (!id && typeof crypto.randomUUID === 'function') {
      id = crypto.randomUUID();
      sessionStorage.setItem(SEARCH_SESSION_KEY, id);
    }
    return id;
  } catch {
    return null; // storage switched off: search still works, just without a session id
  }
}

function buildUrl(path, params) {
  const url = new URL(BASE + path, window.location.origin);
  for (const [name, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue;
    for (const item of Array.isArray(value) ? value : [value]) {
      url.searchParams.append(name, String(item));
    }
  }
  return url;
}

async function request(url, init) {
  try {
    return await fetch(url, { ...init, credentials: 'same-origin' });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new ApiError({
      code: 'NETWORK_ERROR',
      message: 'We could not reach ParkEase. Check your connection and try again.',
      status: 0,
    });
  }
}

function failure(response, body) {
  const error = body && body.error ? body.error : {};
  return new ApiError({
    code: error.code || 'UNEXPECTED_ERROR',
    message: error.message || `Something went wrong (${response.status}). Please try again.`,
    status: response.status,
    details: error.details || {},
    requestId: error.request_id || response.headers.get('X-Request-ID'),
  });
}

async function send(url, init) {
  const response = await request(url, init);
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) throw failure(response, body);
  return body;
}

// `headers` may add a header the call needs, such as the scanner page's X-Scanner-Key.
export async function apiGet(path, params = {}, { signal, searchSession = false, headers: extra = {} } = {}) {
  const headers = { ...extra, Accept: 'application/json' };
  if (searchSession) {
    const id = searchSessionId();
    if (id) headers['X-Search-Session'] = id;
  }
  return send(buildUrl(path, params), { headers, signal });
}

// For calls without a sign-in, such as /bookings/quote, /auth/login and /access/scan.
export async function apiPost(path, body, { signal, headers = {} } = {}) {
  return send(buildUrl(path, {}), {
    method: 'POST',
    headers: { ...headers, Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
}

function signInNeeded() {
  return new ApiError({ code: 'UNAUTHENTICATED', message: 'Please log in to continue.', status: 401 });
}

// A signed-in call. `headers` may add an Idempotency-Key. A FormData `body` is sent as a
// multipart upload (photos, documents); anything else as JSON. Throws ApiError 401 when the
// visitor is not signed in (or their sign-in has ended), so pages can send them to log in.
export async function apiAuthed(method, path, { body, params = {}, headers = {}, signal, searchSession = false } = {}) {
  let token = await accessToken();
  if (!token) throw signInNeeded();
  const session = searchSession ? searchSessionId() : null;
  const upload = body instanceof FormData; // the browser sets the multipart boundary
  const attempt = (bearer) => send(buildUrl(path, params), {
    method,
    headers: {
      Accept: 'application/json',
      ...(body === undefined || upload ? {} : { 'Content-Type': 'application/json' }),
      ...(session ? { 'X-Search-Session': session } : {}),
      ...headers,
      Authorization: `Bearer ${bearer}`,
    },
    body: body === undefined || upload ? body : JSON.stringify(body),
    signal,
  });
  try {
    return await attempt(token);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
    token = await refreshAccessToken(token); // expired early, or revoked
    if (!token) throw signInNeeded();
    return attempt(token);
  }
}

// A random key for an Idempotency-Key header (spec 10): the same key on a retry means the
// server does the work once.
export function newIdempotencyKey() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}

// A signed-in file download, such as an admin opening a host's document (audited by the
// server). Resolves with the file as a Blob and the name the server gave it.
export async function apiDownload(path) {
  let token = await accessToken();
  if (!token) throw signInNeeded();
  const attempt = async (bearer) => {
    const response = await request(buildUrl(path, {}), { headers: { Authorization: `Bearer ${bearer}` } });
    if (!response.ok) {
      let body = null;
      try {
        body = await response.json();
      } catch {
        body = null;
      }
      throw failure(response, body);
    }
    const disposition = response.headers.get('Content-Disposition') || '';
    const named = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(disposition);
    return { blob: await response.blob(), filename: named ? decodeURIComponent(named[1]) : 'document' };
  };
  try {
    return await attempt(token);
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 401) throw error;
    token = await refreshAccessToken(token);
    if (!token) throw signInNeeded();
    return attempt(token);
  }
}
