// scanner/index.html (spec 15.6): the guard's gate scanner. It signs in with the device's
// scanner key (kept in sessionStorage only), reads passes with the camera (the browser's
// BarcodeDetector where it has one, otherwise the vendored jsQR) or from a pasted code, and
// shows the server's decision. Every scan sends a fresh request_id; a network retry repeats
// it, so the server answers a scan once however often it arrives (spec 12.2 step 1).
import { ApiError, apiAuthed, apiGet, apiPost } from '../api.js';
import { loginUrl, signedInUser } from '../auth.js';
import { VEHICLE_LABELS, formatPaise } from '../format.js';
import { TIME_ZONE, formatPeriod } from '../time.js';

const KEY_STORE = 'parkease.scanner-key';
const HISTORY_LIMIT = 20;
const COOLDOWN_MS = 1500; // controls rest briefly after each scan (accidental double taps)
const AWAY_MS = 3000; // the same pass is read again only after it was out of view this long
const FRAME_MS = 200; // how often the camera picture is checked for a code
const RETRIES = 2; // retries after a network failure, with the same request_id
const JSQR_SRC = '/vendor/jsqr/jsQR.js';

const $ = (selector) => document.querySelector(selector);
const dom = {
  device: $('[data-device]'),
  forget: $('[data-forget]'),
  signin: $('[data-signin]'),
  signinForm: $('[data-signin-form]'),
  key: $('[data-key]'),
  signinMessage: $('[data-signin-message]'),
  signinButton: $('[data-signin-button]'),
  scanner: $('[data-scanner]'),
  modes: [...document.querySelectorAll('[data-mode]')],
  viewfinder: $('[data-viewfinder]'),
  video: $('[data-video]'),
  cameraIdle: $('[data-camera-idle]'),
  cameraStart: $('[data-camera-start]'),
  cameraStop: $('[data-camera-stop]'),
  cameraStatus: $('[data-camera-status]'),
  pasteForm: $('[data-paste-form]'),
  paste: $('[data-paste]'),
  pasteButton: $('[data-paste-button]'),
  result: $('[data-result]'),
  resultWaiting: $('[data-result-waiting]'),
  resultPanel: $('[data-result-panel]'),
  verdict: $('[data-verdict]'),
  resultMessage: $('[data-result-message]'),
  resultFacts: $('[data-result-facts]'),
  resultLate: $('[data-result-late]'),
  override: $('[data-override]'),
  overrideOpen: $('[data-override-open]'),
  overrideNote: $('[data-override-note]'),
  overrideForm: $('[data-override-form]'),
  overrideReason: $('[data-override-reason]'),
  overrideMessage: $('[data-override-message]'),
  overrideSubmit: $('[data-override-submit]'),
  overrideCancel: $('[data-override-cancel]'),
  history: $('[data-history]'),
  historyEmpty: $('[data-history-empty]'),
};

const clockTime = new Intl.DateTimeFormat('en-IN', {
  timeZone: TIME_ZONE, hour: 'numeric', minute: '2-digit', second: '2-digit',
});

let scannerKey = '';
let device = null; // {device_id, device_name, gate_id, gate_name, listing_id, listing_title}
let busy = false;
let stream = null;
let detect = null;
let frameTimer = null;
let lastCode = '';
let lastSeenAt = 0;
let lastResult = null;

// ---------- small helpers ----------

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function wait(ms) {
  return new Promise((resolve) => { window.setTimeout(resolve, ms); });
}

function readKey() {
  try {
    return sessionStorage.getItem(KEY_STORE) || '';
  } catch {
    return '';
  }
}

function storeKey(value) {
  try {
    if (value) sessionStorage.setItem(KEY_STORE, value);
    else sessionStorage.removeItem(KEY_STORE);
  } catch {
    // Storage switched off: the key lasts until the page is closed.
  }
}

// A version 4 UUID for request_id (ScanRequest requires one).
function newRequestId() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function currentMode() {
  const checked = dom.modes.find((input) => input.checked);
  return checked ? checked.value : 'ENTRY';
}

function keyHeaders() {
  return { 'X-Scanner-Key': scannerKey };
}

// ---------- signing the device in ----------

function showSignin(message = '') {
  stopCamera();
  dom.scanner.hidden = true;
  dom.device.hidden = true;
  dom.forget.hidden = true;
  dom.signin.hidden = false;
  dom.signinMessage.textContent = message;
  dom.key.value = '';
  dom.key.focus();
}

function showScanner() {
  dom.signin.hidden = true;
  dom.scanner.hidden = false;
  dom.device.textContent = `${device.gate_name} · ${device.listing_title}`;
  dom.device.hidden = false;
  dom.forget.hidden = false;
}

async function signIn(key) {
  device = await apiGet('/access/device', {}, { headers: { 'X-Scanner-Key': key } });
  scannerKey = key;
  storeKey(key);
  showScanner();
}

function forgetDevice(message = '') {
  scannerKey = '';
  device = null;
  storeKey('');
  showSignin(message);
}

dom.signinForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const key = dom.key.value.trim();
  if (!key) {
    dom.signinMessage.textContent = 'Enter the scanner key.';
    dom.key.focus();
    return;
  }
  dom.signinButton.disabled = true;
  dom.signinMessage.textContent = '';
  try {
    await signIn(key);
    dom.key.value = '';
    dom.cameraStart.focus();
  } catch (error) {
    dom.signinMessage.textContent = error instanceof ApiError && error.status === 401
      ? 'That key is not valid, or it was switched off.'
      : error.message;
    dom.key.focus();
  } finally {
    dom.signinButton.disabled = false;
  }
});

dom.forget.addEventListener('click', () => forgetDevice());

// ---------- results ----------

function fact(list, label, value) {
  const row = element('div', 'result__fact');
  row.append(element('dt', '', label), element('dd', '', value));
  list.append(row);
}

function showPanel(state, verdict, message) {
  dom.resultWaiting.hidden = true;
  dom.resultPanel.hidden = false;
  dom.result.dataset.state = state;
  dom.verdict.textContent = verdict;
  dom.resultMessage.textContent = message;
  dom.resultFacts.replaceChildren();
  dom.resultLate.hidden = true;
}

function showDecision(result) {
  lastResult = result;
  const granted = result.access_granted;
  let message = result.message;
  if (result.duplicate) message += ' This scan was already answered: the answer is the same.';
  showPanel(granted ? 'granted' : 'denied', granted ? 'Access granted' : 'Access denied', message);
  const booking = result.booking;
  if (booking) {
    fact(dom.resultFacts, 'Reference', booking.reference);
    fact(dom.resultFacts, 'Space', booking.spot_title);
    fact(dom.resultFacts, 'Booked', formatPeriod(booking.start, booking.end));
    fact(dom.resultFacts, 'Vehicle', VEHICLE_LABELS[booking.vehicle_type] || booking.vehicle_type);
  }
  if (granted && result.late) {
    const minutes = Number(result.late.minutes);
    dom.resultLate.textContent = result.late.fee_paise > 0
      ? `Overstay: ${minutes} minutes past the grace period. Fee ${formatPaise(result.late.fee_paise)}, charged to the driver.`
      : 'On time: no overstay fee.';
    dom.resultLate.hidden = false;
  }
  resetOverride(!granted && Boolean(booking));
  addHistory(result);
  revealVerdict();
}

// On a phone the verdict sits below the camera: bring it into view if it is off-screen,
// scrolling no further than needed.
function revealVerdict() {
  const box = dom.verdict.getBoundingClientRect();
  if (box.bottom > window.innerHeight || box.top < 0) {
    dom.verdict.scrollIntoView({ block: 'nearest' });
  }
}

function showProblem(message) {
  lastResult = null;
  showPanel('problem', 'Not checked', message);
  resetOverride(false);
  revealVerdict();
}

function addHistory(result) {
  const item = element('li', `history__item history__item--${result.access_granted ? 'granted' : 'denied'}`);
  const action = result.action.replace('OVERRIDE_', '');
  item.append(
    element('span', 'history__time', clockTime.format(new Date())),
    element('span', 'history__action', action === 'ENTRY' ? 'Entry' : 'Exit'),
    element('span', 'history__verdict', result.access_granted ? 'Granted' : 'Denied'),
    element('span', 'history__detail', [
      result.booking ? result.booking.reference : '',
      result.action.startsWith('OVERRIDE_') ? 'override' : '',
      result.access_granted ? '' : result.message,
    ].filter(Boolean).join(' · ')),
  );
  dom.history.prepend(item);
  while (dom.history.children.length > HISTORY_LIMIT) dom.history.lastElementChild.remove();
  dom.historyEmpty.hidden = true;
}

// ---------- scanning ----------

function setBusy(value) {
  busy = value;
  dom.pasteButton.disabled = value;
  dom.viewfinder.classList.toggle('viewfinder--busy', value);
}

async function sendScan(token) {
  const body = { token, action: currentMode(), request_id: newRequestId() };
  for (let attempt = 0; ; attempt += 1) {
    try {
      return await apiPost('/access/scan', body, { headers: keyHeaders() });
    } catch (error) {
      if (error instanceof ApiError && error.code === 'NETWORK_ERROR' && attempt < RETRIES) {
        await wait(800);
        continue; // same request_id: the server answers it once
      }
      throw error;
    }
  }
}

async function submitScan(token) {
  if (busy || !token) return;
  setBusy(true);
  try {
    showDecision(await sendScan(token));
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      forgetDevice('This scanner key was switched off. Enter a new key to keep scanning.');
      return;
    }
    if (error instanceof ApiError && error.status === 422) {
      showProblem('This is not a valid ParkEase pass.');
    } else if (error instanceof ApiError && error.code === 'NETWORK_ERROR') {
      showProblem('No connection, so the pass was not checked. Scan it again.');
    } else {
      showProblem(error.message);
    }
  } finally {
    await wait(COOLDOWN_MS);
    setBusy(false);
  }
}

dom.pasteForm.addEventListener('submit', (event) => {
  event.preventDefault();
  const token = dom.paste.value.trim();
  if (!token) {
    dom.paste.focus();
    return;
  }
  submitScan(token);
});

// ---------- the camera ----------

function cameraStatus(message) {
  dom.cameraStatus.textContent = message;
}

function loadJsQr() {
  if (window.jsQR) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = JSQR_SRC;
    script.addEventListener('load', () => resolve());
    script.addEventListener('error', () => reject(new Error('The QR reader did not load.')));
    document.head.append(script);
  });
}

// A function that finds a QR code in the video's current picture (its text, or null).
async function makeDetector() {
  if ('BarcodeDetector' in window) {
    try {
      const formats = await window.BarcodeDetector.getSupportedFormats();
      if (formats.includes('qr_code')) {
        const native = new window.BarcodeDetector({ formats: ['qr_code'] });
        return async (video) => {
          const codes = await native.detect(video);
          return codes.length ? codes[0].rawValue : null;
        };
      }
    } catch {
      // Fall back to jsQR below.
    }
  }
  await loadJsQr();
  const canvas = document.createElement('canvas');
  const context = canvas.getContext('2d', { willReadFrequently: true });
  return async (video) => {
    const scale = Math.min(1, 720 / Math.max(video.videoWidth, 1));
    const width = Math.round(video.videoWidth * scale);
    const height = Math.round(video.videoHeight * scale);
    if (!width || !height) return null;
    canvas.width = width;
    canvas.height = height;
    context.drawImage(video, 0, 0, width, height);
    const picture = context.getImageData(0, 0, width, height);
    const code = window.jsQR(picture.data, width, height, { inversionAttempts: 'dontInvert' });
    return code ? code.data : null;
  };
}

async function checkFrame() {
  frameTimer = null;
  if (!stream) return;
  if (!busy && dom.video.readyState >= 2) {
    try {
      const code = (await detect(dom.video) || '').trim();
      if (code) {
        // A pass held in view is sent once, not again every few seconds (which would turn a
        // granted entry into "already entered"). It is read again after leaving the frame.
        const fresh = code !== lastCode || Date.now() - lastSeenAt >= AWAY_MS;
        lastCode = code;
        lastSeenAt = Date.now();
        if (fresh) {
          await submitScan(code);
          lastSeenAt = Date.now();
        }
      }
    } catch {
      // A picture that cannot be read is skipped.
    }
  }
  if (stream) frameTimer = window.setTimeout(checkFrame, FRAME_MS);
}

function cameraProblem(error) {
  if (!error || !error.name) return 'The camera could not start. Type or paste the pass instead.';
  if (error.name === 'NotAllowedError') {
    return 'Camera permission was refused. Allow the camera for this site, or type or paste the pass instead.';
  }
  if (error.name === 'NotFoundError' || error.name === 'OverconstrainedError') {
    return 'No camera was found. Type or paste the pass instead.';
  }
  if (error.name === 'NotReadableError') {
    return 'Another app is using the camera. Close it, then start the camera again.';
  }
  return 'The camera could not start. Type or paste the pass instead.';
}

async function startCamera() {
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    cameraStatus('This browser cannot use the camera on this page (it needs a secure https address). Type or paste the pass instead.');
    return;
  }
  dom.cameraStart.disabled = true;
  cameraStatus('Starting the camera…');
  try {
    detect = detect || await makeDetector();
    stream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: { ideal: 'environment' } },
      audio: false,
    });
  } catch (error) {
    stream = null;
    dom.cameraStart.disabled = false;
    cameraStatus(cameraProblem(error));
    return;
  }
  dom.video.srcObject = stream;
  try {
    await dom.video.play();
  } catch {
    // Autoplay of a muted inline video is allowed; if not, frames are still read.
  }
  dom.cameraIdle.hidden = true;
  dom.cameraStop.hidden = false;
  dom.viewfinder.classList.add('viewfinder--live');
  cameraStatus('Point the camera at the pass.');
  checkFrame();
}

function stopCamera() {
  if (stream) for (const track of stream.getTracks()) track.stop();
  stream = null;
  window.clearTimeout(frameTimer);
  frameTimer = null;
  dom.video.srcObject = null;
  dom.viewfinder.classList.remove('viewfinder--live');
  dom.cameraIdle.hidden = false;
  dom.cameraStart.disabled = false;
  dom.cameraStop.hidden = true;
  cameraStatus('');
}

dom.cameraStart.addEventListener('click', startCamera);
dom.cameraStop.addEventListener('click', () => {
  stopCamera();
  dom.cameraStart.focus();
});
// The camera is let go while the tab is hidden; the guard starts it again on return.
document.addEventListener('visibilitychange', () => {
  if (document.hidden && stream) {
    stopCamera();
    cameraStatus('The camera stopped while this page was hidden.');
  }
});

// ---------- manual override (host or admin session) ----------

function resetOverride(show) {
  dom.override.hidden = !show;
  dom.overrideOpen.hidden = false;
  dom.overrideNote.hidden = true;
  dom.overrideForm.hidden = true;
  dom.overrideReason.value = '';
  dom.overrideMessage.textContent = '';
}

function overrideAction() {
  const action = lastResult ? lastResult.action.replace('OVERRIDE_', '') : currentMode();
  return action === 'EXIT' ? 'OVERRIDE_EXIT' : 'OVERRIDE_ENTRY';
}

function needLogin(text) {
  dom.overrideNote.replaceChildren(text, ' ');
  const link = element('a', 'scan-link', 'Log in as host');
  link.href = loginUrl();
  dom.overrideNote.append(link);
  dom.overrideNote.hidden = false;
}

dom.overrideOpen.addEventListener('click', () => {
  const user = signedInUser();
  const roles = user && Array.isArray(user.roles) ? user.roles : [];
  if (!roles.includes('HOST') && !roles.includes('ADMIN')) {
    needLogin('An override needs the parking\'s host or an admin logged in on this device.');
    return;
  }
  dom.overrideOpen.hidden = true;
  dom.overrideForm.hidden = false;
  dom.overrideSubmit.textContent = overrideAction() === 'OVERRIDE_EXIT'
    ? 'Let the car out'
    : 'Let the car in';
  dom.overrideReason.focus();
});

dom.overrideCancel.addEventListener('click', () => {
  resetOverride(true);
  dom.overrideOpen.focus();
});

dom.overrideForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  const reason = dom.overrideReason.value.trim();
  if (reason.length < 3) {
    dom.overrideMessage.textContent = 'Say why, in a few words.';
    dom.overrideReason.focus();
    return;
  }
  if (!lastResult || !lastResult.booking) return;
  dom.overrideSubmit.disabled = true;
  dom.overrideMessage.textContent = '';
  try {
    const result = await apiAuthed('POST', '/access/override', {
      body: {
        booking_id: lastResult.booking.id,
        action: overrideAction(),
        reason,
        gate_id: device.gate_id,
      },
    });
    showDecision(result);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      dom.overrideForm.hidden = true;
      needLogin('Your login has ended.');
    } else if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
      dom.overrideMessage.textContent = 'Only this parking\'s host or an admin can override here.';
    } else {
      dom.overrideMessage.textContent = error.message;
    }
  } finally {
    dom.overrideSubmit.disabled = false;
  }
});

// ---------- start ----------

async function start() {
  const stored = readKey();
  if (!stored) {
    showSignin();
    return;
  }
  try {
    await signIn(stored);
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) {
      forgetDevice('This scanner key was switched off. Enter a new key to keep scanning.');
    } else {
      showSignin(error.message);
    }
  }
}

start();
