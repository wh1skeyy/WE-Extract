// WE-Extract frontend controller (vanilla ES2020+, no build step).
// Talks to the local backend over the /api contract; state lives in `state`.

'use strict';

/* Small DOM helpers ------------------------------------------------------ */
const $ = (id) => document.getElementById(id);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

/* Application state ------------------------------------------------------ */
const state = {
  config: null,            // last /api/config response
  items: [],               // all wallpapers from the last scan / load
  selected: new Set(),     // ids of wallpapers ticked for extraction
  typeFilter: 'all',       // all | video | scene | web | app
  search: '',
  sort: 'title',
  customPaths: [],         // paths added in this session
  jobActive: false,        // true from job start until the panel is closed
  jobTimer: null,          // setInterval id for job polling
  jobToken: 0,             // increments per job so stale polls are ignored
  jobOpener: null,         // element focused before the job panel opened
  activePolls: new Set(),  // every in-flight poll, so shutdown is clean
  jobLogSeq: 0,            // last seen log sequence for /api/jobs/:id?since=
  jobPollFailures: 0,      // consecutive poll failures for resilience
  jobId: null,
  renderToken: 0,          // increments per renderResults to cancel stale chunk renders
};

const WE_TOKEN = (() => {
  const m = document.querySelector('meta[name="we-token"]');
  return m ? (m.getAttribute('content') || '') : '';
})();

// API

/**
 * Fetch JSON from the backend. Throws on network errors or non-2xx responses.
 * @param {string} path  e.g. '/api/config'
 * @param {object|null} body  JSON body for POST requests
 * @param {number} timeoutMs  abort timeout (native dialogs need longer)
 */
async function api(path, body = null, timeoutMs = 30000) {
  const options = { method: body === null ? 'GET' : 'POST', headers: {} };
  if (WE_TOKEN) options.headers['X-WE-Token'] = WE_TOKEN;
  if (body !== null) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(path, { ...options, signal: controller.signal });
    if (!response.ok) {
      let detail = '';
      try { detail = (await response.json()).error || ''; } catch (_) { /* ignore */ }
      throw new Error(detail || `Request failed (${response.status} ${response.statusText})`);
    }
    if (response.status === 204) return null;
    return await response.json();
  } catch (err) {
    if (err.name === 'AbortError') throw new Error('The server did not respond in time.');
    if (err instanceof TypeError) throw new Error('Cannot reach the backend. Is the extractor running?');
    throw err;
  } finally {
    clearTimeout(timeout);
  }
}

function previewUrl(item) {
  if (!item || item.previewIndex == null) return null;
  const id = encodeURIComponent(item.id);
  const idx = encodeURIComponent(item.previewIndex);
  const token = WE_TOKEN ? `?token=${encodeURIComponent(WE_TOKEN)}` : '';
  return `/api/preview/${id}/${idx}${token}`;
}

// Toasts

function toast(message, kind = 'info', duration = 4500) {
  const container = $('toast-container');
  const node = el('div', `toast toast--${kind}`, message);
  node.setAttribute('role', kind === 'error' ? 'alert' : 'status');
  container.appendChild(node);
  setTimeout(() => {
    node.classList.add('is-leaving');
    setTimeout(() => node.remove(), 220);
  }, duration);
}

/** Turn unknown errors into a readable message and show it once. */
function showError(context, err) {
  console.error(context, err);
  toast(`${context}: ${err && err.message ? err.message : String(err)}`, 'error', 6500);
}

// Formatting utils

function formatBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
  const value = n / Math.pow(1024, i);
  return `${value >= 100 || i === 0 ? Math.round(value) : value.toFixed(1)} ${units[i]}`;
}

const TYPE_ICONS = { video: '▶', scene: '▣', web: '◈', application: '◇', app: '◇', unknown: '□' };
const KIND_LABELS = { video: 'VIDEO', pkg: 'PKG', tex: 'TEX', mpkg: 'MPKG' };
const TYPE_PILL_CLASS = { video: 'wallpaper-type--video', scene: 'wallpaper-type--scene', web: 'wallpaper-type--web', application: 'wallpaper-type--app', app: 'wallpaper-type--app' };

function typeLabel(type) {
  return type === 'application' ? 'App' : (type || 'unknown').charAt(0).toUpperCase() + String(type || 'unknown').slice(1);
}

// Config

/** Load (or reload) configuration and repaint the header + control panel. */
async function loadConfig() {
  try {
    const config = await api('/api/config');
    state.config = config;
    renderConfig();
    return config;
  } catch (err) {
    showError('Could not load configuration', err);
    return null;
  }
}

function renderConfig() {
  const config = state.config;
  if (!config) return;

  // Header badges
  const ffmpegBadge = $('ffmpeg-badge');
  const available = !!(config.ffmpeg && config.ffmpeg.available);
  ffmpegBadge.className = `badge ${available ? 'badge--success' : 'badge--danger'}`;
  ffmpegBadge.innerHTML = `<span class="dot" aria-hidden="true"></span>ffmpeg: ${available ? 'ready' : 'missing'}`;

  const paths = Array.isArray(config.steamPaths) ? config.steamPaths : [];
  const libraries = $('libraries-badge');
  libraries.innerHTML = `<span class="dot" aria-hidden="true"></span>${paths.length} ${paths.length === 1 ? 'library' : 'libraries'}`;

  const versionBadge = $('version-badge');
  if (config.version) {
    versionBadge.hidden = false;
    versionBadge.textContent = `v${config.version}`;
  }

  // Source checkboxes: config paths + any custom paths added this session
  const sources = $('sources-list');
  sources.replaceChildren();
  const allPaths = [...paths, ...state.customPaths];
  if (allPaths.length === 0) {
    sources.appendChild(el('p', 'muted small', 'No Steam libraries detected — add a folder below.'));
  } else {
    allPaths.forEach((path, index) => {
      const row = el('label', `source-row${index >= paths.length ? ' is-custom' : ''}`);
      const checkbox = el('input');
      checkbox.type = 'checkbox';
      checkbox.checked = true;
      checkbox.value = path;
      checkbox.dataset.sourcePath = path;
      row.appendChild(checkbox);
      const label = el('span', 'source-label');
      const parts = String(path).split(/[\\/]+/).filter(Boolean);
      label.appendChild(el('span', 'source-name', parts[parts.length - 1] || path));
      label.appendChild(el('span', 'source-path', path));
      row.appendChild(label);
      if (index >= paths.length) {
        const remove = el('button', 'remove-source', '×');
        remove.type = 'button';
        remove.title = 'Remove added path';
        remove.setAttribute('aria-label', `Remove ${path}`);
        remove.addEventListener('click', (event) => {
          event.preventDefault();
          state.customPaths = state.customPaths.filter((p) => p !== path);
          renderConfig();
        });
        row.appendChild(remove);
      }
      sources.appendChild(row);
    });
  }

  // Output folder
  if (config.outputDir && !$('output-dir-input').dataset.touched) {
    $('output-dir-input').value = config.outputDir;
  }

  // ffmpeg row
  const ffmpeg = config.ffmpeg || {};
  if (ffmpeg.path && !$('ffmpeg-path-input').dataset.touched) {
    $('ffmpeg-path-input').value = ffmpeg.path;
  }
  const shortVersion = ffmpeg.version ? String(ffmpeg.version).split('\n')[0].trim() : '';
  $('ffmpeg-version').textContent = available ? (shortVersion || 'Available') : 'Not detected';
  updateFfmpegModes();

  // Recording defaults (web wallpapers captured through Chrome)
  const record = config.record || {};
  const setIfPristine = (id, value) => {
    const input = $(id);
    if (value != null && value !== '' && !input.dataset.touched) input.value = value;
  };
  setIfPristine('record-duration', record.durationSec);
  setIfPristine('record-fps', record.fps);
  setIfPristine('record-bitrate', record.bitrateMbps);
  setIfPristine('record-delay', record.startDelaySec);
  if ($('opt-offline') && !$('opt-offline').dataset.touched) {
    $('opt-offline').checked = Boolean(record.offlineMode);
  }
  const chrome = record.chrome || {};
  const chromeOk = !!chrome.available;
  const hint = $('record-hint');
  hint.textContent = chromeOk
    ? `[CHROME // READY — ${String(chrome.path).split(/[\\/]/).pop()}]`
    : `[CHROME // MISSING${chrome.error ? ` — ${chrome.error}` : ''}]`;
  hint.classList.toggle('is-error', !chromeOk);
}

/** Enable/disable conversion modes based on ffmpeg availability. */
function updateFfmpegModes() {
  const available = !!(state.config && state.config.ffmpeg && state.config.ffmpeg.available);
  const remux = $('mode-remux');
  const transcode = $('mode-transcode');
  const wasDisabled = [remux, transcode].some((radio) => radio.checked && !available);
  [remux, transcode].forEach((radio) => { radio.disabled = !available; });
  if (wasDisabled) {
    $('mode-copy').checked = true;
    toast('ffmpeg is required for REMUX/TRANSCODE. Switched to COPY.', 'info', 4000);
  }
  $('ffmpeg-hint').hidden = available;
}

// Scanning

async function startScan() {
  if (state.jobActive) { toast('A job is already running.', 'error'); return; }

  const paths = Array.from(document.querySelectorAll('input[data-source-path]'))
    .filter((box) => box.checked).map((box) => box.value);
  if (paths.length === 0) { toast('Select at least one library source.', 'error'); return; }

  const payload = {
    paths,
    includeWorkshop: $('opt-workshop').checked,
    includeMyProjects: $('opt-myprojects').checked,
    includePacked: $('opt-packed').checked,
  };

  try {
    const { jobId } = await api('/api/scan', payload);
    runJob(jobId, 'Scanning wallpapers', {
      onDone: async () => {
        await loadWallpapers();
        toast('Scan complete.', 'success');
      },
    });
  } catch (err) {
    showError('Could not start scan', err);
  }
}

// Extraction

async function startExtract() {
  if (state.jobActive) { toast('A job is already running.', 'error'); return; }
  if (state.selected.size === 0) { toast('Select at least one wallpaper.', 'error'); return; }

  const outputDir = $('output-dir-input').value.trim();
  if (!outputDir) { toast('Enter an output folder first.', 'error'); $('output-dir-input').focus(); return; }

  const checked = document.querySelector('input[name="extract-mode"]:checked');
  const [mode, convert] = (checked ? checked.value : 'copy|none').split('|');
  if (convert !== 'none') {
    const ffmpeg = state.config && state.config.ffmpeg;
    if (!ffmpeg || !ffmpeg.available) {
      toast("ffmpeg is required for conversion. Use 'Copy originals' or install ffmpeg.", 'error');
      return;
    }
  }

  const payload = {
    ids: Array.from(state.selected),
    outputDir,
    mode,
    convert,
    overwrite: $('opt-overwrite').checked,
    rename: $('opt-rename').checked,
    dedupe: $('opt-dedupe').checked,
  };

  try {
    const { jobId } = await api('/api/extract', payload);
    runJob(jobId, 'Extracting wallpapers', {
      onDone: async (job) => { renderExtractSummary(job.result); },
    });
  } catch (err) {
    showError('Could not start extraction', err);
  }
}

/** Start a web-wallpaper recording job (Chrome renders the canvas to WebM). */
async function startRecord() {
  if (state.jobActive) { toast('A job is already running.', 'error'); return; }
  if (state.selected.size === 0) { toast('Select at least one wallpaper.', 'error'); return; }

  const chosen = state.items.filter((item) => state.selected.has(item.id));
  const recordable = chosen.filter((item) => item.recordCapable);
  if (recordable.length === 0) {
    toast('Recording works on web wallpapers only. Select a [WEB] row with an HTML entry file.', 'error');
    return;
  }

  const outputDir = $('output-dir-input').value.trim();
  if (!outputDir) { toast('Enter an output folder first.', 'error'); $('output-dir-input').focus(); return; }

  const chrome = state.config && state.config.record && state.config.record.chrome;
  if (!chrome || !chrome.available) {
    toast('Chrome is required for recording but was not found on this machine.', 'error');
    return;
  }

  const payload = {
    ids: recordable.map((item) => item.id),
    outputDir,
    durationSec: Number($('record-duration').value) || 15,
    fps: Number($('record-fps').value) || 30,
    bitrateMbps: Number($('record-bitrate').value) || 8,
    startDelaySec: Number($('record-delay').value) || 0,
    overwrite: $('opt-overwrite').checked,
    rename: $('opt-rename').checked,
    offlineMode: $('opt-offline') ? $('opt-offline').checked : false,
  };

  try {
    const { jobId } = await api('/api/record', payload);
    runJob(jobId, 'Recording web wallpapers', {
      onDone: async (job) => { renderRecordSummary(job.result); },
    });
  } catch (err) {
    showError('Could not start recording', err);
  }
}

/** Present a friendly summary of the recording result returned by the job. */
function renderRecordSummary(result) {
  const box = $('job-result');
  box.replaceChildren();
  box.classList.remove('is-error');

  if (!result || typeof result !== 'object') {
    box.appendChild(el('div', null, 'Recording finished.'));
    box.hidden = false;
    return;
  }

  const lines = [];
  lines.push(`Recorded ${result.recorded || 0} wallpaper(s) as video-only WebM.`);
  if (result.skipped) lines.push(`Skipped ${result.skipped} non-web wallpaper(s).`);
  if (Array.isArray(result.durationWarnings) && result.durationWarnings.length) {
    lines.push(`Duration index warning on ${result.durationWarnings.length} file(s) — the WebM plays but the player timeline may show no duration:`);
    result.durationWarnings.forEach((name) => lines.push(`  • ${name}`));
  }
  if (Array.isArray(result.failed) && result.failed.length) {
    lines.push(`${result.failed.length} failed:`);
    result.failed.forEach((entry) => lines.push(`  • ${entry.title}: ${entry.error}`));
  }
  lines.forEach((line) => box.appendChild(el('div', null, line)));
  box.hidden = false;
}

/** Present a friendly summary of the extraction result returned by the job. */
function renderExtractSummary(result) {
  const box = $('job-result');
  box.replaceChildren();
  box.classList.remove('is-error');

  if (!result || typeof result !== 'object') {
    box.appendChild(el('div', null, 'Extraction finished.'));
    box.hidden = false;
    return;
  }

  const countKeys = ['extracted', 'copied', 'converted', 'skipped', 'failed', 'total'];
  const parts = [];
  countKeys.forEach((key) => {
    if (typeof result[key] === 'number') {
      const label = key.charAt(0).toUpperCase() + key.slice(1);
      parts.push(`${label}: ${result[key]}`);
    }
  });

  box.appendChild(el('strong', null, parts.length ? parts.join('  ·  ') : 'Extraction finished.'));

  const paths = [];
  ['outputDir', 'output_dir', 'directory'].forEach((key) => {
    if (typeof result[key] === 'string' && result[key]) paths.push(result[key]);
  });
  const collectPaths = (value) => {
    if (Array.isArray(value)) {
      value.forEach((entry) => {
        if (typeof entry === 'string' && /[\\/]/.test(entry)) paths.push(entry);
        else if (entry && typeof entry === 'object') collectPaths(entry);
      });
    } else if (value && typeof value === 'object') {
      Object.values(value).forEach((entry) => {
        if (typeof entry === 'string' && /[\\/]/.test(entry)) paths.push(entry);
      });
    }
  };
  collectPaths(result);

  if (paths.length) {
    const list = el('ul');
    Array.from(new Set(paths)).slice(0, 12).forEach((p) => list.appendChild(el('li', null, p)));
    box.appendChild(list);
  }
  box.hidden = false;
}

// ffmpeg install

async function startFfmpegInstall() {
  if (state.jobActive) { toast('A job is already running.', 'error'); return; }
  try {
    const { jobId } = await api('/api/ffmpeg/install', {});
    runJob(jobId, 'Installing ffmpeg', {
      onDone: async () => {
        await loadConfig();
        toast('ffmpeg installation finished.', 'success');
      },
    });
  } catch (err) {
    showError('Could not start ffmpeg install', err);
  }
}

async function applyFfmpegPath() {
  const ffmpegPath = $('ffmpeg-path-input').value.trim();
  if (!ffmpegPath) { toast('Enter a path to ffmpeg.exe.', 'error'); return; }
  try {
    const response = await api('/api/config', { ffmpegPath });
    state.config = response.config || state.config;
    renderConfig();
    toast('ffmpeg path saved.', 'success');
  } catch (err) {
    showError('Could not save ffmpeg path', err);
  }
}

async function applyOutputDir() {
  const outputDir = $('output-dir-input').value.trim();
  if (!outputDir) { toast('Enter an output folder.', 'error'); return; }
  try {
    const response = await api('/api/config', { outputDir });
    state.config = response.config || state.config;
    toast('Output folder saved.', 'success');
  } catch (err) {
    showError('Could not save output folder', err);
  }
}

// Job progress panel

function showJobPanel(title) {
  $('job-title').textContent = title;
  $('job-message').textContent = 'Starting job…';
  $('job-state-pill').className = 'pill pill--running';
  $('job-state-pill').textContent = 'Running';
  $('job-progress-bar').style.width = '0%';
  $('job-progress-track').setAttribute('aria-valuenow', '0');
  $('job-progress-text').textContent = '0%';
  $('job-log').textContent = '';
  $('job-result').hidden = true;
  $('job-result').classList.remove('is-error');
  $('job-close-btn').disabled = true;
  $('job-close-btn').textContent = 'Running…';
  const cancelBtn = $('job-cancel-btn');
  if (cancelBtn) { cancelBtn.disabled = false; cancelBtn.hidden = false; }
  $('job-overlay').hidden = false;
  state.jobActive = true;
  const panel = $('job-overlay').querySelector('[role="dialog"]') || $('job-overlay');
  if (!panel.hasAttribute('tabindex')) panel.setAttribute('tabindex', '-1');
  panel.focus();
}

function updateJobPanel(job) {
  const progress = Math.max(0, Math.min(1, Number(job.progress) || 0));
  const percent = Math.round(progress * 100);
  $('job-progress-bar').style.width = `${percent}%`;
  $('job-progress-track').setAttribute('aria-valuenow', String(percent));
  $('job-progress-text').textContent = `${percent}%`;
  $('job-message').textContent = job.message || '';

  if (job.state === 'done' || job.state === 'error' || job.state === 'cancelled') {
    const pillClass = job.state === 'done' ? 'done' : (job.state === 'cancelled' ? 'warn' : 'error');
    $('job-state-pill').className = `pill pill--${pillClass}`;
    $('job-state-pill').textContent = job.state === 'done' ? 'Done' : (job.state === 'cancelled' ? 'Cancelled' : 'Error');
    $('job-close-btn').disabled = false;
    $('job-close-btn').textContent = 'Close';
    const cancelBtn = $('job-cancel-btn');
    if (cancelBtn) { cancelBtn.disabled = true; cancelBtn.hidden = true; }
    if (job.state === 'error') {
      const box = $('job-result');
      if (box.hidden) {
        box.textContent = job.error || 'The job failed.';
        box.classList.add('is-error');
        box.hidden = false;
      }
    }
  }
}

function finishJob() {
  const button = $('job-close-btn');
  button.textContent = 'Close';
  button.disabled = false;
  const cancelBtn = $('job-cancel-btn');
  if (cancelBtn) { cancelBtn.disabled = true; cancelBtn.hidden = true; }
  button.focus();
}

function closeJobPanel() {
  if (state.jobTimer !== null) { clearInterval(state.jobTimer); state.jobTimer = null; }
  state.jobToken += 1;
  state.activePolls.forEach((controller) => controller.abort());
  state.activePolls.clear();
  state.jobActive = false;
  state.jobId = null;
  state.jobLogSeq = 0;
  state.jobPollFailures = 0;
  $('job-overlay').hidden = true;
  updateSelectionCounts();
  const opener = state.jobOpener;
  state.jobOpener = null;
  const fallback = $('extract-btn').disabled ? $('scan-btn') : $('extract-btn');
  const target = opener && document.contains(opener) && !opener.disabled ? opener : fallback;
  if (target) target.focus();
}

function appendJobLog(job) {
  const logEl = $('job-log');
  const lines = Array.isArray(job.log) ? job.log : [];
  if (!lines.length) return;
  const prefix = logEl.textContent ? '\n' : '';
  logEl.textContent += prefix + lines.join('\n');
  logEl.scrollTop = logEl.scrollHeight;
}

function saveJobResume(jobId, title) {
  try {
    sessionStorage.setItem('we-extract-active-job', JSON.stringify({ jobId, title, at: Date.now() }));
  } catch (_) { /* ignore */ }
}

function clearJobResume() {
  try { sessionStorage.removeItem('we-extract-active-job'); } catch (_) { /* ignore */ }
}

async function cancelActiveJob() {
  const jobId = state.jobId;
  if (!jobId) return;
  const btn = $('job-cancel-btn');
  if (btn) btn.disabled = true;
  try {
    await api(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, {});
    toast('Cancellation requested.', 'info', 2500);
  } catch (err) {
    if (btn) btn.disabled = false;
    showError('Could not cancel job', err);
  }
}

/**
 * Poll a job with since-based log streaming and resilience.
 */
function runJob(jobId, title, { onDone, resume = false } = {}) {
  state.jobToken += 1;
  const token = state.jobToken;
  state.jobId = jobId;
  state.jobLogSeq = 0;
  state.jobPollFailures = 0;
  state.jobOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  showJobPanel(title);
  if (!resume) saveJobResume(jobId, title);
  let finished = false;

  const poll = async () => {
    if (finished || token !== state.jobToken) return;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 25000);
    state.activePolls.add(controller);
    try {
      const qs = `?since=${state.jobLogSeq}`;
      const response = await fetch(`/api/jobs/${encodeURIComponent(jobId)}${qs}`, {
        signal: controller.signal,
        headers: WE_TOKEN ? { 'X-WE-Token': WE_TOKEN } : {},
      });
      clearTimeout(timeout);
      if (token !== state.jobToken) return;
      if (!response.ok) throw new Error(`Job status failed (${response.status})`);
      const job = await response.json();
      if (token !== state.jobToken) return;
      state.jobPollFailures = 0;
      // Merge incremental log
      if (Array.isArray(job.log) && job.log.length) appendJobLog(job);
      if (typeof job.logSeq === 'number') state.jobLogSeq = Math.max(state.jobLogSeq, job.logSeq);
      // Update panel with merged text preserved
      const mergedLog = $('job-log').textContent ? $('job-log').textContent.split('\n') : [];
      updateJobPanel({ ...job, log: mergedLog });

      if (job.state === 'done' || job.state === 'error' || job.state === 'cancelled') {
        finished = true;
        clearJobResume();
        if (state.jobTimer !== null) { clearInterval(state.jobTimer); state.jobTimer = null; }
        finishJob();
        if (job.state === 'done') {
          if (typeof onDone === 'function') {
            try { await onDone(job); } catch (err) { showError('Post-job refresh failed', err); }
          }
          toast('Job finished.', 'success', 3500);
        } else if (job.state === 'cancelled') {
          toast('Job cancelled.', 'info', 4500);
        } else {
          toast(job.error || 'The job failed.', 'error', 7000);
        }
        try { await loadWallpapers(); } catch (_) { /* already reported */ }
      }
    } catch (err) {
      clearTimeout(timeout);
      if (err.name === 'AbortError' || token !== state.jobToken) return;
      state.jobPollFailures += 1;
      if (state.jobPollFailures < 3) {
        $('job-message').textContent = `Connection hiccup, retrying (${state.jobPollFailures}/3)…`;
        return;
      }
      finished = true;
      if (state.jobTimer !== null) { clearInterval(state.jobTimer); state.jobTimer = null; }
      finishJob();
      $('job-message').textContent = 'Lost connection to the job.';
      $('job-state-pill').className = 'pill pill--error';
      $('job-state-pill').textContent = 'Error';
      showError('Job polling failed', err);
    } finally {
      state.activePolls.delete(controller);
    }
  };

  if (state.jobTimer !== null) clearInterval(state.jobTimer);
  state.jobTimer = setInterval(poll, 800);
  poll(); // first poll immediately
}

// Wallpaper loading

async function loadWallpapers() {
  try {
    const response = await api('/api/wallpapers');
    const items = Array.isArray(response.items) ? response.items : [];
    state.items = items;
    // Drop selections that no longer exist.
    const ids = new Set(items.map((item) => item.id));
    state.selected = new Set(Array.from(state.selected).filter((id) => ids.has(id)));
    renderResults();
  } catch (err) {
    showError('Could not load wallpapers', err);
  }
}

/** Filter + sort, returning the wallpapers currently visible. */
function visibleItems() {
  const query = state.search.trim().toLowerCase();
  let list = state.items.filter((item) => {
    if (state.typeFilter !== 'all') {
      const type = item.type === 'application' ? 'app' : item.type;
      if (type !== state.typeFilter) return false;
    }
    if (!query) return true;
    return [item.title, item.workshopId, item.path, item.id, item.status]
      .some((field) => String(field == null ? '' : field).toLowerCase().includes(query));
  });

  const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' });
  list = list.slice().sort((a, b) => {
    if (state.sort === 'size') return (Number(b.sizeBytes) || 0) - (Number(a.sizeBytes) || 0);
    if (state.sort === 'type') return collator.compare(String(a.type || ''), String(b.type || '')) || collator.compare(String(a.title || ''), String(b.title || ''));
    if (state.sort === 'path') return collator.compare(String(a.path || ''), String(b.path || ''));
    return collator.compare(String(a.title || ''), String(b.title || ''));
  });
  return list;
}

/** Build the file-kind badge list for a wallpaper row. */
function fileBadges(item) {
  const wrap = el('div', 'file-badges');
  const files = Array.isArray(item.files) ? item.files : null;
  if (files) {
    const counts = {};
    files.forEach((file) => {
      const kind = String(file.kind || 'other');
      if (KIND_LABELS[kind]) counts[kind] = (counts[kind] || 0) + 1;
    });
    ['pkg', 'tex', 'mpkg'].forEach((kind) => {
      if (!counts[kind]) {
        const ext = `.${kind}`;
        const match = files.some((f) => String(f.name || '').toLowerCase().endsWith(ext));
        if (match) counts[kind] = files.filter((f) => String(f.name || '').toLowerCase().endsWith(ext)).length;
      }
    });
    Object.keys(KIND_LABELS).forEach((kind) => {
      if (!counts[kind]) return;
      const badge = el('span', `file-badge file-badge--${kind}`, `${KIND_LABELS[kind]}${counts[kind] > 1 ? ` ×${counts[kind]}` : ''}`);
      wrap.appendChild(badge);
    });
    if (wrap.childNodes.length === 0 && files.length) {
      wrap.appendChild(el('span', 'file-badge', `${files.length} file${files.length === 1 ? '' : 's'}`));
    }
    return wrap;
  }
  const fc = item.fileCounts || {};
  const keys = ['video', 'image', 'pkg', 'tex', 'mpkg', 'scene', 'other'];
  let any = false;
  keys.forEach((kind) => {
    const count = Number(fc[kind] || 0);
    if (!count) return;
    any = true;
    const label = KIND_LABELS[kind] || kind.toUpperCase();
    wrap.appendChild(el('span', `file-badge file-badge--${kind}`, `${label}${count > 1 ? ` ×${count}` : ''}`));
  });
  if (!any) {
    const total = Object.values(fc).reduce((a, b) => a + (Number(b) || 0), 0);
    if (total > 0) wrap.appendChild(el('span', 'file-badge', `${total} files`));
  }
  return wrap;
}

/** Render one wallpaper row (flat, numbered, editorial style). */
function buildCard(item, index) {
  const row = el('article', `wallpaper-row${state.selected.has(item.id) ? ' is-selected' : ''}`);
  row.dataset.id = item.id;

  const checkbox = el('input', 'wallpaper-select');
  checkbox.type = 'checkbox';
  checkbox.checked = state.selected.has(item.id);
  checkbox.dataset.action = 'select';
  checkbox.setAttribute('aria-label', `Select ${item.title || item.id}`);
  row.appendChild(checkbox);

  const thumb = el('div', 'wallpaper-thumb-wrap');
  if (item.previewIndex != null) {
    const img = el('img', 'wallpaper-thumb');
    img.src = previewUrl(item) || '';
    img.alt = `${item.title || 'Wallpaper'} preview`;
    img.loading = 'lazy';
    img.addEventListener('error', () => { img.remove(); thumb.appendChild(el('span', 'wallpaper-thumb-icon', TYPE_ICONS[item.type] || '□')); });
    thumb.appendChild(img);
  } else {
    thumb.appendChild(el('span', 'wallpaper-thumb-icon', TYPE_ICONS[item.type] || '□'));
  }
  if (item.type === 'video' && item.videoIndex != null) {
    const play = el('button', 'row-button play-btn', '▶');
    play.type = 'button';
    play.dataset.action = 'play';
    play.title = 'Play preview';
    play.setAttribute('aria-label', `Play preview of ${item.title || item.id}`);
    thumb.appendChild(play);
  }
  row.appendChild(thumb);

  const main = el('div', 'wallpaper-main');
  const titleRow = el('div', 'wallpaper-title-row');
  titleRow.appendChild(el('span', 'wallpaper-number', `${String(index + 1).padStart(2, '0')} //`));
  titleRow.appendChild(el('span', 'wallpaper-title', item.title || item.id || 'Untitled'));
  titleRow.appendChild(el('span', `wallpaper-type ${TYPE_PILL_CLASS[item.type] || ''}`, `[${typeLabel(item.type).toUpperCase()}]`));
  main.appendChild(titleRow);

  const meta = el('div', 'wallpaper-meta');
  if (item.workshopId != null && item.workshopId !== '') {
    meta.appendChild(el('span', null, `[WORKSHOP // ${item.workshopId}]`));
  }
  meta.appendChild(el('span', null, `[SIZE // ${formatBytes(item.sizeBytes)}]`));
  if (Array.isArray(item.notes) && item.notes.length) {
    meta.appendChild(el('span', null, `[${item.notes.join(' // ').toUpperCase()}]`));
  }
  if (item.status) {
    meta.appendChild(el('span', null, `[STATUS // ${String(item.status).toUpperCase()}]`));
  }
  main.appendChild(meta);
  main.appendChild(fileBadges(item));

  const foot = el('div', 'wallpaper-foot');
  const pathSpan = el('span', 'wallpaper-path', item.path || '');
  pathSpan.title = item.path || '';
  foot.appendChild(pathSpan);
  row.appendChild(main);
  main.appendChild(foot);

  const actions = el('div', 'wallpaper-actions');
  const copy = el('button', 'row-button', 'COPY');
  copy.type = 'button';
  copy.dataset.action = 'copy';
  copy.title = 'Copy path';
  actions.appendChild(copy);
  if (item.recordCapable) {
    const record = el('button', 'row-button', 'REC');
    record.type = 'button';
    record.dataset.action = 'record';
    record.title = 'Record this web wallpaper to WebM';
    record.setAttribute('aria-label', `Record ${item.title || item.id}`);
    actions.appendChild(record);
  }
  row.appendChild(actions);

  return row;
}

function itemById(id) {
  return state.items.find((item) => item.id === id) || null;
}

/** Repaint the results area and all counts. D9: chunked rendering for large lists. */
function renderResults() {
  const list = visibleItems();
  const grid = $('wallpaper-grid');
  const empty = $('empty-state');
  const hasAny = state.items.length > 0;
  const noMatches = hasAny && list.length === 0;
  const token = ++state.renderToken;

  empty.hidden = !(hasAny === false || noMatches);
  grid.hidden = !hasAny || noMatches;
  grid.replaceChildren();

  if (!list.length) {
    updateSelectionCounts();
    return;
  }

  const CHUNK = 100;
  let index = 0;
  const appendChunk = () => {
    if (token !== state.renderToken) return;
    const fragment = document.createDocumentFragment();
    const end = Math.min(index + CHUNK, list.length);
    for (; index < end; index += 1) {
      fragment.appendChild(buildCard(list[index], index));
    }
    grid.appendChild(fragment);
    if (index < list.length) {
      if (typeof requestAnimationFrame === 'function') requestAnimationFrame(appendChunk);
      else setTimeout(appendChunk, 16);
    } else {
      updateSelectionCounts();
    }
  };
  appendChunk();
}

/** Update summary counts and the state of selection-related buttons. */
function updateSelectionCounts() {
  let video = 0;
  let scene = 0;
  let recordable = 0;
  for (const item of state.items) {
    if (item.type === 'video') video += 1;
    else if (item.type === 'scene') scene += 1;
    if (state.selected.has(item.id) && item.recordCapable) recordable += 1;
  }

  $('summary-total').textContent = String(state.items.length);
  $('summary-video').textContent = String(video);
  $('summary-scene').textContent = String(scene);
  $('summary-selected').textContent = String(state.selected.size);
  $('extract-count').textContent = `[QUEUE // ${state.selected.size} SELECTED]`;
  $('extract-btn').disabled = state.selected.size === 0 || state.jobActive;

  const recordBtn = $('record-btn');
  recordBtn.disabled = recordable === 0 || state.jobActive;
  recordBtn.textContent = `RECORD SELECTED [${recordable}] →`;
}

// Video player

function openPlayer(item) {
  const modal = $('player-modal');
  const video = $('player-video');
  $('player-title').textContent = item.title || 'Preview';
  const onError = () => {
    video.removeEventListener('error', onError);
    toast('This preview format cannot be played in the browser.', 'error', 5000);
    closePlayer();
  };
  video.addEventListener('error', onError);
  const id = encodeURIComponent(item.id);
  const idx = encodeURIComponent(item.videoIndex);
  const token = WE_TOKEN ? `?token=${encodeURIComponent(WE_TOKEN)}` : '';
  video.src = `/api/preview/${id}/${idx}${token}`;
  modal.hidden = false;
  video.load();
  video.play().catch(() => { /* autoplay blocked — controls remain available */ });
  $('player-close-btn').focus();
}

function closePlayer() {
  const video = $('player-video');
  video.pause();
  video.removeAttribute('src');
  video.load();
  $('player-modal').hidden = true;
}

// Helpers

function addCustomPath() {
  const input = $('custom-path-input');
  const value = input.value.trim();
  if (!value) { toast('Enter a folder path first.', 'error'); return; }
  if (state.config && Array.isArray(state.config.steamPaths) && state.config.steamPaths.includes(value)) {
    toast('That path is already in your library sources.', 'error');
    return;
  }
  if (state.customPaths.includes(value)) { toast('That path was already added.', 'error'); return; }
  state.customPaths.push(value);
  input.value = '';
  renderConfig();
  toast('Custom path added.', 'success', 2500);
}

function setTypeFilter(type) {
  state.typeFilter = type;
  document.querySelectorAll('#type-chips .chip').forEach((chip) => {
    const active = chip.dataset.type === type;
    chip.classList.toggle('is-active', active);
    chip.setAttribute('aria-pressed', String(active));
  });
  renderResults();
}

/**
 * Open the server-side native folder picker and write the chosen path into
 * the requested input. The dialog blocks the server thread, so this call
 * uses an extended timeout.
 */
async function pickFolder(target) {
  const button = target === 'library' ? $('custom-path-browse-btn') : $('browse-btn');
  const originalLabel = button.textContent;
  button.disabled = true;
  button.textContent = 'Opening folder picker…';
  try {
    const response = await api('/api/browse', { mode: 'folder' }, 120000);
    if (response && response.cancelled) {
      toast('No folder selected.', 'info');
      return;
    }
    const path = response && response.path;
    if (!path) {
      toast('No folder selected.', 'info');
      return;
    }
    const input = target === 'library' ? $('custom-path-input') : $('output-dir-input');
    input.value = path;
    if (target !== 'library') {
      input.dataset.touched = '1';
      $('output-hint').hidden = true;
    }
    toast('Folder selected.', 'success');
  } catch (err) {
    showError('Could not open folder picker', err);
  } finally {
    button.disabled = false;
    button.textContent = originalLabel;
  }
}

// Event wiring

function wireEvents() {
  $('scan-btn').addEventListener('click', startScan);
  $('extract-btn').addEventListener('click', startExtract);
  $('record-btn').addEventListener('click', startRecord);
  ['record-duration', 'record-fps', 'record-bitrate', 'record-delay'].forEach((id) => {
    const input = $(id);
    const mark = () => { input.dataset.touched = '1'; };
    input.addEventListener('change', mark);
    input.addEventListener('blur', mark);
  });
  if ($('opt-offline')) {
    $('opt-offline').addEventListener('change', (event) => {
      event.target.dataset.touched = '1';
      api('/api/config', { record: { offlineMode: event.target.checked } }).catch(() => {});
    });
  }
  $('ffmpeg-install-btn').addEventListener('click', startFfmpegInstall);
  $('ffmpeg-use-btn').addEventListener('click', applyFfmpegPath);
  $('output-dir-input').addEventListener('blur', () => {
    $('output-dir-input').dataset.touched = '1';
    applyOutputDir();
  });
  $('output-dir-input').addEventListener('change', () => { $('output-dir-input').dataset.touched = '1'; });
  $('ffmpeg-path-input').addEventListener('change', () => { $('ffmpeg-path-input').dataset.touched = '1'; });

  $('add-path-btn').addEventListener('click', addCustomPath);
  $('custom-path-input').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { event.preventDefault(); addCustomPath(); }
  });

  $('browse-btn').addEventListener('click', () => {
    pickFolder('output');
  });
  $('custom-path-browse-btn').addEventListener('click', () => {
    pickFolder('library');
  });

  // Conversion modes depend on ffmpeg; changes re-evaluate availability.
  document.querySelectorAll('input[name="extract-mode"]').forEach((radio) => {
    radio.addEventListener('change', updateFfmpegModes);
  });

  // Search / filters / sort — debounce typing so the grid is not rebuilt on
  // every keystroke.
  let searchTimer = null;
  $('search-input').addEventListener('input', (event) => {
    state.search = event.target.value;
    if (searchTimer !== null) clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { searchTimer = null; renderResults(); }, 120);
  });
  $('sort-select').addEventListener('change', (event) => { state.sort = event.target.value; renderResults(); });
  $('type-chips').addEventListener('click', (event) => {
    const chip = event.target.closest('.chip');
    if (chip) setTypeFilter(chip.dataset.type);
  });

  $('wallpaper-grid').addEventListener('click', async (event) => {
    const actionEl = event.target.closest('[data-action]');
    if (!actionEl) return;
    const row = actionEl.closest('.wallpaper-row');
    if (!row) return;
    const item = itemById(row.dataset.id);
    if (!item) return;
    const action = actionEl.dataset.action;
    if (action === 'play') {
      openPlayer(item);
      return;
    }
    if (action === 'copy') {
      const text = String(item.path || '');
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
        } else {
          const helper = el('textarea');
          helper.value = text;
          helper.className = 'sr-only-copy';
          document.body.appendChild(helper);
          helper.select();
          if (!document.execCommand('copy')) throw new Error('Copy was blocked');
          helper.remove();
        }
        toast('Path copied to clipboard.', 'success', 2500);
      } catch (err) {
        showError('Could not copy path', err);
      }
      return;
    }
    if (action === 'record') {
      state.selected.clear();
      state.selected.add(item.id);
      renderResults();
      const section = $('record-btn').closest('details');
      if (section) section.open = true;
      $('record-btn').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      $('record-btn').focus();
      toast('Wallpaper queued for recording. Adjust settings, then press RECORD.', 'success', 3500);
    }
  });

  $('wallpaper-grid').addEventListener('change', (event) => {
    const checkbox = event.target.closest('.wallpaper-select[data-action="select"]');
    if (!checkbox) return;
    const row = checkbox.closest('.wallpaper-row');
    if (!row) return;
    const id = row.dataset.id;
    if (!id) return;
    if (checkbox.checked) state.selected.add(id);
    else state.selected.delete(id);
    row.classList.toggle('is-selected', checkbox.checked);
    updateSelectionCounts();
  });

  $('select-visible-btn').addEventListener('click', () => {
    // Replace, not add — otherwise hidden wallpapers stay in the queue and the
    // selection count disagrees with what the user can see.
    state.selected = new Set(visibleItems().map((item) => item.id));
    renderResults();
  });
  $('clear-selection-btn').addEventListener('click', () => {
    state.selected.clear();
    renderResults();
  });

  // Job panel
  $('job-close-btn').addEventListener('click', closeJobPanel);
  const cancelBtn = $('job-cancel-btn');
  if (cancelBtn) cancelBtn.addEventListener('click', cancelActiveJob);

  // Help modal
  $('help-btn').addEventListener('click', () => { $('help-modal').hidden = false; $('help-close-btn').focus(); });
  $('help-close-btn').addEventListener('click', () => { $('help-modal').hidden = true; });
  document.querySelector('.help-done').addEventListener('click', () => { $('help-modal').hidden = true; });

  // Player modal
  $('player-close-btn').addEventListener('click', closePlayer);
  $('player-modal').addEventListener('click', (event) => {
    if (event.target === $('player-modal')) closePlayer();
  });

  // Close modals with Escape (but never close a running job by accident).
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Tab') { trapModalFocus(event); return; }
    if (event.key !== 'Escape') return;
    if (!$('player-modal').hidden) { closePlayer(); return; }
    if (!$('help-modal').hidden) { $('help-modal').hidden = true; return; }
    if (!$('job-overlay').hidden && !state.jobActive) closeJobPanel();
  });

  // Initial ARIA state for the filter chips.
  setTypeFilter(state.typeFilter);
}

/** Keep Tab focus inside whichever aria-modal dialog is visible. */
function trapModalFocus(event) {
  const overlay = [$('job-overlay'), $('help-modal'), $('player-modal')]
    .find((node) => node && !node.hidden);
  if (!overlay) return;
  const focusables = Array.from(overlay.querySelectorAll(
    'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
    'textarea:not([disabled]), video[controls], [tabindex]:not([tabindex="-1"])'
  )).filter((node) => node.offsetParent !== null || node === document.activeElement);
  if (!focusables.length) { event.preventDefault(); return; }
  const first = focusables[0];
  const last = focusables[focusables.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault(); last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault(); first.focus();
  }
}

async function resumePendingJob() {
  let raw = null;
  try { raw = sessionStorage.getItem('we-extract-active-job'); } catch (_) { return; }
  if (!raw) return;
  let pending = null;
  try { pending = JSON.parse(raw); } catch (_) { clearJobResume(); return; }
  const jobId = pending && pending.jobId ? String(pending.jobId) : '';
  const title = pending && pending.title ? String(pending.title) : 'Resuming job';
  if (!jobId) { clearJobResume(); return; }
  try {
    const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
    if (job && (job.state === 'running' || job.state === 'pending')) {
      runJob(jobId, title, { resume: true });
    } else {
      clearJobResume();
    }
  } catch (_) {
    // Keep resume token for a later reload; transient backend restarts happen.
  }
}

// Boot

async function boot() {
  wireEvents();
  await loadConfig();
  // Restore any wallpapers the backend already knows about (e.g. after reload).
  await loadWallpapers();
  await resumePendingJob();
}

document.addEventListener('DOMContentLoaded', boot);
