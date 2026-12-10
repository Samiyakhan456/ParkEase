// Fetch wrapper for the ParkEase API (spec 15.1).
// Every failure becomes an ApiError carrying the API's error envelope
// ({"error": {"code", "message", "details", "request_id"}}), so pages can show `message`.
// Sign-in (bearer token, refresh, Idempotency-Key) arrives with the account pages.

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

async function send(url, init) {
  let response;
  try {
    response = await fetch(url, { ...init, credentials: 'same-origin' });
  } catch (error) {
    if (error.name === 'AbortError') throw error;
    throw new ApiError({
      code: 'NETWORK_ERROR',
      message: 'We could not reach ParkEase. Check your connection and try again.',
      status: 0,
    });
  }
  let body = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) {
    const error = body && body.error ? body.error : {};
    throw new ApiError({
      code: error.code || 'UNEXPECTED_ERROR',
      message: error.message || `Something went wrong (${response.status}). Please try again.`,
      status: response.status,
      details: error.details || {},
      requestId: error.request_id || response.headers.get('X-Request-ID'),
    });
  }
  return body;
}

export async function apiGet(path, params = {}, { signal, searchSession = false } = {}) {
  const headers = { Accept: 'application/json' };
  if (searchSession) {
    const id = searchSessionId();
    if (id) headers['X-Search-Session'] = id;
  }
  return send(buildUrl(path, params), { headers, signal });
}

// For public calls such as /bookings/quote; signed-in calls arrive with the account pages.
export async function apiPost(path, body, { signal } = {}) {
  return send(buildUrl(path, {}), {
    method: 'POST',
    headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
    signal,
  });
}
