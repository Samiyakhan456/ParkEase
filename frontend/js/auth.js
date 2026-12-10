// Signing in (spec 15.1, AUTH-F3/F4). The short-lived access token is kept in localStorage so
// every tab shares it; the refresh token is an HttpOnly cookie the browser sends only to
// /api/v1/auth, so scripts never see it. Refreshing is serialised across tabs with
// navigator.locks: the API rotates the refresh token on every use and treats a reused one as
// theft (it then signs the account out everywhere), so two tabs must never refresh at once.

const STORE_KEY = 'parkease.session';
const LOCK_NAME = 'parkease-refresh';
const EARLY_MS = 30_000; // refresh this long before the token expires

function read() {
  try {
    const stored = JSON.parse(localStorage.getItem(STORE_KEY) || 'null');
    return stored && typeof stored.token === 'string' ? stored : null;
  } catch {
    return null; // storage switched off or damaged: treated as signed out
  }
}

function fresh(stored) {
  return Boolean(stored) && stored.expiresAt - EARLY_MS > Date.now();
}

export function saveSession(tokenResponse) {
  const stored = {
    token: tokenResponse.access_token,
    expiresAt: Date.now() + tokenResponse.expires_in * 1000,
    user: { id: tokenResponse.user.id, name: tokenResponse.user.name, roles: tokenResponse.user.roles },
  };
  try {
    localStorage.setItem(STORE_KEY, JSON.stringify(stored));
  } catch {
    // Storage switched off: this page still works until it is closed.
  }
  return stored;
}

export function clearSession() {
  try {
    localStorage.removeItem(STORE_KEY);
  } catch {
    // Nothing stored.
  }
}

// The signed-in user ({id, name, roles}) as last seen, or null. The server decides; this only
// chooses what the page shows.
export function signedInUser() {
  const stored = read();
  return stored ? stored.user : null;
}

async function post(path) {
  const response = await fetch(`/api/v1${path}`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { Accept: 'application/json' },
  });
  const body = await response.json().catch(() => null);
  return { status: response.status, body };
}

// A new access token from the refresh cookie, unless another tab got one meanwhile. Null when
// the sign-in has ended (the stored session is then cleared).
export async function refreshAccessToken(staleToken = null) {
  const run = async () => {
    const current = read();
    if (current && current.token !== staleToken && fresh(current)) return current.token;
    let result;
    try {
      result = await post('/auth/refresh');
    } catch {
      return null; // offline: keep the stored session for later
    }
    if (result.status === 200 && result.body) return saveSession(result.body).token;
    if (result.status === 401) clearSession();
    return null;
  };
  if (navigator.locks && typeof navigator.locks.request === 'function') {
    return navigator.locks.request(LOCK_NAME, run);
  }
  return run();
}

// A usable access token, refreshed if it is about to expire; null when signed out.
export async function accessToken() {
  const stored = read();
  if (!stored) return null;
  if (fresh(stored)) return stored.token;
  return refreshAccessToken(stored.token);
}

export async function signOut() {
  try {
    await post('/auth/logout'); // revokes the refresh token and clears its cookie
  } finally {
    clearSession();
  }
}

// Where to go after signing in: only a path on this site (never another origin).
export function safeNext(value, fallback = '/search.html') {
  if (!value || !value.startsWith('/') || value.startsWith('//') || value.includes('\\')) {
    return fallback;
  }
  return value;
}

export function loginUrl(next = window.location.pathname + window.location.search) {
  return `/login.html?next=${encodeURIComponent(next)}`;
}
