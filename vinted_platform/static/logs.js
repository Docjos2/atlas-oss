// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Atlas contributors
/* Atlas Logs page: what each site, snipe, scan and photo check did, newest first.
   People copy it into Discord when something breaks, so everything shown here has already
   been scrubbed by the server (keys, proxies, cookies, emails, phone numbers, home folders). */
(() => {
  'use strict';

  const A = window.Atlas;
  if (!A) return;
  const { esc, api, toast, icon, hydrateIcons, siteLabel, siteIcon, timeAgo, copyText } = A;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const TAIL_MS = 4000;
  const LIMIT = 200;
  const LEVEL_WORD = { debug: 'Debug', info: 'Info', warn: 'Warn', error: 'Error' };
  const SOURCE_WORD = { site: 'Site', scan: 'Scan', poller: 'Scanner', photo_check: 'Photo check', auto_check: 'Auto check', atlas_ai: 'Atlas AI', alerts: 'Alerts', proxy: 'Proxy', web: 'App' };
  const HEALTH_WORD = { ok: 'Working', blocked: 'Blocked', error: 'Failing', unknown: 'No scans yet' };

  const L = {
    filter: { site: '', snipe: '', source: '', level: '', q: '' },
    events: [],
    latest: 0,
    health: {},
    sites: [],
    snipes: [],
    paused: false,
    timer: 0,
    loading: false,
    loaded: false,
  };

  const visible = () => A.state.tab === 'logs' && !document.hidden;

  function query(extra = {}) {
    const q = new URLSearchParams({ limit: String(LIMIT) });
    Object.entries({ ...L.filter, ...extra }).forEach(([k, v]) => { if (v) q.set(k, String(v)); });
    return q.toString();
  }

  /* -------------------------------------------------------------- render */
  function siteTabs() {
    const host = $('#logs-site-tabs');
    if (!host) return;
    const ids = L.sites.length ? L.sites : Object.keys(L.health);
    const tabs = [{ id: '', label: 'All' }, ...ids.map((id) => ({ id, label: siteLabel(id) }))];
    host.innerHTML = tabs.map((t) => {
      const h = L.health[t.id];
      const bad = h && (h.status === 'blocked' || h.status === 'error');
      return `<button class="mtab" role="tab" type="button" data-log-site="${esc(t.id)}" aria-selected="${L.filter.site === t.id}" title="${esc(t.id ? siteLabel(t.id, true) : 'Every marketplace')}">
        ${t.id ? siteIcon(t.id) : ''}<span>${esc(t.label)}</span>${bad ? `<span class="mtab__warn" aria-label="${esc(HEALTH_WORD[h.status])}">${esc(HEALTH_WORD[h.status])}</span>` : ''}
      </button>`;
    }).join('');
  }

  function snipeSelect() {
    const sel = $('#logs-snipe');
    if (!sel) return;
    const cur = L.filter.snipe;
    sel.innerHTML = `<option value="">Every snipe</option>${L.snipes.map((s) => `<option value="${esc(s.id)}" ${s.id === cur ? 'selected' : ''}>${esc(s.name || s.id)}${s.enabled ? '' : ' (paused)'}</option>`).join('')}`;
    $('#logs-source').value = L.filter.source;
    $('#logs-level').value = L.filter.level;
    if (document.activeElement !== $('#logs-q')) $('#logs-q').value = L.filter.q;
  }

  /* One line per site: is it working, when it last worked, the last error. A row opens that site's log. */
  function healthHtml() {
    const ids = (L.filter.site ? [L.filter.site] : (L.sites.length ? L.sites : Object.keys(L.health)));
    const rows = ids.map((id) => L.health[id] || { site: id, status: 'unknown' }).filter(Boolean);
    if (!rows.length) return '';
    /* A blocked site: one quiet line that a proxy of their own can help, with the way to Settings. */
    const hint = rows.some((h) => h.status === 'blocked')
      ? '<p class="t3 sm loghealth__hint">A site that keeps blocking scans may work through a proxy of your own. <button class="linkbtn" type="button" data-act="open-settings" data-sec="scanning">Add one in Settings</button></p>'
      : '';
    return rows.map((h) => {
      const st = h.status || 'unknown';
      const ok = h.last_ok_at ? `last worked ${timeAgo(h.last_ok_at)}` : 'not worked yet';
      const err = h.last_error_at ? `last error ${timeAgo(h.last_error_at)}${h.last_error ? `: ${h.last_error}` : ''}` : 'no errors';
      return `<button class="healthrow" type="button" data-log-site="${esc(h.site)}" data-state="${esc(st)}" title="Show only ${esc(siteLabel(h.site, true))}">
        ${siteIcon(h.site)}<b class="healthrow__name">${esc(siteLabel(h.site))}</b>
        <span class="healthrow__state">${esc(HEALTH_WORD[st] || st)}</span>
        <span class="healthrow__ok">${esc(ok)}</span>
        <span class="healthrow__err clip">${esc(err)}</span>
      </button>`;
    }).join('') + hint;
  }

  function time(ts) {
    const d = new Date(Number(ts || 0) * 1000);
    const p = (n) => String(n).padStart(2, '0');
    return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }

  const DETAIL_KEYS = ['status', 'items', 'new', 'ms', 'blocked', 'proxy', 'error_type', 'error', 'grade', 'score', 'reason', 'used', 'cap', 'retry_in_s', 'provider', 'cached'];
  function detailText(det) {
    if (!det || typeof det !== 'object') return '';
    return DETAIL_KEYS.filter((k) => det[k] !== undefined && det[k] !== null && det[k] !== '' && det[k] !== false)
      .map((k) => `${k}=${k === 'provider' && String(det[k]).toLowerCase() === 'atlas' ? 'Atlas AI' : typeof det[k] === 'object' ? JSON.stringify(det[k]) : det[k]}`).join('  ');
  }
  function lineHtml(ev, fresh) {
    const where = [SOURCE_WORD[ev.source] || ev.source, ev.site ? siteLabel(ev.site) : '', ev.snipe_name || ''].filter(Boolean).join(' / ');
    const det = detailText(ev.details);
    const tb = ev.details && ev.details.traceback;
    return `<div class="logline ${fresh ? 'is-fresh' : ''}" data-level="${esc(ev.level)}" data-id="${esc(ev.id)}">
      <span class="logline__t" title="${esc(new Date(Number(ev.ts || 0) * 1000).toLocaleString())}">${esc(time(ev.ts))}</span>
      <span class="logline__lv">${esc(LEVEL_WORD[ev.level] || ev.level)}</span>
      <span class="logline__msg"><span class="logline__where">${esc(where)}</span> ${esc(ev.message || '')}${det ? `<span class="logline__det">${esc(det)}</span>` : ''}${tb ? `<details class="logline__tb"><summary>Traceback</summary><pre>${esc(tb)}</pre></details>` : ''}</span>
    </div>`;
  }

  function emptyHtml() {
    const filtered = Object.values(L.filter).some(Boolean);
    return `<div class="empty sky sky--soft logempty">
      <div class="empty__title">${filtered ? 'Nothing matches these filters.' : 'Nothing logged yet.'}</div>
      <p class="t2 sm">${filtered ? 'Try All, or clear the search.' : 'Lines appear here after the next scan: each site, each snipe and each photo check.'}</p>
      ${filtered ? '<button class="btn btn--primary" type="button" data-log-clear>Show everything</button>' : '<button class="btn btn--primary" type="button" data-act="scan-all"><i data-icon="repeat"></i>Scan now</button>'}
    </div>`;
  }

  function renderAll() {
    siteTabs();
    snipeSelect();
    const health = $('#logs-health');
    if (health) {
      health.innerHTML = healthHtml();
      health.hidden = !health.innerHTML.trim();
    }
    const list = $('#logs-list');
    if (list) list.innerHTML = L.events.length ? L.events.map((e) => lineHtml(e, false)).join('') : emptyHtml();
    renderPause();
    renderNavCount();
    const root = $('#view-logs');
    if (root) hydrateIcons(root);
  }

  function renderPause() {
    const btn = $('#logs-pause');
    if (!btn) return;
    btn.setAttribute('aria-pressed', String(L.paused));
    btn.innerHTML = `${icon(L.paused ? 'play' : 'pause', 14)}<span>${L.paused ? 'Resume' : 'Pause'}</span>`;
    btn.title = L.paused ? 'Show new lines as they are written' : 'Stop new lines from appearing';
  }

  /* The nav shows how many sites are failing right now. */
  function renderNavCount() {
    const n = Object.values(L.health).filter((h) => h.status === 'blocked' || h.status === 'error').length;
    const el = $('#nav-count-logs');
    if (el) {
      el.textContent = n ? String(n) : '';
      el.title = n ? `${n} site${n === 1 ? '' : 's'} failing` : '';
    }
  }

  /* -------------------------------------------------------------- data */
  async function load() {
    if (L.loading) return;
    L.loading = true;
    try {
      const data = await api(`/api/logs?${query()}`, { silent: true });
      L.events = data.events || [];
      L.latest = Number(data.latest_id || 0);
      L.health = data.health || {};
      L.sites = data.sites || [];
      L.snipes = data.snipes || [];
      L.loaded = true;
      renderAll();
      emitHealth();
    } catch (err) {
      const list = $('#logs-list');
      if (list && !L.events.length) list.innerHTML = '<div class="empty"><div class="empty__title">The log could not be loaded. Try again in a moment.</div></div>';
    } finally {
      L.loading = false;
    }
  }

  /* Live tail: only lines newer than the last one shown. They join at the top; when the user
     has scrolled down, the scroll moves with them so what they are reading stays put. */
  async function tail() {
    if (!visible() || L.paused || L.loading || !L.loaded) return;
    try {
      const data = await api(`/api/logs?${query({ since: L.latest })}`, { silent: true });
      L.health = data.health || L.health;
      const fresh = (data.events || []).filter((e) => Number(e.id || 0) > L.latest || !e.id);
      if (data.latest_id) L.latest = Math.max(L.latest, Number(data.latest_id));
      siteTabs();
      const health = $('#logs-health');
      if (health && document.activeElement && !health.contains(document.activeElement)) health.innerHTML = healthHtml();
      renderNavCount();
      emitHealth();
      if (!fresh.length) return;
      const list = $('#logs-list');
      if (!list) return;
      if (!L.events.length) list.innerHTML = '';
      const sc = document.scrollingElement || document.documentElement;
      const main = $('#main');
      const scroller = main && main.scrollHeight > main.clientHeight + 1 && getComputedStyle(main).overflowY !== 'visible' ? main : sc;
      const anchor = list.firstElementChild;
      const before = anchor ? anchor.getBoundingClientRect().top : 0;
      list.insertAdjacentHTML('afterbegin', fresh.map((e) => lineHtml(e, true)).join(''));
      L.events = [...fresh, ...L.events].slice(0, 1000);
      $$('.logline', list).slice(1000).forEach((el) => el.remove());
      if (anchor && scroller.scrollTop > 8) scroller.scrollTop += anchor.getBoundingClientRect().top - before;
      setTimeout(() => $$('.logline.is-fresh', list).forEach((el) => el.classList.remove('is-fresh')), 2500);
      $('#logs-status').textContent = `${fresh.length} new log line${fresh.length === 1 ? '' : 's'}`;
    } catch (err) {
      /* next tick */
    }
  }

  function schedule() {
    clearInterval(L.timer);
    L.timer = setInterval(tail, TAIL_MS);
  }

  /* Other pages (the Deals feed) show a quiet "site blocked" link from the same data. */
  function emitHealth() {
    document.dispatchEvent(new CustomEvent('atlas:site-health', { detail: { health: L.health } }));
  }

  async function bundle() {
    const data = (await api('/api/logs/bundle?lines=120', { silent: false })) || {};
    /* Atlas AI is named as Atlas AI in what gets copied, like everywhere else. */
    const named = (t) => String(t || '').replace(/^(AI provider: )atlas$/m, '$1Atlas AI');
    return { ...data, text: named(data.text), discord: named(data.discord) };
  }

  /* -------------------------------------------------------------- events */
  function setFilter(patch) {
    L.filter = { ...L.filter, ...patch };
    L.events = [];
    L.latest = 0;
    load();
  }

  document.addEventListener('atlas:tab', (e) => {
    if (e.detail && e.detail.tab === 'logs') {
      if (A.state.logsFilter) {
        L.filter = { ...L.filter, ...A.state.logsFilter };
        A.state.logsFilter = null;
      }
      load();
      schedule();
    } else {
      clearInterval(L.timer);
    }
  });
  document.addEventListener('atlas:logs-filter', (e) => {
    const f = e.detail || {};
    L.filter = { ...L.filter, site: f.site || '', source: f.source || '', snipe: f.snipe || '' };
    A.state.logsFilter = null;
    load();
  });
  document.addEventListener('visibilitychange', () => { if (visible()) tail(); });

  document.addEventListener('click', async (event) => {
    const t = event.target;
    if (!t.closest || !t.closest('#view-logs')) return;
    const siteBtn = t.closest('[data-log-site]');
    if (siteBtn) {
      setFilter({ site: siteBtn.dataset.logSite || '' });
      return;
    }
    if (t.closest('[data-log-clear]')) {
      L.filter = { site: '', snipe: '', source: '', level: '', q: '' };
      load();
      return;
    }
    if (t.closest('#logs-pause')) {
      L.paused = !L.paused;
      renderPause();
      if (!L.paused) tail();
      return;
    }
    const copyBtn = t.closest('#logs-copy-discord, #logs-copy-full, #logs-download');
    if (!copyBtn) return;
    copyBtn.disabled = true;
    try {
      const b = await bundle();
      if (copyBtn.id === 'logs-copy-discord') {
        if (await copyText(b.discord || '', 'Support log')) toast('Copied. Paste it into the Atlas Discord.', 'good');
      } else if (copyBtn.id === 'logs-copy-full') {
        if (await copyText(b.text || '', 'Full log')) toast('Full log copied. Too long for one message: use Download for Discord.', 'good');
      } else {
        const blob = new Blob([`${b.text || ''}\n`], { type: 'text/plain' });
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = `atlas-log-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.txt`;
        document.body.appendChild(a);
        a.click();
        setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 0);
      }
    } catch (err) {
      /* toasted by api() */
    } finally {
      copyBtn.disabled = false;
    }
  });
  document.addEventListener('change', (event) => {
    const t = event.target;
    if (t.id === 'logs-snipe') setFilter({ snipe: t.value });
    else if (t.id === 'logs-source') setFilter({ source: t.value });
    else if (t.id === 'logs-level') setFilter({ level: t.value });
  });
  let qTimer = 0;
  document.addEventListener('input', (event) => {
    if (event.target.id !== 'logs-q') return;
    clearTimeout(qTimer);
    const v = event.target.value.trim();
    qTimer = setTimeout(() => setFilter({ q: v }), 300);
  });

  /* Site health for the rest of the app (Deals shows "Facebook blocked, see logs"), refreshed
     every minute without opening the Logs page. */
  async function pollHealth() {
    if (document.hidden || A.state.tab === 'logs' || !A.state.me) return;
    try {
      const data = await api('/api/logs?limit=1', { silent: true });
      L.health = data.health || {};
      L.sites = data.sites || L.sites;
      renderNavCount();
      emitHealth();
    } catch (err) {
      /* quiet */
    }
  }
  document.addEventListener('atlas:ready', () => {
    pollHealth();
    setInterval(pollHealth, 60000);
  });
})();
