// studio.js: the Watch and Library sections (server side: studio.py).
// Loaded after app.js and uses its helpers: $, $$, h, icon, btn, api, enc, banner, openSheet, closeSheet,
// flashStatus, setHint, copyText, openVideo, flushAll, poll, st, play, video, insEl.
'use strict';

const SV = {
  view: null, data: null, timer: null, chanKey: '', heroKey: '', jobKey: '',
  lib: null, libKey: '', libTimer: null, libChan: localStorage.getItem('libChan') || 'all', libFilter: 'all', libQ: '',
  built: false,
};
const MOODS = { laugh: 'Funny', wow: 'Shocked', agitated: 'Chaotic', hype: 'Hype', spicy: 'Spicy', lw: 'W / L', loud: 'Loud' };
const STATE_TXT = { off: 'Off', ready: 'Ready', starting: 'Starting', waiting: 'Waiting for stream', live: 'LIVE', error: 'Problem', next: 'Not started' };

// ---------------------------------------------------------------- small helpers ----
const pad2 = (n) => String(n).padStart(2, '0');
function clock(ts) { const d = new Date(ts * 1000); return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`; }
function ago(ts) {
  if (!ts) return 'never';
  const s = Date.now() / 1000 - ts;
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  const d = Math.round(s / 86400); return d === 1 ? 'yesterday' : `${d} days ago`;
}
function when(ts) {
  const d = new Date(ts * 1000), today = new Date();
  const same = d.toDateString() === today.toDateString();
  return same ? `Today ${clock(ts)}` : `${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })} ${clock(ts)}`;
}
const secs = (s) => `${Math.floor(s / 60)}:${pad2(Math.round(s % 60))}`;
const chanName = (key) => (SV.data?.channels || []).find((c) => c.key === key)?.display || key;

// ================================================================= views ====
function setView(v) {
  if (!['watch', 'library', 'edit'].includes(v)) v = 'watch';
  if (SV.view === v) return;
  SV.view = v; document.body.dataset.view = v; localStorage.setItem('view', v);
  for (const b of $$('#appNav button')) { const on = b.dataset.view === v; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); }
  $('#studioView').hidden = v === 'edit';
  $('#watchView').hidden = v !== 'watch'; $('#libView').hidden = v !== 'library';
  if (v !== 'edit') { if (play.on) playStop(); video.pause(); insEl.pause(); }
  else requestAnimationFrame(() => { if (st.s) { drawAll(); renderTL(); } });     // its size changed while hidden
  clearTimeout(SV.libTimer);
  if (v === 'watch') { buildWatch(); pollStudio(); }
  if (v === 'library') loadLibrary();
  setHint(null);
}
for (const b of $$('#appNav button')) b.onclick = () => setView(b.dataset.view);
document.addEventListener('keydown', (e) => {
  if (e.altKey && !e.ctrlKey && ['1', '2', '3'].includes(e.key)) { e.preventDefault(); setView(['watch', 'library', 'edit'][+e.key - 1]); }
}, true);

// ================================================================= WATCH ====
function buildWatch() {
  if (SV.built) return;
  SV.built = true;
  const link = h('input', { class: 'inp', id: 'link', placeholder: 'Paste a Twitch or YouTube link', 'aria-label': 'Twitch or YouTube link', autocomplete: 'off', spellcheck: 'false' });
  const num = h('input', { class: 'inp', id: 'clipNum', type: 'number', min: 1, max: 40, value: localStorage.getItem('clipNum') || 8, 'aria-label': 'How many clips' });
  num.onchange = () => { num.value = clamp(Math.round(+num.value) || 8, 1, 40); localStorage.setItem('clipNum', num.value); };
  const seg = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'How many clips' },
    ...[['auto', 'Auto', 'As many clips as there are good moments'], ['num', 'Number', 'Exactly how many of the best moments to clip']].map(([v, l, hint]) =>
      h('button', { role: 'radio', 'data-v': v, 'data-hint': hint, onclick: () => setCount(v) }, l)));
  const setCount = (v) => {
    localStorage.setItem('clipCount', v); num.hidden = v !== 'num';
    for (const b of seg.children) { const on = b.dataset.v === v; b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); }
  };
  $('#watchView').replaceChildren(h('div', { class: 'page-in stack' },
    h('div', { class: 'card link-card' },
      h('h2', {}, 'Paste a link to start clipping'),
      h('div', { class: 'link-row' }, link, btn('Start', openLink, { cls: 'btn lg primary', ic: 'scissors' })),
      h('div', { class: 'row' }, h('span', { class: 'dim' }, 'Clips'), seg, num, h('span', { class: 'hint' }, 'A channel, a live stream, or a finished stream or video. Live streams are always clipped as they happen.')),
      h('div', { id: 'linkMsg', 'aria-live': 'polite' }), h('div', { id: 'vodJob', 'aria-live': 'polite' })),
    h('div', { class: 'card', id: 'hero' }),
    h('div', { class: 'card' },
      h('h2', {}, 'Channels', h('span', { class: 'grow' }),
        h('span', { class: 'dim', style: 'font-weight:400;font-size:12px' }, 'Switch a channel on to watch it')),
      h('div', { class: 'chans', id: 'chans' }))));
  $('#link').nextElementSibling.id = 'linkGo';
  setCount(localStorage.getItem('clipCount') || 'auto');
  link.addEventListener('keydown', (e) => { if (e.key === 'Enter') openLink(); });
  link.addEventListener('paste', () => setTimeout(() => { if (/twitch\.tv\/|youtu\.?be/i.test(link.value)) openLink(); }));   // pasting is enough
}

// --- the link box: the server works out what the link is and starts the right thing ---
const wantShorts = () => localStorage.getItem('autoShorts') !== '0';
async function openLink() {
  const box = $('#link'), go = $('#linkGo'), msg = $('#linkMsg');
  if (go.disabled) return;
  if (!box.value.trim()) { box.focus(); return setMsg(msg, 'warn', 'Paste a Twitch or YouTube link first.'); }
  go.disabled = box.disabled = true;
  setMsg(msg, 'info', 'Checking the link…');
  const r = await api('/api/studio/link', { method: 'POST', body: { link: box.value, shorts: wantShorts(),
    top: localStorage.getItem('clipCount') === 'num' ? +$('#clipNum').value || 8 : 'auto' } });
  go.disabled = box.disabled = false;
  if (r.error) return setMsg(msg, 'err', r.error);
  box.value = '';
  if (r.kind === 'video') setMsg(msg);                    // its progress shows below
  else {
    const other = r.other_stream ? ` ${r.display} has more than one live stream on: the channel's main one is recorded.` : '';
    setMsg(msg, 'ok', r.already ? `${r.display} is already being watched.${other}`
      : r.live ? `${r.display} is live. Recording now: clips appear in the Library as chat reacts.${other}`
        : `${r.display} isn't live right now. Clipping starts by itself when they go live, as long as this app stays open.`);
  }
  pollStudio();
}
function renderJob() {
  const j = SV.data.vod_job, box = $('#vodJob'); if (!box) return;
  const key = JSON.stringify([j, SV.data.vod?.stopping]);
  if (key === SV.jobKey) return;
  SV.jobKey = key;
  if (!j) return box.replaceChildren();
  const t = `“${j.title}”`, clips = (n) => `${n} clip${n === 1 ? '' : 's'}`;
  if (j.state === 'running') {
    const pct = j.part != null ? ` ${Math.round(j.part * 100)}%` : '', stopping = SV.data.vod?.stopping;
    const what = stopping ? 'Stopping…' : { opening: 'Opening the video…', reading: `Reading the chat…${pct}`, listening: `Listening for the best moments…${pct}`,
      checking: 'Checking the best moments…', cutting: `Making clip ${j.n} of ${j.total}…` }[j.step];
    const f = j.step === 'cutting' ? (j.n - 1) / j.total : j.part;
    return box.replaceChildren(h('div', { class: 'vjob' },
      h('div', { class: 'vjob-t' }, h('b', {}, what), h('div', { class: 'dim' }, j.title)),
      btn(stopping ? 'Stopping…' : 'Stop', () => api('/api/studio/vod/stop', { method: 'POST' }).then(pollStudio), { cls: 'btn stop', ic: 'stop', disabled: stopping }),
      h('div', { class: 'bar' + (f == null ? ' busy' : '') }, h('i', { style: f == null ? null : `width:${f * 100}%` }))));
  }
  const see = j.made || j.had ? [['See the clips', () => showChannel(j.channel), { cls: 'btn sm primary', ic: 'library' }]] : [];
  const lost = j.failed ? ` ${clips(j.failed)} couldn't be downloaded.` : '';
  if (j.state === 'failed') setMsg(box, 'err', `Couldn't clip ${t}.${j.last ? ` ${j.last}` : ''}`, see);
  else if (j.state === 'stopped') setMsg(box, 'info', `Stopped. ${j.made ? `${clips(j.made)} from ${t} ${j.made === 1 ? 'is' : 'are'} in the Library.` : 'No clips were made.'}`, see);
  else if (j.made) setMsg(box, 'ok', `Done: ${clips(j.made)} from ${t}.${lost}`, see);
  else if (j.failed) setMsg(box, 'err', `Couldn't download the clips from ${t}. Try again in a few minutes.`, see);
  else if (j.had) setMsg(box, 'ok', `The clips from ${t} were already made.`, see);
  else setMsg(box, 'warn', `No good moments found in ${t}.`);
}
function showChannel(id) { SV.libChan = id; localStorage.setItem('libChan', id); SV.libFilter = 'all'; SV.libQ = ''; setView('library'); renderLibrary(); }

function renderWatch() {
  const r = SV.data; if (!r || !SV.built) return;
  // hero: start / stop
  const run = r.watch?.running, stopping = r.watch?.stopping;
  const on = r.channels.filter((c) => c.enabled && !c.error);
  const rest = on.filter((c) => !r.watch_channels.includes(c.key));       // switched on, but not being watched
  const heroKey = JSON.stringify([run, stopping, on.map((c) => c.display), rest.length, r.watch_channels, r.make_shorts, r.cw_found, r.watch?.started]);
  if (heroKey !== SV.heroKey) {
    SV.heroKey = heroKey;
    const hero = $('#hero');
    if (!r.cw_found) {
      hero.replaceChildren(banner('err', `The ClipWatcher folder wasn't found at ${r.cw_dir}. Put ClipWatcher-multi next to the "clipping" folder (or set CLIPWATCHER_DIR), then restart the app.`));
    } else {
      const shortsBox = h('input', { type: 'checkbox', id: 'autoShorts', checked: wantShorts() });
      shortsBox.onchange = () => localStorage.setItem('autoShorts', shortsBox.checked ? '1' : '0');
      const names = (run ? r.watch_channels.map(chanName) : on.map((c) => c.display));
      hero.className = 'card hero' + (run ? (stopping ? ' stopping' : ' running') : '');
      hero.replaceChildren(...[
        h('span', { class: 'big-dot', 'aria-hidden': 'true' }),
        h('div', {},
          h('h1', {}, stopping ? 'Stopping the clip watcher…' : run ? `Watching ${names.length} channel${names.length === 1 ? '' : 's'}` : 'Clip watcher is off'),
          h('div', { class: 'sub' }, run
            ? `${names.join(', ')} · since ${clock(r.watch.started)}${r.make_shorts ? ' · making shorts automatically' : ''}. Keep this app open: closing its window stops recording.`
            : on.length ? `Ready to watch ${names.join(', ')}. It records each stream while it's live, reads chat and cuts the moments chat reacts to.`
              : 'Paste a link above, or switch a channel on below.')),
        h('span', { class: 'grow' }),
        run ? null : h('label', { class: 'check', 'data-hint': 'Turn each new clip into a vertical short (webcam on top, gameplay below, hook text and captions)' }, shortsBox, 'Make shorts automatically'),
        run && rest.length && !stopping ? btn(`Watch ${rest.length === 1 ? rest[0].display : `${rest.length} more`} too`, startWatch, { cls: 'btn lg', ic: 'play', hint: 'Starts the channels you switched on since. The ones already recording carry on.' }) : null,
        run ? btn(stopping ? 'Stopping…' : 'Stop', stopWatch, { cls: 'btn lg stop', ic: 'stop', disabled: stopping, hint: 'Stops recording. Clips being cut are finished first.' })
          : btn('Start watching', startWatch, { cls: 'btn lg primary', ic: 'play', disabled: !on.length })].filter(Boolean));
    }
  }
  renderChans();
  renderJob();
}

function chanState(c) {
  const r = SV.data;
  if (c.error) return 'error';
  if (r.watch?.running && r.watch_channels.includes(c.key)) return r.state[c.key]?.state || 'starting';
  if (!c.enabled) return 'off';
  if (r.state[c.key]?.state === 'error') return 'error';
  return r.watch?.running ? 'next' : 'ready';
}

function renderChans() {
  const r = SV.data, box = $('#chans'); if (!box) return;
  const key = JSON.stringify([r.channels, r.state, r.watch?.running, r.watch_channels, Math.floor(Date.now() / 60000)]);
  if (key === SV.chanKey) return;
  SV.chanKey = key;
  const rank = (c) => r.watch_channels.includes(c.key) ? 0 : c.enabled ? 1 : 2;       // the ones at work come first
  box.replaceChildren(...[...r.channels].sort((a, b) => rank(a) - rank(b)).map((c) => {
    const s = chanState(c), info = r.state[c.key] || {};
    const sw = h('input', { type: 'checkbox', checked: c.enabled, 'aria-label': `Watch ${c.display}`, disabled: !!c.error });
    sw.onchange = () => setEnabled(c, sw.checked);
    const pill = h('span', { class: `pill ${s === 'ready' || s === 'next' ? '' : s}` }, STATE_TXT[s] || s);
    return h('div', { class: 'chan' + (c.enabled ? '' : ' off') },
      h('div', { class: 'chan-top' },
        h('div', { style: 'min-width:0' }, h('div', { class: 'chan-name', title: c.display }, c.display), h('div', { class: 'chan-plat' }, c.platform, c.game ? ` · ${c.game}` : '')),
        h('span', { class: 'grow' }), pill),
      c.error ? h('div', { class: 'chan-msg' }, c.error) : [
        h('div', { class: 'chan-stats' },
          h('div', { class: 'stat' }, h('b', {}, c.clips_today), h('span', {}, `clips today · ${c.clips} in all`)),
          h('div', { class: 'stat' }, h('b', {}, c.shorts_today), h('span', {}, `shorts today · ${c.shorts} in all`))),
        h('div', { class: 'dim', style: 'font-size:12px' }, s === 'live' && info.since ? `Live since ${clock(info.since)} · ` : '', `Last clip ${ago(c.last_clip)}`),
        s === 'error' && info.msg ? h('div', { class: 'chan-msg' }, info.msg) : null],
      h('div', { class: 'chan-foot' },
        h('label', { class: 'switch', 'data-hint': c.enabled ? 'On: watched when you start. Switch off to skip this channel.' : 'Off: not watched. Switch on to watch it.' }, sw, h('i')),
        h('span', { class: 'dim', style: 'font-size:12px' }, c.enabled ? 'On' : 'Off'),
        h('span', { class: 'grow' }),
        c.error ? null : btn('', () => showChannel(c.id), { cls: 'ib', ic: 'library', title: `${c.display}'s clips and shorts` }),
        c.error ? null : btn('', () => chanSheet(c), { cls: 'ib', ic: 'gear', title: `${c.display}'s settings` }),
        c.url ? h('a', { class: 'ib', href: c.url, target: '_blank', rel: 'noopener', 'aria-label': `Open ${c.display}'s channel`, title: `Open ${c.display}'s channel` }, icon('link')) : null));
  }), h('button', { class: 'add-chan', onclick: addChanSheet }, icon('plus'), 'Add a channel'));
}

async function startWatch() {
  setMsg($('#linkMsg'));
  const r = await api('/api/studio/watch/start', { method: 'POST', body: { shorts: wantShorts() } });
  if (r.error) return flashStatus(r.error);
  pollStudio();
}
async function stopWatch() { setMsg($('#linkMsg')); await api('/api/studio/watch/stop', { method: 'POST' }); pollStudio(); }

async function setEnabled(c, on) {
  const r = await api(`/api/studio/channels/${enc(c.id)}`, { method: 'PUT', body: { enabled: on } });
  if (r.error) { flashStatus(r.error); return pollStudio(); }
  flashStatus(r.restart ? on ? `${c.display} switched on. Press “Watch ${c.display} too” to start it.` : `${c.display} switched off. If it's being recorded now, that goes on until you press Stop.` : `${c.display} switched ${on ? 'on' : 'off'}`);
  pollStudio();
}

function field(label, input, hint) { return h('label', { class: 'fld' }, label, input, hint ? h('span', { class: 'hint', style: 'display:block' }, hint) : null); }

function chanSheet(c) {
  const name = h('input', { value: c.display }), game = h('input', { value: c.game || '', placeholder: 'e.g. GTA 6 (leave empty for any game)' });
  const tags = h('input', { value: c.hashtags || '' }), mention = h('input', { value: c.mention || '' });
  const msg = h('div');
  const save = async () => {
    const r = await api(`/api/studio/channels/${enc(c.id)}`, { method: 'PUT', body: { display: name.value, game: game.value, hashtags: tags.value, mention: mention.value } });
    if (r.error) return setMsg(msg, 'err', r.error);
    closeSheet(); flashStatus(r.restart ? 'Saved. New shorts use it after you restart the watcher.' : 'Saved'); pollStudio();
  };
  openSheet(`${c.display} · settings`, h('div', { style: 'max-width:520px' },
    field('Name on shorts', name, 'Used in titles and hooks, and as its folder name in "ready to upload". Changing it starts a new folder: shorts already made stay in the old one.'),
    field('Game', game, 'Named in titles ("Lacy vs GTA 6 is too funny").'),
    field('Hashtags', tags),
    field('Mention', mention, 'Who to credit in the post caption.'),
    h('p', { class: 'hint' }, 'Where the webcam is on the stream, and every other detail, is in ', h('code', {}, c.id === 'main' ? 'ClipWatcher-multi\\config.toml' : `ClipWatcher-multi\\channels\\${c.id}\\config.toml`), '.'),
    msg, h('div', { class: 'row' }, btn('Cancel', closeSheet, { cls: 'btn' }), btn('Save', save, { cls: 'btn primary' }))));
}

function addChanSheet() {
  let platform = 'twitch';
  const chan = h('input', { placeholder: 'their name, as in twitch.tv/<name>', autocomplete: 'off' });
  const name = h('input', { placeholder: 'How it appears on shorts (optional)' });
  const game = h('input', { placeholder: 'e.g. GTA 6 (optional)' }), tags = h('input', { placeholder: '#Name #fyp (optional)' });
  const msg = h('div');
  const seg = h('div', { class: 'seg full', role: 'radiogroup', 'aria-label': 'Platform' },
    ...[['twitch', 'Twitch'], ['youtube', 'YouTube']].map(([v, l]) => h('button', { role: 'radio', class: v === platform ? 'on' : '', onclick: (e) => {
      platform = v; for (const b of seg.children) b.classList.toggle('on', b === e.currentTarget);
      chan.placeholder = v === 'twitch' ? 'their name, as in twitch.tv/<name>' : "their @handle or the channel's link";
    } }, l)));
  const add = async () => {
    const r = await api('/api/studio/channels', { method: 'POST', body: { platform, channel: chan.value, display: name.value, game: game.value, hashtags: tags.value } });
    if (r.error) return setMsg(msg, 'err', r.error);
    closeSheet(); flashStatus(`Added. ${SV.data?.watch?.running ? 'Press the “too” button at the top to start watching it.' : 'Press Start watching when you\'re ready.'}`); pollStudio();
  };
  chan.addEventListener('keydown', (e) => { if (e.key === 'Enter') add(); });
  openSheet('Add a channel', h('div', { style: 'max-width:520px' },
    seg, field('Channel', chan), field('Name on shorts', name), field('Game', game), field('Hashtags', tags),
    h('p', { class: 'hint' }, 'The webcam is assumed to be in the top-left corner. If it\'s somewhere else, open one of its clips in the editor to see, then change ', h('code', {}, 'cam_box'), ' in its config.toml.'),
    msg, h('div', { class: 'row' }, btn('Cancel', closeSheet, { cls: 'btn' }), btn('Add channel', add, { cls: 'btn primary' }))));
  setTimeout(() => chan.focus(), 30);
}

// --- setup ---
// Lives in the top bar. One word, no tool names; hovering says more.
// The ClipWatcher folder is the one thing setup cannot fix, so it gets its own wording.
function setupState(checks) {
  const miss = (need) => checks.filter((c) => !c.ok && c.need === need);
  if (miss('required').some((c) => c.name.startsWith('ClipWatcher')))
    return { cls: 'bad', ic: 'alert', text: 'App files missing', more: "Can't find the clipping engine. Reinstall the app, keeping its folders together." };
  if (miss('required').length) return { cls: 'bad', ic: 'alert', text: 'Not set up yet', more: 'Press Set up and follow the window that opens.' };
  if (miss('recommended').length) return { cls: 'warn', ic: 'alert', text: 'Set up again', more: 'The app works, but press Set up once more to get everything.' };
  return { cls: 'ok', ic: 'check', text: 'Ready', more: 'This PC has everything the app needs.' };
}
function setupText(cls, ic, text, more) {
  const el = $('#checks'); el.className = `setup-state ${cls}`; el.dataset.hint = more; el.title = more;
  el.replaceChildren(...[ic ? icon(ic) : null, h('span', {}, text)].filter(Boolean));
}
function buildSetup() {
  $('#setupBox').append(h('div', { class: 'setup-state', id: 'checks', role: 'status' }),
    btn('Check', () => loadChecks(true), { cls: 'btn sm', ic: 'refresh', hint: 'See if this PC is ready' }),
    btn('Set up', runSetup, { cls: 'btn sm', ic: 'import', hint: 'Installs everything the app needs. Safe to run again.' }));
  loadChecks(true);
}
async function loadChecks(force) {
  if (force) setupText('', null, 'Checking…', 'Seeing if this PC is ready');
  const r = await api('/api/studio/setup');
  if (r.error) { if (force) setupText('bad', 'alert', "Couldn't check", r.error); return; }
  const s = setupState(r.checks);
  if (SV.setupTimer && s.cls !== 'ok') setupText('', null, 'Setting up…', 'This updates by itself when it’s done.');
  else setupText(s.cls, s.ic, s.text, s.more);
  return s;
}
async function runSetup() {
  const r = await api('/api/studio/setup/run', { method: 'POST' });
  if (r.error) return flashStatus(r.error);
  flashStatus('Setting up in a new window. This page updates by itself.');
  // Re-check quietly while the setup window works, for up to 15 minutes.
  clearInterval(SV.setupTimer);
  const until = Date.now() + 15 * 60e3;
  SV.setupTimer = setInterval(async () => {
    const s = await loadChecks(false);
    if ((s && s.cls === 'ok') || Date.now() > until) { clearInterval(SV.setupTimer); SV.setupTimer = null; loadChecks(false); }
  }, 8000);
  loadChecks(false);
}

// --- polling ---
async function pollStudio() {
  clearTimeout(SV.timer);
  const r = await api('/api/studio');
  if (!r.error) {
    SV.data = r;
    navDot();
    if (SV.view === 'watch') renderWatch();
  }
  const busy = r.watch?.running || r.vod?.running;
  SV.timer = setTimeout(pollStudio, SV.view === 'watch' ? (busy ? 1500 : 4000) : busy ? 5000 : 20000);
}
function navDot() {
  const r = SV.data, d = $('#navDot');
  const live = r.watch?.running && Object.values(r.state).some((s) => s.state === 'live');
  d.hidden = !(r.watch?.running || r.vod?.running);
  d.classList.toggle('live', !!live);
  d.title = live ? 'A channel is live and being recorded' : 'The clip watcher is running';
}

// =============================================================== LIBRARY ====
async function loadLibrary() {
  clearTimeout(SV.libTimer);
  if (!SV.lib) $('#libView').replaceChildren(h('div', { class: 'lib-main', style: 'grid-column:1/-1' }, h('p', { class: 'hint' }, 'Loading…')));
  const r = await api('/api/library');
  if (r.error) { if (!SV.lib) $('#libView').replaceChildren(h('div', { class: 'lib-main', style: 'grid-column:1/-1' }, banner('err', r.error))); }
  else {
    const key = JSON.stringify(r);
    if (key !== SV.libKey) { SV.libKey = key; SV.lib = r; renderLibrary(); }
  }
  if (SV.view === 'library') SV.libTimer = setTimeout(loadLibrary, SV.data?.watch?.running || SV.data?.vod?.running ? 8000 : 30000);
}

function renderLibrary() {
  const r = SV.lib; if (!r) return;
  if (SV.libChan !== 'all' && SV.libChan !== 'exports' && !r.channels.some((c) => c.id === SV.libChan)) SV.libChan = 'all';
  const side = h('nav', { class: 'lib-side', 'aria-label': 'Channels' });
  const sideBtn = (id, label, n, ic) => h('button', { class: SV.libChan === id ? 'on' : '', onclick: () => { SV.libChan = id; localStorage.setItem('libChan', id); renderLibrary(); } },
    icon(ic), h('span', { style: 'overflow:hidden;text-overflow:ellipsis;white-space:nowrap' }, label), h('span', { class: 'n' }, n));
  const allClips = r.channels.reduce((a, c) => a + c.clips.length, 0);
  side.append(h('h3', {}, 'Clips & shorts'), sideBtn('all', 'All channels', allClips, 'library'),
    ...r.channels.map((c) => sideBtn(c.id, c.display, c.clips.length, 'broadcast')),
    h('h3', {}, 'Made in the editor'), sideBtn('exports', 'Your exports', r.exports.length, 'export'));
  const main = h('div', { class: 'lib-main' });
  if (SV.libChan === 'exports') renderExports(main, r.exports);
  else renderClips(main, r);
  const scroll = $('#libView .lib-main')?.scrollTop || 0;
  $('#libView').replaceChildren(side, main);
  main.scrollTop = scroll;
}

function libBar(title, extra = []) {
  const q = h('input', { type: 'search', placeholder: 'Search titles', value: SV.libQ, 'aria-label': 'Search' });
  q.oninput = () => { SV.libQ = q.value; clearTimeout(q._t); q._t = setTimeout(() => { renderLibrary(); const n = $('#libView .lib-bar input'); n?.focus(); n?.setSelectionRange(n.value.length, n.value.length); }, 200); };
  return h('div', { class: 'lib-bar' }, h('h2', {}, title), ...extra, h('span', { class: 'grow' }),
    h('div', { class: 'search' }, icon('search'), q),
    btn('', () => { SV.libKey = ''; loadLibrary(); }, { cls: 'ib', ic: 'refresh', title: 'Refresh' }));
}

function renderClips(main, r) {
  const chans = SV.libChan === 'all' ? r.channels : r.channels.filter((c) => c.id === SV.libChan);
  const q = SV.libQ.trim().toLowerCase();
  let items = chans.flatMap((c) => c.clips.map((cl) => ({ c, cl })));
  const counts = { all: items.length, short: items.filter((x) => x.cl.short).length, none: items.filter((x) => !x.cl.short && !x.cl.maybe).length, maybe: items.filter((x) => x.cl.maybe).length };
  items = items.filter(({ cl }) => SV.libFilter === 'all' || (SV.libFilter === 'short' ? cl.short : SV.libFilter === 'maybe' ? cl.maybe : !cl.short && !cl.maybe));
  if (q) items = items.filter(({ c, cl }) => `${cl.short?.title || ''} ${c.display} ${MOODS[cl.mood] || ''}`.toLowerCase().includes(q));
  items.sort((a, b) => b.cl.start - a.cl.start);
  const seg = h('div', { class: 'seg', role: 'radiogroup', 'aria-label': 'Show' },
    ...[['all', 'All'], ['short', 'With a short'], ['none', 'No short yet'], ['maybe', 'Maybe']].map(([v, l]) =>
      h('button', { role: 'radio', class: SV.libFilter === v ? 'on' : '', onclick: () => { SV.libFilter = v; renderLibrary(); } }, l, h('span', { class: 'dim num', style: 'margin-left:5px' }, counts[v]))));
  main.append(libBar(SV.libChan === 'all' ? 'All clips' : chans[0]?.display || 'Clips', [seg]));
  if (!items.length) {
    main.append(h('div', { class: 'lib-empty' }, icon('film', 'xl'),
      h('h2', {}, counts.all ? 'Nothing matches' : 'No clips yet'),
      h('p', {}, counts.all ? 'Try another filter or search.' : 'Clips appear here as soon as the watcher cuts them: start it in Watch while a channel is live, or paste a link to a finished stream.'),
      counts.all ? null : h('div', { class: 'row center' }, btn('Go to Watch', () => setView('watch'), { cls: 'btn primary', ic: 'broadcast' }))));
  } else main.append(h('div', { class: 'grid' }, ...items.slice(0, 300).map(({ c, cl }) => clipTile(c, cl))));
  const orphans = chans.flatMap((c) => c.other_shorts.map((s) => ({ c, s }))).filter(({ s }) => !q || s.title.toLowerCase().includes(q));
  if (orphans.length && SV.libFilter !== 'none' && SV.libFilter !== 'maybe') {
    main.append(h('h3', { class: 'sub', style: 'margin-top:28px' }, 'Older shorts (their clip is gone, so they can only be watched)'),
      h('div', { class: 'grid' }, ...orphans.map(({ c, s }) => fileTile('short', c.id, s, c.display))));
  }
}

function clipTile(c, cl) {
  const s = cl.short;
  const pic = s ? `/media/libthumb/short/${enc(c.id)}/${enc(s.file)}?at=1.5` : `/media/libthumb/clip/${enc(c.id)}/${enc(cl.file)}?at=${(cl.duration * 0.5).toFixed(1)}`;
  const title = s ? s.title : `${c.display} · ${MOODS[cl.mood] || 'clip'}`;
  const editing = cl.editing.short || cl.editing.raw;
  return h('article', { class: 'tile' },
    h('button', { class: 'pic', style: `background-image:url("${pic}");${s ? '' : 'background-size:contain;background-repeat:no-repeat'}`, onclick: () => showPlayer(c, cl), 'aria-label': `Watch ${title}` },
      h('span', { class: 'badges' }, s ? h('span', { class: 'bdg short' }, 'Short') : h('span', { class: 'bdg' }, 'Clip only'),
        cl.maybe ? h('span', { class: 'bdg maybe', title: 'Ranked below the channel\'s best clips (in clips\\maybe)' }, 'Maybe') : null,
        editing ? h('span', { class: 'bdg edit' }, 'Edited') : null),
      h('span', { class: 'dur' }, secs(cl.duration)), h('span', { class: 'play' }, icon('play'))),
    h('div', { class: 'info' },
      h('div', { class: 'ttl', title }, title),
      h('div', { class: 'meta' }, h('span', {}, when(cl.start)), SV.libChan === 'all' ? h('span', {}, c.display) : null, cl.mood ? h('span', {}, MOODS[cl.mood] || cl.mood) : null),
      h('div', { class: 'acts' },
        btn(cl.editing.short ? 'Edit short' : s ? 'Edit short' : 'Make short', () => openInEditor(c, cl, 'short'), { cls: 'btn sm primary', ic: 'pencil',
          hint: s ? 'Open the automatic short in the editor: its hook, title, layout and captions are all still changeable' : 'Open this clip in the editor with the channel\'s layout, and a hook and title picked for it' }),
        btn('Raw clip', () => openInEditor(c, cl, 'raw'), { cls: 'btn sm', hint: 'Open the raw clip in the editor as a fresh project, to do everything by hand' }))));
}

function fileTile(kind, cid, f, chanLabel) {
  const url = `/media/libfile/${kind}/${enc(cid)}/${enc(f.file)}`;
  return h('article', { class: 'tile' },
    h('button', { class: 'pic', style: `background-image:url("/media/libthumb/${kind}/${enc(cid)}/${enc(f.file)}?at=1.5")`, onclick: () => showFile(kind, cid, f), 'aria-label': `Watch ${f.title}` },
      h('span', { class: 'badges' }, h('span', { class: 'bdg short' }, kind === 'export' ? 'Your export' : 'Short')), h('span', { class: 'play' }, icon('play'))),
    h('div', { class: 'info' }, h('div', { class: 'ttl', title: f.title }, f.title),
      h('div', { class: 'meta' }, h('span', {}, when(f.mtime)), chanLabel ? h('span', {}, chanLabel) : null, h('span', {}, `${f.mb} MB`)),
      h('div', { class: 'acts' },
        btn('Copy caption', async () => flashStatus((await copyText(f.post || f.title)) ? 'Post caption copied' : "Couldn't copy"), { cls: 'btn sm', ic: 'copy' }),
        btn('', () => revealLib(kind, cid, f.file), { cls: 'ib', ic: 'folder', title: 'Show in folder' }),
        h('a', { class: 'ib', href: url, download: f.file, title: 'Download', 'aria-label': 'Download' }, icon('import')))));
}

function renderExports(main, list) {
  const q = SV.libQ.trim().toLowerCase();
  const items = list.filter((f) => !q || f.title.toLowerCase().includes(q));
  main.append(libBar('Your exports'));
  if (!items.length) main.append(h('div', { class: 'lib-empty' }, icon('export', 'xl'), h('h2', {}, list.length ? 'Nothing matches' : 'Nothing exported yet'),
    h('p', {}, 'Shorts you export from the editor land here, with their post caption.')));
  else main.append(h('div', { class: 'grid' }, ...items.map((f) => fileTile('export', '_', f))));
}

// --- watching and opening ---
function showPlayer(c, cl) {
  const s = cl.short;
  const v = h('video', { controls: true, autoplay: true, playsinline: true, preload: 'metadata' });
  const show = (kind) => {
    v.src = kind === 'short' ? `/media/libfile/short/${enc(c.id)}/${enc(s.file)}` : `/media/libfile/clip/${enc(c.id)}/${enc(cl.file)}`;
    for (const b of tabs.children) b.classList.toggle('on', b.dataset.k === kind);
  };
  const tabs = h('div', { class: 'seg full', role: 'radiogroup', 'aria-label': 'Which video' },
    s ? h('button', { role: 'radio', 'data-k': 'short', onclick: () => show('short') }, 'The short') : null,
    h('button', { role: 'radio', 'data-k': 'clip', onclick: () => show('clip') }, 'Raw clip'));
  const post = s?.post || '';
  openSheet(s ? s.title : `${c.display} · ${when(cl.start)}`, h('div', { class: 'player' },
    v,
    h('div', { class: 'side' }, tabs,
      h('div', { class: 'dim', style: 'font-size:12px' }, `${c.display} · ${when(cl.start)} · ${secs(cl.duration)}${cl.mood ? ` · ${MOODS[cl.mood] || cl.mood}` : ''}${cl.has_srt ? ' · has captions' : ''}`),
      post ? h('div', { class: 'post' }, post) : null,
      post ? btn('Copy post caption', async () => flashStatus((await copyText(post)) ? 'Post caption copied' : "Couldn't copy"), { cls: 'btn', ic: 'copy' }) : null,
      h('h3', { class: 'sub' }, 'Open in the editor'),
      btn(s ? (cl.editing.short ? 'Keep editing the short' : 'Edit the short') : 'Make a short from it', () => openInEditor(c, cl, 'short'), { cls: 'btn primary', ic: 'pencil' }),
      btn(cl.editing.raw ? 'Keep editing the raw clip' : 'Edit the raw clip by hand', () => openInEditor(c, cl, 'raw'), { cls: 'btn', ic: 'film' }),
      cl.editing.short ? btn(s ? 'Start the short over (back to the automatic one)' : 'Start the short over', () => openInEditor(c, cl, 'short', true), { cls: 'btn subdued', ic: 'refresh' }) : null,
      h('h3', { class: 'sub' }, 'Files'),
      s ? btn('Show the short in its folder', () => revealLib('short', c.id, s.file), { cls: 'btn', ic: 'folder' }) : null,
      btn('Show the raw clip in its folder', () => revealLib('clip', c.id, cl.file), { cls: 'btn', ic: 'folder' }))));
  $('#sheet .sheet-box').classList.add('wide');
  show(s ? 'short' : 'clip');
}
function showFile(kind, cid, f) {
  const v = h('video', { controls: true, autoplay: true, playsinline: true, src: `/media/libfile/${kind}/${enc(cid)}/${enc(f.file)}` });
  openSheet(f.title, h('div', { class: 'player' }, v, h('div', { class: 'side' },
    f.post ? h('div', { class: 'post' }, f.post) : null,
    btn('Copy post caption', async () => flashStatus((await copyText(f.post || f.title)) ? 'Post caption copied' : "Couldn't copy"), { cls: 'btn', ic: 'copy' }),
    btn('Show in folder', () => revealLib(kind, cid, f.file), { cls: 'btn', ic: 'folder' }))));
  $('#sheet .sheet-box').classList.add('wide');
}
async function revealLib(kind, cid, name) {
  const r = await api('/api/library/reveal', { method: 'POST', body: { kind, channel: cid, name } });
  if (r.error) flashStatus(r.error);
}
async function openInEditor(c, cl, mode, reset = false) {
  if (reset && !confirm('Start this short over? Your changes to it are put aside (kept as a backup file) and the automatic version comes back.')) return;
  await flushAll();                                       // never let a pending save overwrite what we're about to open
  flashStatus('Opening in the editor…');
  const r = await api('/api/library/open', { method: 'POST', body: { channel: c.id, clip: cl.name, mode, reset } });
  if (r.error) return flashStatus(r.error);
  closeSheet();
  setView('edit');
  if (reset || st.name === r.name) st.name = null;
  await openVideo(r.name);
  poll(true);
  SV.libKey = '';
}

// ================================================================ start ====
$('#sheetClose').addEventListener('click', () => $('#sheet .sheet-box').classList.remove('wide'));
new MutationObserver(() => { if ($('#sheet').hidden) $('#sheet .sheet-box').classList.remove('wide'); }).observe($('#sheet'), { attributes: true, attributeFilter: ['hidden'] });
$('#emptyCard .row')?.append(btn('Open the Library', () => setView('library'), { cls: 'btn', ic: 'library' }));
buildSetup();
setView(localStorage.getItem('view') || 'watch');
if (SV.view !== 'watch') pollStudio();
