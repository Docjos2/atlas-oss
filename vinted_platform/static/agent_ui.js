// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Atlas contributors
/* Atlas free app: the assistant and the artifacts.
   - The AI side bar (#ax-chat-drawer) is reachable from every tab; the same
     conversation moves into the full Chat tab when you open it.
   - Things the assistant makes (deals, photo checks, snipe lists, drafts) are
     artifacts: compact cards in chat that open in one right-hand pane on
     desktop and a pull-up sheet on phones.
   Everything here calls the real server; nothing is simulated. */
(() => {
  'use strict';

  const A = window.Atlas;
  if (!A) return;
  const { esc, icon } = A;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

  const THEME_KEY = 'atlas_theme';
  const PANE_W_KEY = 'atlas_pane_width';
  const SIDEBAR_KEY = 'atlas_sidebar_collapsed';
  const MODEL_KEY = 'atlas_chat_model';
  const SENSITIVE_RE = /(?:cookie|password|passwd|secret|token|api[_-]?key|authorization|session|bearer|credential)/i;

  const ui = {
    drawerOpen: false,
    paneOpen: false,
    artifacts: [],
    active: '',
    history: [],
    streaming: false,
    abortCtrl: null,
    attached: null,
    turnSeq: 0,
    model: '',
    images: [],   // pictures waiting in the composer: memory only, never saved anywhere
    picSeq: 0,
  };

  const isMobile = () => window.innerWidth < 768;
  const isOverlay = () => window.innerWidth <= 1100;
  const onChatTab = () => A.state.tab === 'agent';

  function maskSensitive(obj, depth = 0) {
    if (depth > 7) return '…';
    if (Array.isArray(obj)) return obj.slice(0, 40).map((x) => maskSensitive(x, depth + 1));
    if (obj && typeof obj === 'object') {
      const out = {};
      Object.entries(obj).forEach(([k, v]) => { out[k] = SENSITIVE_RE.test(k) ? '••••' : maskSensitive(v, depth + 1); });
      return out;
    }
    if (typeof obj === 'string' && obj.length > 28 && /^(?:vp_|sk-|apik_|v\^1\.1#)/.test(obj)) return '••••';
    return obj;
  }

  function renderMarkdown(md) {
    const safe = esc(String(md || '').replace(/\s—\s/g, ': ').replace(/—/g, '-'));
    let html = '';
    let inUl = false;
    safe.split(/\r?\n/).forEach((raw) => {
      const line = raw.trim();
      if (!line) {
        if (inUl) { html += '</ul>'; inUl = false; }
        return;
      }
      const f = line.replace(/`([^`]+)`/g, '<code>$1</code>').replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
      if (/^[-*]\s+/.test(line)) {
        if (!inUl) { html += '<ul>'; inUl = true; }
        html += `<li>${f.replace(/^[-*]\s+/, '')}</li>`;
      } else {
        if (inUl) { html += '</ul>'; inUl = false; }
        html += `<p>${f}</p>`;
      }
    });
    if (inUl) html += '</ul>';
    return html;
  }
  /* Profit maths is a paid feature. The assistant's text can include it, so free plans see it without the numbers. */
  function gateText(md) {
    if (A.plan().paid) return md;
    return String(md || '')
      .replace(/,?\s*est\. profit \*\*\$[\d,.]+\*\*/gi, '')
      .replace(/,?\s*max buy \*\*\$[\d,.]+\*\*/gi, '')
      .replace(/,?\s*est\. net \$[\d,.]+ \([\d.]+% ROI\)/gi, '')
      .replace(/\s*·\s*est\. net \$[\d,.]+/gi, '')
      .replace(/,?\s*resale \$[\d,.]+/gi, '')
      .replace(/,\s*profit unknown/gi, '');
  }
  /* With no AI key the server answers a question with a list of commands; say it as Atlas would. */
  function voiceText(md) {
    const t = String(md || '');
    if (!/^Atlas is online/.test(t)) return t;
    const names = availableCommands().filter((c) => !c.needs_args && !c.ai && c.name !== '/help').slice(0, 3).map((c) => `\`${c.name}\``);
    const list = (names.length ? names : ['`/scan`', '`/deals`', '`/watchlists`']).join(', ');
    const how = A.atlasOffered && A.atlasOffered() ? 'once you have Atlas AI credits or your own key (see the note above, or **Settings, AI model**)' : 'once you add your AI key in **Settings, AI model**';
    return `I can answer questions like that ${how}. These work right now: ${list}. Type \`/help\` to see every command.`;
  }
  /* What each tool step is doing, in plain words. */
  const STEP_WORDS = {
    vinted_deals_list: 'Looking through your deals',
    vinted_watchlist_list: 'Reading your snipes',
    vinted_scan_now: 'Scanning your live snipes',
    atlas_profit_math: 'Working out the profit',
    atlas_starter_presets: 'Loading the starter presets',
    vinted_ebay_comps: 'Checking eBay sold prices',
    atlas_status: 'Looking at your snipes and deals',
    oss_cloud_feature_notice: 'Checking what the free app includes',
    atlas_help: 'Listing the commands',
    atlas_snipe_update: 'Updating the snipe',
    atlas_snipe_delete: 'Finding the snipe',
    atlas_deal_detail: 'Opening the deal',
    atlas_deal_dismiss: 'Hiding the deal',
    atlas_deal_evaluate: 'Grading the deal',
    atlas_listing_link: 'Looking up the listing',
    atlas_sites: 'Listing the marketplaces',
    atlas_ai_status: 'Checking your AI',
    atlas_credits: 'Reading your Atlas AI balance',
    atlas_active_hours: 'Checking the scan hours',
    atlas_check_pictures: 'Checking your pictures',
  };
  function stepWords(ev) {
    const name = String(ev.name || '');
    const label = String(ev.label || '').replace(/(?:…|\.\.\.)\s*$/, '').trim();
    if (name === 'atlas_ask_model') return label || 'Asking your AI model';
    if (name === 'atlas_verify_photo') return label.replace(/^Verifying listing photos/, 'Checking the photos') || 'Checking the photos';
    if (STEP_WORDS[name]) return STEP_WORDS[name];
    return label ? label.charAt(0).toUpperCase() + label.slice(1).replace(/_/g, ' ') : 'Working';
  }
  const fmtDur = (ms) => {
    const s = Math.max(0, Number(ms || 0)) / 1000;
    if (s < 1) return `${Math.max(1, Math.round(ms || 1))}ms`;
    if (s < 60) return `${s.toFixed(1)}s`;
    return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  };

  /* ------------------------------------------------------------ theme + rail */
  function initTheme() {
    const root = document.documentElement;
    const btn = $('#ax-theme-toggle');
    const meta = $('#meta-theme-color');
    const apply = (t) => {
      const mode = t === 'light' ? 'light' : 'dark';
      root.setAttribute('data-theme', mode);
      if (btn) {
        btn.innerHTML = icon(mode === 'dark' ? 'sun' : 'moon');
        btn.title = mode === 'dark' ? 'Switch to the light theme' : 'Switch to the dark theme';
      }
      if (meta) meta.setAttribute('content', mode === 'dark' ? '#0d0b14' : '#fcfbf8');
      try { localStorage.setItem(THEME_KEY, mode); } catch (_) { /* private mode */ }
    };
    apply(root.getAttribute('data-theme') || 'dark');
    btn?.addEventListener('click', () => apply(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark'));
  }
  function initRail() {
    const shell = $('#ax-shell');
    const btn = $('#ax-sidebar-toggle');
    try {
      if (localStorage.getItem(SIDEBAR_KEY) === '1' && window.innerWidth > 900) shell.classList.add('is-sidebar-collapsed');
    } catch (_) { /* ignore */ }
    const sync = () => btn.setAttribute('aria-expanded', String(window.innerWidth > 900 ? !shell.classList.contains('is-sidebar-collapsed') : shell.classList.contains('is-rail-open')));
    sync();
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (window.innerWidth > 900) {
        const collapsed = shell.classList.toggle('is-sidebar-collapsed');
        try { localStorage.setItem(SIDEBAR_KEY, collapsed ? '1' : '0'); } catch (_) { /* ignore */ }
      } else {
        shell.classList.remove('is-sidebar-collapsed');
        shell.classList.toggle('is-rail-open');
      }
      sync();
    });
    $('#main').addEventListener('click', () => {
      if (shell.classList.contains('is-rail-open')) {
        shell.classList.remove('is-rail-open');
        sync();
      }
    });
  }

  /* ------------------------------------------------------------ right column */
  function syncSide() {
    const shell = $('#ax-shell');
    const drawer = $('#ax-chat-drawer');
    const pane = $('#ax-pane');
    const chat = $('#ax-agent-chat');
    const chatTab = onChatTab();
    const mobile = isMobile();
    const showDrawer = ui.drawerOpen && !chatTab;
    const showPane = ui.paneOpen && (mobile || chatTab || !showDrawer);
    // One conversation, two homes: the Chat tab or the side bar.
    const home = chatTab ? $('#ax-chat-slot-view') : $('#ax-chat-slot-drawer');
    if (chat && chat.parentElement !== home) home.appendChild(chat);
    drawer.hidden = !showDrawer;
    pane.hidden = !showPane;
    pane.setAttribute('data-open', String(showPane));
    shell.classList.toggle('has-side', (showDrawer || showPane) && !mobile);
    shell.classList.toggle('has-drawer', showDrawer && !showPane);
    shell.classList.toggle('has-pane', showPane && !showDrawer);
    // The snipe editor stays docked beside the list (no scrim) down to tablet width, so the list stays usable.
    const editing = showPane && ui.active === 'edit';
    shell.classList.toggle('is-editing', editing && !mobile);
    pane.classList.toggle('is-editor', editing);
    const backdrop = $('#ax-sheet-backdrop');
    backdrop.hidden = !((showDrawer || showPane) && isOverlay() && !(editing && !mobile));
    backdrop.style.zIndex = mobile ? '45' : '34';
    $('#ax-chat-toggle').setAttribute('aria-expanded', String(showDrawer));
    $('#ax-pane-toggle').setAttribute('aria-expanded', String(showPane));
    if (mobile) pane.style.zIndex = showDrawer ? '55' : '';
  }
  function openDrawer(focus = true) {
    if (onChatTab()) {
      focusComposer();
      return;
    }
    ui.drawerOpen = true;
    if (!isMobile()) ui.paneOpen = false;
    syncSide();
    scrollToEnd();
    if (focus) focusComposer();
  }
  function closeDrawer() {
    ui.drawerOpen = false;
    syncSide();
  }
  function closeDrawerOnMobile() {
    if (isMobile() && ui.drawerOpen) closeDrawer();
  }
  function openPane() {
    ui.paneOpen = true;
    if (!onChatTab() && !isMobile()) ui.drawerOpen = false;
    syncSide();
    renderPane();
  }
  /* Closing the pane ends the snipe editor; unsaved changes are asked about first. */
  async function closePane(force) {
    const editing = ui.artifacts.some((a) => a.key === 'edit');
    if (editing && force !== true && A.editorDirty && A.editorDirty()) {
      if (!(await A.confirmDiscard())) return false;
    }
    if (editing) {
      ui.artifacts = ui.artifacts.filter((a) => a.key !== 'edit');
      if (ui.active === 'edit') ui.active = ui.artifacts.length ? ui.artifacts[ui.artifacts.length - 1].key : '';
    }
    ui.paneOpen = false;
    $('#ax-shell').classList.remove('is-pane-wide');
    $('#ax-pane-expand').setAttribute('aria-pressed', 'false');
    A.state.openDealId = '';
    A.state.openSnipeId = '';
    $$('.dealrow.is-open, .itemrow.is-open').forEach((r) => {
      r.classList.remove('is-open');
      r.removeAttribute('aria-current');
    });
    syncSide();
    if (editing && A.editorClosed) A.editorClosed();
    return true;
  }

  function initSide() {
    $('#ax-chat-toggle').addEventListener('click', () => (ui.drawerOpen && !onChatTab() ? closeDrawer() : openDrawer()));
    $('#ax-drawer-close').addEventListener('click', closeDrawer);
    $('#ax-drawer-expand').addEventListener('click', () => {
      ui.drawerOpen = false;
      A.setTab('agent');
    });
    $('#ax-pane-toggle').addEventListener('click', () => (ui.paneOpen ? closePane() : openPane()));
    $('#ax-pane-close').addEventListener('click', closePane);
    $('#ax-sheet-backdrop').addEventListener('click', () => {
      if (ui.paneOpen && (isMobile() || !ui.drawerOpen)) closePane();
      else closeDrawer();
    });
    $('#ax-pane-expand').addEventListener('click', () => {
      const wide = $('#ax-shell').classList.toggle('is-pane-wide');
      $('#ax-pane-expand').setAttribute('aria-pressed', String(wide));
    });
    $('#ax-pane-snap').addEventListener('click', toggleSnap);
    initSheetDrag($('#ax-sheet-handle'), toggleSnap, closePane);
    initSheetDrag($('#ax-chat-drawer .sheet-handle'), null, closeDrawer);

    try {
      const w = parseInt(localStorage.getItem(PANE_W_KEY) || '', 10);
      if (w >= 360 && w <= 760) document.documentElement.style.setProperty('--ax-pane-w', `${w}px`);
    } catch (_) { /* ignore */ }
    const resizer = $('#ax-pane-resizer');
    let dragging = false;
    resizer.addEventListener('pointerdown', (e) => {
      dragging = true;
      resizer.classList.add('is-dragging');
      resizer.setPointerCapture?.(e.pointerId);
    });
    window.addEventListener('pointermove', (e) => {
      if (!dragging) return;
      const w = Math.max(360, Math.min(760, window.innerWidth - e.clientX));
      document.documentElement.style.setProperty('--ax-pane-w', `${w}px`);
      try { localStorage.setItem(PANE_W_KEY, String(w)); } catch (_) { /* ignore */ }
    });
    window.addEventListener('pointerup', () => {
      if (!dragging) return;
      dragging = false;
      resizer.classList.remove('is-dragging');
    });
    resizer.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      const cur = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--ax-pane-w'), 10) || 440;
      const w = Math.max(360, Math.min(760, cur + (e.key === 'ArrowLeft' ? 24 : -24)));
      document.documentElement.style.setProperty('--ax-pane-w', `${w}px`);
    });

    window.addEventListener('resize', () => syncSide());
    document.addEventListener('atlas:tab', (e) => {
      if (e.detail && e.detail.tab === 'agent') ui.drawerOpen = false;
      syncSide();
      if (onChatTab()) {
        scrollToEnd();
        if (!isMobile()) focusComposer();
      }
    });
  }
  function toggleSnap() {
    const pane = $('#ax-pane');
    pane.setAttribute('data-snap', pane.getAttribute('data-snap') === '92' ? '60' : '92');
  }
  function initSheetDrag(handle, onTap, onClose) {
    if (!handle) return;
    let y0 = null;
    handle.addEventListener('pointerdown', (e) => {
      y0 = e.clientY;
      handle.setPointerCapture?.(e.pointerId);
    });
    handle.addEventListener('pointerup', (e) => {
      if (y0 === null) return;
      const dy = e.clientY - y0;
      y0 = null;
      const pane = $('#ax-pane');
      if (dy > 70) {
        if (onTap && pane.getAttribute('data-snap') === '92') pane.setAttribute('data-snap', '60');
        else onClose();
      } else if (dy < -50 && onTap) pane.setAttribute('data-snap', '92');
      else if (Math.abs(dy) < 6 && onTap) onTap();
      else if (Math.abs(dy) < 6 && !onTap) onClose();
    });
  }

  /* ---------------------------------------------------------------- artifacts */
  const KIND_LABEL = { edit: '', deal: 'Deal', verify: 'Photo check', deals: 'Deals', snipe: 'Snipe', snipes: 'Snipes', comps: 'eBay comps', autobuy: 'Buying', draft: 'Snipe draft', profit: 'Profit maths' };
  const KIND_ICON = { edit: 'edit', deal: 'tag', verify: 'image', deals: 'list', snipe: 'eye', snipes: 'eye', comps: 'trend', autobuy: 'cart', draft: 'spark', profit: 'dollar' };

  function artKey(spec) {
    if (spec.kind === 'edit') return 'edit';
    if (spec.kind === 'deal' || spec.kind === 'verify' || spec.kind === 'snipe') return `${spec.kind}:${spec.id}`;
    if (spec.kind === 'comps') return `comps:${spec.title || ''}`;
    if (spec.kind === 'draft') return `draft:${spec.sentence || ''}`;
    return spec.kind;
  }
  function artTitle(art) {
    if (art.kind === 'edit') return art.title || 'Snipe';
    if (art.kind === 'deal' || art.kind === 'verify') {
      const d = A.dealById(art.id) || art.deal;
      return (d && d.title) || (art.kind === 'deal' ? 'Deal' : 'Photo check');
    }
    if (art.kind === 'snipe') {
      const w = A.state.watchlists.find((x) => x.id === art.id);
      return w ? w.name || w.query : 'Snipe';
    }
    return art.title || KIND_LABEL[art.kind] || 'Artifact';
  }
  function openArtifact(spec, opts = {}) {
    const key = artKey(spec);
    let art = ui.artifacts.find((a) => a.key === key);
    if (art) Object.assign(art, spec);
    else {
      art = { ...spec, key };
      ui.artifacts.push(art);
      if (ui.artifacts.length > 8) ui.artifacts.shift();
    }
    ui.active = key;
    if (opts.background && !ui.paneOpen) return art;
    if (opts.snap) $('#ax-pane').setAttribute('data-snap', opts.snap);
    openPane();
    if (opts.flash) flashPane();
    return art;
  }
  async function closeArtifact(key, opts = {}) {
    const i = ui.artifacts.findIndex((a) => a.key === key);
    if (i < 0) return true;
    if (key === 'edit' && !opts.force && A.editorDirty && A.editorDirty()) {
      if (!(await A.confirmDiscard())) return false;
    }
    const at = ui.artifacts.findIndex((a) => a.key === key);
    if (at < 0) return true;
    ui.artifacts.splice(at, 1);
    if (ui.active === key) ui.active = ui.artifacts.length ? ui.artifacts[Math.min(at, ui.artifacts.length - 1)].key : '';
    if (!ui.artifacts.length) await closePane(true);
    else {
      syncSide();
      renderPane();
    }
    if (key === 'edit' && A.editorClosed) A.editorClosed();
    return true;
  }
  function flashPane() {
    const body = $('#ax-pane-body');
    body.classList.remove('ax-flash');
    void body.offsetWidth;
    body.classList.add('ax-flash');
    const badge = $('#ax-pane-updated');
    badge.hidden = false;
    clearTimeout(badge._t);
    badge._t = setTimeout(() => { badge.hidden = true; }, 2200);
  }

  function renderPane() {
    const body = $('#ax-pane-body');
    const foot = $('#ax-pane-foot');
    const tabs = $('#ax-pane-tabs');
    const link = $('#ax-pane-link');
    if (!ui.paneOpen) return;
    const art = ui.artifacts.find((a) => a.key === ui.active);
    tabs.innerHTML = ui.artifacts.map((a) => `
      <button class="arttab" type="button" role="tab" aria-selected="${a.key === ui.active}" data-art="${esc(a.key)}" title="${esc(KIND_LABEL[a.kind])}: ${esc(artTitle(a))}">
        ${icon(KIND_ICON[a.kind] || 'spark', 14)}<span>${esc(artTitle(a))}</span>
        <span class="arttab__x" role="button" data-art-close="${esc(a.key)}" aria-label="Close ${esc(artTitle(a))}">${icon('x', 14)}</span>
      </button>`).join('');
    link.hidden = true;
    foot.hidden = true;
    foot.innerHTML = '';
    foot.classList.remove('artpane__foot--form');
    if (!art) {
      $('#ax-pane-kind').textContent = '';
      $('#ax-pane-title').textContent = 'Artifacts';
      body.innerHTML = '<div class="paneempty"><b>Nothing open yet</b><p>Open a deal or a snipe and it shows here.</p><button class="btn" type="button" data-act="goto" data-tab="deals">Open Deals</button></div>';
      return;
    }
    $('#ax-pane-kind').textContent = KIND_LABEL[art.kind] || '';
    $('#ax-pane-title').textContent = artTitle(art);
    const R = RENDER[art.kind] || RENDER.unknown;
    R(art, body, foot, link);
    A.hydrateIcons(body);
    A.hydrateIcons(foot);
    foot.hidden = !foot.innerHTML.trim();
  }
  /* Atlas AI error codes that can come back from chat or a photo check. */
  const ATLAS_CODE_RE = /\batlas_ai_[a-z_]+\b/;
  function atlasCode(...vals) {
    for (const v of vals) {
      const m = String(v == null ? '' : (typeof v === 'object' ? JSON.stringify(v) : v)).match(ATLAS_CODE_RE);
      if (m) return m[0];
    }
    return '';
  }
  /* One plain line plus the way out: a one-click refill when credits ran out, Settings for a bad key. */
  function atlasNoticeHtml(code) {
    if (code === 'atlas_ai_no_credits') {
      const packs = (A.atlasPacks && A.atlasPacks()) || [];
      const pack = packs.find((p) => p.popular) || packs[0];
      const gets = pack && A.atlasPackGets ? A.atlasPackGets(pack) : '';
      /* The reply above already says the credits ran out; this adds what a refill buys. */
      const what = gets ? `The ${pack.label || 'next'} pack is ${gets}, paid once.` : A.errorText(code);
      return `<div class="ainote ainote--pitch" role="status"><span>${esc(what)}</span>${A.atlasRefillHtml ? A.atlasRefillHtml({ from: 'chat' }) : ''}</div>`;
    }
    const action = code === 'atlas_ai_key_invalid'
      ? '<button class="btn btn--sm" type="button" data-act="atlas-ai-settings">Open Atlas AI settings</button>'
      : '';
    return `<div class="ainote" role="status"><span>${esc(A.errorText(code))}</span>${action}</div>`;
  }
  /* Atlas AI is only ever called Atlas AI; other providers keep their own model names. */
  function modelName(v) {
    const o = v || {};
    if (o.provider === 'atlas' || /^atlas[-_ ]/i.test(String(o.model || ''))) return 'Atlas AI';
    return o.model_label || o.model || '';
  }
  const btn = (label, act, opts = {}) => `<button class="btn ${opts.primary ? 'btn--primary' : ''}" type="button" data-act="${act}" ${opts.id ? `data-id="${esc(opts.id)}"` : ''} ${opts.extra || ''}>${opts.icon ? icon(opts.icon, 14) : ''}<span>${esc(label)}</span></button>`;

  function minidealHtml(d) {
    return `<button class="minideal" type="button" data-act="art-deal" data-id="${esc(d.id)}">
      ${A.thumbHtml(d, 'thumb--40')}
      <span class="minideal__t"><b>${esc(d.title || 'Listing')}</b><span>${A.siteIcon(d.site)}${esc(A.siteLabel(d.site))}, ${esc(A.timeAgo(d.created_at))}</span></span>
      <span class="minideal__p">${esc(A.money(d.price, d.currency))}</span>
    </button>`;
  }

  async function fetchDeal(id) {
    try {
      const res = await A.api(`/api/deals/${encodeURIComponent(id)}`, { silent: true });
      return res.deal || null;
    } catch (err) {
      return null;
    }
  }

  function verifyHtml(deal, ver, pending) {
    const p = A.plan();
    if (pending) {
      return `<div class="at-verify at-verify--none"><div class="at-verify-head"><span class="mini-spin"></span><div><strong>Checking the photos</strong><small>One call to ${esc(modelName((A.state.ai && A.state.ai.effective) || {}) === 'Atlas AI' ? 'Atlas AI' : ui.model || modelName((A.state.ai && A.state.ai.effective) || {}) || 'your model')}</small></div></div></div>`;
    }
    if (!ver || !ver.ok) {
      const noModel = !ver || ver.error === 'no_ai_model_configured' || !A.aiReady();
      const code = noModel ? '' : atlasCode(ver && ver.error, ver && ver.detail);
      if (code) {
        /* Out of credits: the packs are right here, one click each, and the check runs again after paying. */
        return `<div class="at-verify at-verify--none">
        <div class="at-verify-head"><div><strong>${code === 'atlas_ai_no_credits' ? 'Out of Atlas AI credits' : 'The photo check did not finish'}</strong><small>${esc(deal ? deal.title : '')}</small></div></div>
        <p class="notes">${esc(code === 'atlas_ai_no_credits' ? 'This photo check needs a refill. It runs by itself as soon as the credits land.' : A.errorText(code))}</p>
      </div>${code === 'atlas_ai_no_credits' && A.atlasTeaserHtml ? A.atlasTeaserHtml(deal ? (A.dealPhotos(deal) || [])[0] : '', 'Waiting for a refill. Atlas AI goes over these photos the moment the credits land.') : ''}${code === 'atlas_ai_no_credits' && A.atlasPitchHtml ? A.atlasPitchHtml({ from: `verify:${deal ? deal.id : ''}`, example: false }) : ''}`;
      }
      const offered = A.atlasOffered && A.atlasOffered();
      if (noModel && offered && A.atlasPitchHtml) {
        /* No AI yet: show what a check gives back and the packs, instead of an empty pane. */
        return `<div class="at-verify at-verify--none">
        <div class="at-verify-head"><div><strong>Check these photos with Atlas AI</strong><small>${esc(deal ? deal.title : '')}</small></div></div>
        <p class="notes"><span class="aitag">Built for flipping</span> Pick a pack and this check runs by itself when you have paid. Atlas keeps working without AI, and your own key stays free.</p>
      </div>${A.atlasPitchHtml({ from: `verify:${deal ? deal.id : ''}`, photo: deal ? (A.dealPhotos(deal) || [])[0] : '' })}`;
      }
      return `<div class="at-verify at-verify--none">
        <div class="at-verify-head"><div><strong>${noModel ? 'Photo Verification needs an AI model' : 'The photo check did not finish'}</strong><small>${esc(deal ? deal.title : '')}</small></div></div>
        <p class="notes">${noModel
          ? (offered
            ? 'Atlas AI grades the photos A to F for a credit or two, with no account. Or add your own key from OpenRouter, OpenAI, Anthropic, Google or xAI, or a local Ollama, which stays free.'
            : 'Add a key from OpenRouter, OpenAI, Anthropic, Google or xAI, or a local Ollama, and Atlas grades the photos A to F in one call.')
          : esc(`Atlas did not get a usable answer from the model (${String(ver.error || 'no answer').replace(/^verify_failed:/, '').replace(/_/g, ' ')}). Check the key, model and base URL in Settings, then try again.`)}</p>
      </div>`;
    }
    const grade = String(ver.grade || 'C').toUpperCase()[0];
    const score = Math.max(0, Math.min(100, Number(ver.score || 0)));
    const verdict = String(ver.verdict || 'review').toLowerCase();
    const tone = verdict === 'buy' ? '' : verdict === 'skip' || grade === 'F' ? 'bad' : 'warn';
    const verdictText = { buy: 'Worth buying', review: 'Look closer', skip: 'Skip it' }[verdict] || verdict;
    return `<div class="at-verify ${tone ? `at-verify--${tone}` : ''}">
      <div class="at-verify-head">
        <div><strong>${esc(verdictText)}</strong><small>${esc(modelName(ver) || 'Your model')}, ${esc(String(ver.calls || 1))} call</small></div>
        <span class="at-grade at-grade--lg" data-grade="${esc(grade)}">${esc(grade)}</span>
      </div>
      <div class="at-verify-score"><span class="num">${score}/100</span><div class="at-bar ${tone ? `at-bar--${tone}` : ''}"><i style="width:${Math.max(3, score)}%"></i></div></div>
      <dl class="at-verify-grid">
        <div class="at-wide"><dt>Condition</dt><dd>${esc(ver.condition_notes || 'No notes')}</dd></div>
        <div class="at-wide"><dt>Authenticity</dt><dd>${esc(ver.authenticity_notes || 'No notes')}</dd></div>
        ${p.paid ? `<div><dt>Most to pay</dt><dd>${esc(A.money(ver.recommended_max_buy, deal && deal.currency))}</dd></div><div><dt>Est. profit</dt><dd class="at-profit">${esc(A.money(ver.est_profit, deal && deal.currency))}</dd></div>` : ''}
      </dl>
      <div class="at-verify-foot"><span class="clip">${esc(deal ? deal.title : '')}</span><span>${deal ? esc(A.money(deal.price, deal.currency)) : ''}</span></div>
    </div>`;
  }

  const RENDER = {
    edit(art, body, foot) {
      A.renderSnipeEditor(body, foot);
    },
    deal(art, body, foot, link) {
      const deal = A.dealById(art.id) || art.deal;
      if (!deal) {
        body.innerHTML = '<div class="paneempty"><span class="mini-spin"></span><b>Loading the deal</b></div>';
        fetchDeal(art.id).then((d) => {
          if (d) {
            art.deal = d;
            if (ui.active === art.key) renderPane();
          } else body.innerHTML = '<div class="paneempty"><b>That deal no longer exists</b><p>It may have been removed. Close this tab.</p></div>';
        });
        return;
      }
      body.innerHTML = A.dealArtifactHtml(deal);
      if (/^https?:\/\//.test(String(deal.url || ''))) {
        link.hidden = false;
        link.href = deal.url;
      }
      const p = A.plan();
      const busy = A.state.busy.has(deal.id);
      const parts = [];
      if (p.autobuy && A.canAutobuy(deal)) {
        // Vinted deals on paid plans: Autobuy is immediate, with a short Undo window. Open listing sits beside it.
        parts.push(A.autobuyBtn(deal, ''));
        parts.push(A.openListingBtn(deal));
        parts.push(btn('Hold', 'deal-hold', { id: deal.id }));
        parts.push(btn(busy ? 'Checking' : 'Verify', 'deal-verify', { id: deal.id, icon: 'image', extra: busy ? 'disabled' : '' }));
      } else if (p.autobuy) {
        parts.push(btn(`Buy at ${A.money(deal.price, deal.currency, { exact: true })}`, 'deal-buy', { primary: true, id: deal.id, icon: 'cart' }));
        parts.push(A.openListingBtn(deal));
        parts.push(btn('Hold', 'deal-hold', { id: deal.id }));
        parts.push(btn(busy ? 'Checking' : 'Verify', 'deal-verify', { id: deal.id, icon: 'image', extra: busy ? 'disabled' : '' }));
      } else {
        // The free app does not buy: opening the listing is the main action.
        parts.push(A.openListingBtn(deal, { primary: true }));
        parts.push(btn(busy ? 'Checking' : 'Verify photo', 'deal-verify', { primary: !A.openListingBtn(deal), id: deal.id, icon: 'image', extra: busy ? 'disabled' : '' }));
      }
      parts.push(btn('Ask Atlas', 'deal-ask', { id: deal.id, icon: 'spark' }));
      if (deal.status !== 'dismissed') parts.push(`<button class="iconbtn" type="button" data-act="deal-dismiss" data-id="${esc(deal.id)}" title="Dismiss this deal" aria-label="Dismiss this deal">${icon('ban')}</button>`);
      foot.innerHTML = parts.join('');
    },
    verify(art, body, foot) {
      const deal = A.dealById(art.id) || art.deal;
      const ver = art.verification || (deal && A.photoCheck(deal) ? { ok: true, ...A.photoCheck(deal) } : null);
      body.innerHTML = verifyHtml(deal, ver, art.pending) + (deal ? `<div class="art-sec"><div class="art-sec__title">The deal</div><div class="minilist">${minidealHtml(deal)}</div></div>` : '');
      const noModel = !art.pending && (!ver || !ver.ok) && (!A.aiReady() || (ver && ver.error === 'no_ai_model_configured'));
      const code = !art.pending && !noModel && ver && !ver.ok ? atlasCode(ver.error, ver.detail) : '';
      if (noModel) foot.innerHTML = A.atlasOffered && A.atlasOffered() ? btn('Use my own key', 'atlas-ai-own-key') : btn('Add your AI key', 'open-settings', { primary: true, icon: 'key', extra: 'data-sec="ai"' });
      else if (code === 'atlas_ai_no_credits') foot.innerHTML = btn('Use my own key', 'atlas-ai-own-key');
      else if (code === 'atlas_ai_key_invalid') {
        foot.innerHTML = [
          btn('Open Atlas AI settings', 'atlas-ai-settings', { primary: true }),
          btn('Use my own key', 'atlas-ai-own-key'),
        ].join('');
      } else if (!art.pending) {
        foot.innerHTML = [
          btn('Verify again', 'deal-verify', { id: art.id, icon: 'repeat' }),
          btn('Ask Atlas about it', 'deal-ask', { id: art.id, icon: 'spark', primary: true }),
          ver && !ver.ok
            ? btn('See logs', 'open-logs', { icon: 'logs', extra: `data-source="photo_check" data-site="${esc((deal && deal.site) || '')}"` })
            : btn('Open deal', 'art-deal', { id: art.id, icon: 'tag' }),
        ].join('');
      }
    },
    deals(art, body, foot) {
      const deals = (art.deals || []).map((d) => A.dealById(d.id) || d);
      body.innerHTML = deals.length
        ? `<p class="t2 sm">${deals.length} deal${deals.length === 1 ? '' : 's'}, newest first. Open one to see it in full.</p><div class="minilist">${deals.map(minidealHtml).join('')}</div>`
        : '<div class="paneempty"><b>No deals yet. Your snipes are watching.</b></div>';
      foot.innerHTML = btn('Open Deals', 'goto', { icon: 'tag', extra: 'data-tab="deals"' });
    },
    snipe(art, body, foot) {
      const w = A.state.watchlists.find((x) => x.id === art.id);
      if (!w) {
        body.innerHTML = '<div class="paneempty"><b>That snipe no longer exists</b><p>Close this tab.</p></div>';
        return;
      }
      const deals = A.state.allDeals.filter((d) => d.watchlist_id === w.id && d.status !== 'dismissed').slice(0, 6);
      const excl = Array.isArray(w.exclude_keywords) ? w.exclude_keywords : [];
      body.innerHTML = `
        <div class="stack gap-6"><h3 class="art-title">${esc(w.name || w.query)}</h3><div class="art-meta">${A.watchlistSites(w).map((x) => A.siteIcon(x)).join('')}<span>${w.enabled ? `Live, ${esc(A.speedLabel(A.effectivePoll(w)))}` : 'Paused'}</span>${w.last_polled_at ? `<span>Scanned ${esc(A.timeAgo(w.last_polled_at))}</span>` : ''}</div></div>
        <div class="art-sec"><dl class="kv">
          <dt>Looks for</dt><dd>${esc(w.query)}</dd>
          <dt>Max price</dt><dd>${esc(A.money(w.max_price, w.currency))}</dd>
          <dt>Marketplaces</dt><dd>${esc(A.watchlistSites(w).map((s) => A.siteLabel(s)).join(', '))}</dd>
          <dt>Area</dt><dd>${esc(w.location || 'Anywhere')}</dd>
          <dt>Lowest grade</dt><dd>${esc(w.min_grade || 'B')}</dd>
          <dt>Words to skip</dt><dd>${esc(excl.length ? excl.join(', ') : 'None')}</dd>
          ${A.plan().paid && w.target_resale_price ? `<dt>Target resale</dt><dd>${esc(A.money(w.target_resale_price, w.currency))}</dd>` : ''}
        </dl></div>
        ${w.grading_rubric ? `<div class="art-sec"><div class="art-sec__title">What a good one looks like</div><p class="notes">${esc(w.grading_rubric)}</p></div>` : ''}
        <div class="art-sec"><div class="art-sec__title"><span class="grow">Latest from this snipe</span></div>
          ${deals.length ? `<div class="minilist">${deals.map(minidealHtml).join('')}</div>` : '<p class="notes">Nothing yet. New listings under your price show up here.</p>'}
        </div>`;
      foot.innerHTML = [
        btn('Open feed', 'feed', { id: w.id, icon: 'tag', primary: true }),
        btn('Edit', 'wl-edit', { id: w.id, icon: 'edit' }),
        btn('Scan now', 'wl-scan', { id: w.id, icon: 'repeat', extra: w.enabled ? '' : 'disabled' }),
      ].join('');
    },
    snipes(art, body, foot) {
      const wls = A.state.watchlists;
      body.innerHTML = wls.length
        ? `<div class="minilist">${wls.map((w) => `<button class="minideal" type="button" data-act="art-snipe" data-id="${esc(w.id)}"><span class="thumb thumb--40">${A.glyphSvg(w.query)}</span><span class="minideal__t"><b>${esc(w.name || w.query)}</b><span>${w.enabled ? 'Live' : 'Paused'}, under ${esc(A.money(w.max_price))}</span></span><span></span></button>`).join('')}</div>`
        : '<div class="paneempty"><b>No snipes yet. Describe one in a sentence.</b></div>';
      foot.innerHTML = btn('New snipe', 'wl-new', { icon: 'plus', primary: true });
    },
    draft(art, body, foot) {
      const d = art.draft || {};
      body.innerHTML = `
        <p class="t2 sm">From your sentence: "${esc(art.sentence)}". Check it in the form before you create it.</p>
        <dl class="kv">
          <dt>Looks for</dt><dd>${esc(d.query || 'Not found, add it in the form')}</dd>
          <dt>Max price</dt><dd>${d.max_price ? esc(A.money(d.max_price, d.currency)) : 'Add it in the form'}</dd>
          <dt>Marketplaces</dt><dd>${esc((d.sites || []).map((s) => A.siteLabel(s)).join(', ') || 'Your defaults')}</dd>
          <dt>Area</dt><dd>${esc(d.location || 'Anywhere')}</dd>
          <dt>Words to skip</dt><dd>${esc((d.exclude_keywords || []).join(', ') || 'None')}</dd>
          ${d.poll_interval_sec ? `<dt>Scan speed</dt><dd>${esc(A.speedLabel(Math.max(A.plan().minPoll, d.poll_interval_sec)))}</dd>` : ''}
        </dl>`;
      foot.innerHTML = btn('Review and create', 'draft-create', { primary: true, icon: 'check', extra: `data-key="${esc(art.key)}"` });
    },
    comps(art, body, foot) {
      const c = art.data || {};
      if (c.requires_paid || !A.plan().comps) {
        body.innerHTML = '<div class="paneempty"><b>eBay sold prices are part of Atlas Cloud</b><p>Try Pro free for 3 days.</p></div>';
        foot.innerHTML = btn('See what Atlas Cloud adds', 'upgrade', {});
        return;
      }
      if (Array.isArray(c.winners)) {
        body.innerHTML = `<p class="t2 sm">${esc(c.pricing_note || '')}</p><table class="datatable"><thead><tr><th>Product</th><th class="n">Cost</th><th class="n">Sells</th><th class="n">Net</th></tr></thead><tbody>${c.winners.map((w) => { const m = w.margin || {}; return `<tr><td>${esc(String(w.title || '').slice(0, 48))}</td><td class="n">${esc(A.money(m.landed_cost, 'USD'))}</td><td class="n">${esc(A.money(m.target_price, 'USD'))}</td><td class="n">${esc(A.money(m.net_profit, 'USD'))}</td></tr>`; }).join('')}</tbody></table>`;
        return;
      }
      const samples = Array.isArray(c.samples) ? c.samples : [];
      body.innerHTML = `
        <div class="figs figs--3"><div><span>Median sold</span><b>${esc(A.money(c.median_sold, c.currency))}</b></div><div><span>Low end</span><b>${esc(A.money(c.p25, c.currency))}</b></div><div><span>High end</span><b>${esc(A.money(c.p75, c.currency))}</b></div></div>
        <p class="t3 sm">${esc(String(c.sold_count ?? samples.length))} sold listings for "${esc(c.query || '')}"${c.ebay_host ? ` on ${esc(String(c.ebay_host).replace(/^www\./, ''))}` : ''}${c.currency ? `, in ${esc(c.currency)}` : ''}.</p>
        ${samples.length ? `<table class="datatable"><thead><tr><th>Sold listing</th><th class="n">Price</th></tr></thead><tbody>${samples.slice(0, 30).map((s) => `<tr><td>${esc(s.title || '')}</td><td class="n">${esc(A.money(s.price, c.currency))}</td></tr>`).join('')}</tbody></table>` : ''}`;
    },
    autobuy(art, body, foot) {
      const d = art.data || {};
      if (!d.plan_allowed || !A.plan().autobuy) {
        body.innerHTML = '<div class="paneempty"><b>Buying is part of Atlas Cloud</b><p>Try Pro free for 3 days.</p></div>';
        foot.innerHTML = btn('See what Atlas Cloud adds', 'upgrade', {});
        return;
      }
      const accts = Array.isArray(d.accounts) ? d.accounts : [];
      body.innerHTML = `<dl class="kv"><dt>Plan</dt><dd>${esc(String(d.tier || '').replace(/^./, (x) => x.toUpperCase()))}</dd><dt>Mode</dt><dd>${d.dry_run ? 'Dry run' : 'Live buying'}</dd><dt>Accounts</dt><dd>${accts.length}</dd></dl>
        ${accts.length ? `<div class="minilist">${accts.map((a) => `<div class="minideal">${A.siteIcon('vinted', 20)}<span class="minideal__t"><b>${esc(a.label)}</b><span>${esc(a.domain)}</span></span><span class="t3 sm">${esc(a.status || '')}</span></div>`).join('')}</div>` : ''}`;
      foot.innerHTML = btn('Profit and buying settings', 'open-settings', { extra: 'data-sec="buying"' });
    },
    profit(art, body) {
      const r = art.data || {};
      body.innerHTML = `<div class="figs"><div><span>Buy</span><b>${esc(A.money(r.buy, r.currency))}</b></div><div><span>Resell</span><b>${esc(A.money(r.resale, r.currency))}</b></div><div><span>Est. profit</span><b class="at-profit">${esc(A.money(r.est_net_profit, r.currency))}</b></div><div><span>ROI</span><b>${esc(String(r.roi_pct))}%</b></div></div><p class="t3 sm">After a ${esc(String(r.fee_pct))}% selling fee.</p>`;
    },
    unknown(art, body) {
      body.innerHTML = `<pre class="codebox">${esc(JSON.stringify(maskSensitive(art.data || {}), null, 2))}</pre>`;
    },
  };

  /* ------------------------------------------------------------ photo checks */
  async function runVerify(id) {
    const deal = A.dealById(id) || (await fetchDeal(id));
    if (!deal) {
      A.toast(A.errorText('deal_not_found'), 'bad');
      return;
    }
    if (!A.aiReady()) {
      openArtifact({ kind: 'verify', id, deal, verification: { ok: false, error: 'no_ai_model_configured' }, pending: false });
      return;
    }
    const art = openArtifact({ kind: 'verify', id, deal, verification: null, pending: true });
    A.state.busy.add(id);
    A.patchDeal(id);
    try {
      const body = ui.model ? { model: ui.model } : {};
      const res = await A.api(`/api/deals/${encodeURIComponent(id)}/verify-photo`, { method: 'POST', body, silent: true });
      const verification = res.verification || { ok: false, error: 'no_answer' };
      Object.assign(art, { verification, pending: false, deal: res.deal || deal });
      if (res.deal) A.mergeDeal(res.deal);
      A.toast(verification.ok ? `Photo check: grade ${verification.grade}, ${verification.score}/100` : 'The photo check did not finish', verification.ok ? 'good' : 'bad');
    } catch (err) {
      Object.assign(art, { verification: { ok: false, error: err.message, detail: err.data }, pending: false });
    } finally {
      if (A.refreshAtlasAi) A.refreshAtlasAi();
      A.state.busy.delete(id);
      A.patchDeal(id);
      if (ui.active === art.key) renderPane();
    }
  }

  /* ------------------------------------------------------------------ chat */
  /* The command list comes from the server (GET /api/chat/commands): the same list its parser
     and /help use, already cut down to what works in this build for this user. */
  const cmds = { list: [], groups: [], loaded: false, loading: null, at: 0 };
  const PIC_DEFAULTS = { max: 4, max_bytes: 450000, deal_photos: 2, default_question: 'What is this, what is it worth, and what should I check before buying?' };
  let picLimits = { ...PIC_DEFAULTS };
  const availableCommands = () => cmds.list;
  const findCommand = (word) => {
    const w = String(word || '').toLowerCase();
    return cmds.list.find((c) => c.name === w || (c.aliases || []).includes(w)) || null;
  };
  function loadCommands(force) {
    if (cmds.loading) return cmds.loading;
    if (!force && cmds.loaded && Date.now() - cmds.at < 4000) return Promise.resolve();
    cmds.loading = A.api('/api/chat/commands', { silent: true }).then((data) => {
      cmds.list = Array.isArray(data.commands) ? data.commands : [];
      cmds.groups = Array.isArray(data.groups) ? data.groups : [];
      cmds.loaded = true;
      cmds.at = Date.now();
      picLimits = { ...PIC_DEFAULTS, ...(data.pictures || {}) };
      if (!$('#ax-slash').hidden) renderSlash($('#ax-composer-input').value);
      if (!$('#ax-transcript-inner .msg')) renderEmpty();
      renderCost();
    }).catch(() => { /* the menu says it could not load and offers to retry */ }).finally(() => { cmds.loading = null; });
    return cmds.loading;
  }

  /* What a message will spend, said before it is sent. Only Atlas AI has a price here:
     with your own key Atlas never bills anything. */
  const atlasOn = () => {
    const eff = (A.state.ai && A.state.ai.effective) || {};
    return Boolean(eff.configured && modelName(eff) === 'Atlas AI');
  };
  function atlasCosts() {
    const st = A.atlasState ? A.atlasState().status : null;
    const c = (st && st.costs) || {};
    return { chat: Number(c.chat) > 0 ? Number(c.chat) : 5, photo: Number(c.photo_check) > 0 ? Number(c.photo_check) : 1 };
  }
  const creditWord = (n) => `${n} credit${n === 1 ? '' : 's'}`;
  function cmdCost(c) {
    if (!c || !c.ai) return { text: 'Free', ai: false };
    if (!atlasOn()) return { text: A.aiReady() ? 'Uses your AI' : 'Needs AI', ai: true };
    const k = atlasCosts();
    return { text: creditWord(c.ai === 'chat' ? k.chat : k.photo), ai: true };
  }
  /* Listing photos that ride along with a question about the attached deal (the server sends
     the same number: it is told this count). */
  function dealPhotoCount(pics, deal = ui.attached) {
    if (!deal) return 0;
    const have = (A.dealPhotos(deal) || []).filter((u) => /^https?:\/\//i.test(String(u))).length;
    return Math.max(0, Math.min(have, Number(picLimits.deal_photos) || 0, picLimits.max - pics));
  }
  function messageCost(text, pics) {
    if (!atlasOn()) return null;
    const k = atlasCosts();
    const t = String(text || '').trim();
    const m = t.match(/^(\/\S*)/);
    if (m) {
      const c = findCommand(m[1]);
      if (!c || !c.ai || c.client) return null;
      const n = c.ai === 'chat' ? k.chat : k.photo;
      return { n, why: c.ai === 'chat' ? `${c.name} costs up to ${creditWord(n)}: only AI grading spends anything.` : `A photo check costs ${creditWord(n)}.` };
    }
    if (!t && !pics) return null;
    if (!pics && SNIPE_INTENT.test(t)) return null;
    const listing = dealPhotoCount(pics, ui.attached || dealForLink(t));
    const n = k.chat + k.photo * (pics + listing);
    const parts = [`${k.chat} for the answer`];
    if (pics) parts.push(`${k.photo * pics} for your ${pics === 1 ? 'picture' : `${pics} pictures`}`);
    if (listing) parts.push(`${k.photo * listing} for ${listing === 1 ? 'a listing photo' : `${listing} listing photos`}`);
    return { n, why: `${creditWord(n)}: ${parts.join(', ')}. Nothing is charged if no answer comes back.` };
  }
  function renderCost() {
    const el = $('#ax-cost');
    const input = $('#ax-composer-input');
    if (!el || !input) return;
    const cost = ui.streaming ? null : messageCost(input.value, ui.images.length);
    el.hidden = !cost;
    el.textContent = cost ? creditWord(cost.n) : '';
    el.title = cost ? cost.why : '';
    if (cost) el.setAttribute('aria-label', `This message costs ${cost.why}`);
  }

  /* ---- pictures: paste, drop or pick. Each one is redrawn on a canvas in the browser, which
     drops its EXIF and location data, scales it to 1568px on the long side and saves a JPEG
     small enough for four to travel in one message. They live in memory only: nothing is
     written to localStorage, and the server never stores them. */
  const PIC_SIDE = 1568;
  const PIC_TARGET = 330000;
  const PIC_RAW_MAX = 40 * 1024 * 1024;
  const PIC_STEPS = [[PIC_SIDE, 0.82], [PIC_SIDE, 0.7], [1280, 0.72], [1024, 0.7], [800, 0.66], [640, 0.6]];
  const PIC_MSG = {
    other: 'Only pictures can be added here: photos or screenshots. PDFs, videos and other files are not supported.',
    heic: 'This photo format is not supported here, send a screenshot instead.',
    svg: 'SVG drawings are not supported here. Send a screenshot instead.',
    large: 'That picture is too large to open here. Send a smaller copy or a screenshot.',
    tiny: 'That picture is too small to read. Send a larger one.',
    decode: 'That picture could not be opened. Try a JPEG or PNG, or send a screenshot.',
  };
  const isHeic = (f) => /hei[cf]/i.test(f.type || '') || /\.hei[cf]$/i.test(f.name || '');
  const isSvg = (f) => /svg/i.test(f.type || '') || /\.svgz?$/i.test(f.name || '');
  const isPicture = (f) => /^image\//i.test(f.type || '') || (!f.type && /\.(jpe?g|png|webp|gif|hei[cf]|bmp|avif|svg)$/i.test(f.name || ''));

  async function decodePicture(file) {
    if (window.createImageBitmap) {
      try { return await createImageBitmap(file, { imageOrientation: 'from-image' }); } catch (_) { /* fall back to <img> */ }
    }
    return new Promise((resolve, reject) => {
      const url = URL.createObjectURL(file);
      const img = new Image();
      img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
      img.onerror = () => { URL.revokeObjectURL(url); reject(new Error('decode')); };
      img.src = url;
    });
  }
  function drawScaled(src, w, h, side) {
    const k = Math.min(1, side / Math.max(w, h));
    const c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(w * k));
    c.height = Math.max(1, Math.round(h * k));
    const ctx = c.getContext('2d');
    ctx.fillStyle = '#fff'; // a see-through PNG gets a white ground, not black
    ctx.fillRect(0, 0, c.width, c.height);
    ctx.drawImage(src, 0, 0, c.width, c.height);
    return c;
  }
  const canvasBlob = (canvas, q) => new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', q));
  const blobDataUrl = (blob) => new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || ''));
    r.onerror = () => reject(new Error('decode'));
    r.readAsDataURL(blob);
  });
  async function preparePicture(file) {
    if (isSvg(file)) throw new Error('svg');
    if (file.size > PIC_RAW_MAX) throw new Error('large');
    let src;
    try { src = await decodePicture(file); } catch (_) { throw new Error(isHeic(file) ? 'heic' : 'decode'); }
    const w = src.naturalWidth || src.width;
    const h = src.naturalHeight || src.height;
    if (!w || !h) throw new Error(isHeic(file) ? 'heic' : 'decode');
    let best = null;
    for (const [side, q] of PIC_STEPS) {
      const canvas = drawScaled(src, w, h, side);
      if (Math.min(canvas.width, canvas.height) < 8) break;
      const blob = await canvasBlob(canvas, q);
      if (!blob) continue;
      best = { blob, width: canvas.width, height: canvas.height };
      if (blob.size <= PIC_TARGET) break;
    }
    if (src.close) src.close();
    if (!best) throw new Error('tiny');
    if (best.blob.size > Math.min(Number(picLimits.max_bytes) || 450000, 440000)) throw new Error('large');
    const dataUrl = await blobDataUrl(best.blob);
    return { mime: 'image/jpeg', dataUrl, base64: dataUrl.slice(dataUrl.indexOf(',') + 1), bytes: best.blob.size, width: best.width, height: best.height };
  }

  function picNote(text) {
    const n = $('#ax-pics-note');
    n.textContent = text || '';
    n.hidden = !text;
  }
  const picsBusy = () => ui.images.some((p) => p.busy);
  function syncSend() {
    const send = $('#ax-composer-send');
    if (!send || ui.streaming) return;
    send.disabled = picsBusy();
    send.title = picsBusy() ? 'Preparing your pictures' : '';
  }
  function renderPics() {
    const host = $('#ax-pics');
    host.hidden = !ui.images.length;
    host.innerHTML = ui.images.map((p, i) => (p.busy
      ? `<div class="pic is-busy" role="listitem" aria-label="Preparing picture ${i + 1}"><span class="mini-spin"></span><span>Preparing</span></div>`
      : `<div class="pic" role="listitem"><button class="pic__open" type="button" data-act="pic-view" data-pid="${p.id}" aria-label="Picture ${i + 1} of ${ui.images.length}, view larger"><img src="${p.dataUrl}" alt="" /></button><button class="pic__x" type="button" data-act="pic-remove" data-pid="${p.id}" aria-label="Remove picture ${i + 1}" title="Remove">${icon('x', 14)}</button></div>`)).join('');
    syncSend();
    renderCost();
    renderDockSuggest();
  }
  async function addPictures(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    const notes = [];
    const pics = files.filter(isPicture);
    if (pics.length < files.length) notes.push(PIC_MSG.other);
    const room = Math.max(0, picLimits.max - ui.images.length);
    const take = pics.slice(0, room);
    if (pics.length > take.length) {
      const left = pics.length - take.length;
      notes.push(`A message can carry up to ${picLimits.max} pictures, so ${left === 1 ? 'one was' : `${left} were`} left out.`);
    }
    const jobs = take.map((file) => {
      ui.picSeq += 1;
      const slot = { id: ui.picSeq, busy: true };
      ui.images.push(slot);
      return { slot, file };
    });
    picNote(notes.join(' '));
    renderPics();
    for (const { slot, file } of jobs) {
      try {
        const done = await preparePicture(file);
        Object.assign(slot, done, { busy: false });
      } catch (err) {
        ui.images = ui.images.filter((p) => p !== slot);
        const msg = PIC_MSG[err && err.message] || PIC_MSG.decode;
        if (!notes.includes(msg)) notes.push(msg);
        picNote(notes.join(' '));
      }
      renderPics();
    }
  }
  function clearPics() {
    ui.images = [];
    picNote('');
    renderPics();
  }
  function openPicturePicker() {
    if (ui.images.length >= picLimits.max) {
      picNote(`A message can carry up to ${picLimits.max} pictures. Remove one to add another.`);
      return;
    }
    $('#ax-pic-input').click();
  }

  /* A pasted listing link becomes the attached deal when it is one of this user's own deals.
     The free app cannot open a single listing page for any marketplace, so a link Atlas has
     not seen stays plain text (nothing is made up). */
  const LISTING_SITES = [['vinted', /(^|\.)vinted\.[a-z.]{2,6}$/i], ['facebook', /(^|\.)facebook\.com$/i], ['offerup', /(^|\.)offerup\.com$/i], ['craigslist', /(^|\.)craigslist\.org$/i], ['mercari', /(^|\.)mercari\.com$/i], ['wallapop', /(^|\.)wallapop\.com$/i], ['kijiji', /(^|\.)kijiji\.ca$/i], ['marktplaats', /(^|\.)marktplaats\.nl$/i]];
  const linkParts = (u) => {
    try {
      const p = new URL(String(u || ''));
      return { host: p.hostname.toLowerCase(), key: `${p.hostname.toLowerCase().replace(/^(?:www|m)\./, '')}${p.pathname.replace(/\/+$/, '')}`.toLowerCase(), ids: p.pathname.match(/\d{5,}/g) || [] };
    } catch (_) { return null; }
  };
  function dealForLink(text) {
    const links = String(text || '').match(/https?:\/\/[^\s<>"'`]+/gi) || [];
    if (!links.length) return null;
    const pool = [...(A.state.allDeals || []), ...(A.state.deals || [])];
    for (const raw of links) {
      const parts = linkParts(raw.replace(/[).,;!?\]]+$/, ''));
      const site = parts && (LISTING_SITES.find(([, re]) => re.test(parts.host)) || [])[0];
      if (!site) continue;
      const hit = pool.find((d) => { const dp = linkParts(d.url); return dp && dp.key === parts.key; })
        || pool.find((d) => String(d.site || 'vinted') === site && d.item_id && parts.ids.includes(String(d.item_id)));
      if (hit) return hit;
    }
    return null;
  }
  function attachPastedLink() {
    if (ui.attached) return;
    const deal = dealForLink($('#ax-composer-input').value);
    if (!deal) return;
    ui.attached = deal;
    renderAttach();
    renderCost();
  }

  function focusComposer() {
    setTimeout(() => $('#ax-composer-input')?.focus(), 30);
  }
  function scrollToEnd() {
    const t = $('#ax-transcript');
    if (t) t.scrollTop = t.scrollHeight;
  }

  function populateModelPicker() {
    const sel = $('#ax-model-picker');
    const ai = A.state.ai || {};
    const eff = ai.effective || {};
    const prov = (ai.prefs && ai.prefs.ai_provider) || 'openrouter';
    if (!eff.configured) {
      sel.innerHTML = '<option value="">No model yet</option>';
      sel.disabled = true;
      ui.model = '';
    } else {
      sel.disabled = false;
      const atlas = modelName(eff) === 'Atlas AI';
      const opts = [{ v: '', l: atlas ? 'Atlas AI' : `${eff.model_label || eff.model} (default)` }];
      (atlas ? [] : ai.models || []).forEach((m) => {
        const mid = m.ids && m.ids[prov];
        if (mid && mid !== eff.model) opts.push({ v: mid, l: `${m.label}${m.vision ? '' : ', no photos'}` });
      });
      let saved = '';
      try { saved = localStorage.getItem(MODEL_KEY) || ''; } catch (_) { /* ignore */ }
      if (!opts.some((o) => o.v === saved)) saved = '';
      sel.innerHTML = opts.map((o) => `<option value="${esc(o.v)}">${esc(o.l)}</option>`).join('');
      sel.value = saved;
      ui.model = saved;
    }
    renderAiNotice();
    A.renderSub();
  }
  /* Above the chat: no AI yet (Atlas AI first, your own key beside it), or Atlas AI running low.
     Never blocks commands, and each note can be dismissed for the session. */
  const noteHidden = (k) => { try { return sessionStorage.getItem(`atlas_note_${k}`) === '1'; } catch (_) { return false; } };
  function renderAiNotice() {
    const notice = $('#ax-ai-notice');
    const eff = (A.state.ai && A.state.ai.effective) || {};
    const dismiss = (k) => `<button class="btn btn--sm ainote__x" type="button" data-note-x="${k}">Dismiss</button>`;
    let html = '';
    if (!eff.configured) {
      const offered = A.atlasOffered && A.atlasOffered();
      if (!noteHidden('noai')) {
        html = offered
          ? `<div class="stack gap-6"><span><b>No AI model yet.</b> Commands work. Atlas AI answers questions about any listing and checks its photos: one avoided bad pickup pays for a pack. Your own key stays free.</span><div class="rowx wrap">${A.atlasCtaHtml()}${dismiss('noai')}</div></div>`
          : '<span><b>No AI model yet.</b> Commands work. <button class="linkbtn" type="button" data-act="open-settings" data-sec="ai">Add your key</button> to ask anything.</span>';
      }
    } else if (modelName(eff) === 'Atlas AI' && A.atlasState) {
      const st = A.atlasState().status;
      const zero = Boolean(st && st.has_key && st.balance === 0);
      const low = Boolean(st && st.has_key && st.balance != null && (zero || st.low || (st.costs && st.balance < st.costs.chat)));
      const k = zero ? 'zero' : 'low';
      const inThread = $$('#ax-transcript .ainote--pitch');
      /* Topped up: an old refill note in the thread has nothing left to offer. */
      if (!low) inThread.forEach((n) => n.remove());
      /* One refill offer at a time: not here while the last reply already carries one. */
      if (low && !inThread.length && !noteHidden(k)) {
        const packs = A.atlasPacks() || [];
        const pack = packs.find((p) => p.popular) || packs[0];
        const gets = pack ? A.atlasPackGets(pack) : '';
        html = `<div class="stack gap-6"><span><b>${zero ? 'Out of Atlas AI credits.' : `${esc(A.plural(st.balance, 'Atlas AI credit'))} left.`}</b>${gets ? ` The ${esc(pack.label || 'next')} pack is ${esc(gets)}, paid once.` : ' A refill adds to what is left.'}</span><div class="rowx wrap">${A.atlasRefillHtml({ from: 'chat' })}${dismiss(k)}</div></div>`;
      }
    }
    notice.hidden = !html;
    if (notice._html !== html) {
      notice.innerHTML = html;
      notice._html = html;
    }
  }

  async function probeMcp() {
    // The connector is ready when the server hands out a config for AI clients.
    const pill = $('#ax-mcp-pill');
    let on = false;
    try {
      const res = await A.api('/api/mcp/local-config', { silent: true });
      on = Boolean(res && res.mcp_url);
    } catch (err) {
      on = false;
    }
    pill.classList.toggle('is-on', on);
    pill.classList.toggle('is-off', !on);
    pill.querySelector('span:last-child').textContent = on ? 'MCP ready' : 'MCP off';
    pill.title = on ? 'The connector is running. Open it to copy the config for your AI client.' : 'The MCP connector is not running on this server.';
  }

  function suggestionsFor(deal) {
    const p = A.plan();
    if (deal) {
      const items = [
        { label: 'Check the photos', send: `/check ${deal.id}` },
        { label: 'Copy a prompt for my own AI', act: 'copy-prompt' },
      ];
      if (p.comps) items.push({ label: 'eBay sold prices', send: `/comps ${deal.title}` });
      return items;
    }
    const base = [
      { label: 'Scan my snipes', send: '/scan' },
      { label: 'Show my deals', send: '/deals' },
      { label: 'List my snipes', send: '/watchlists' },
      { label: 'Check the newest deal\'s photos', send: '/check' },
      { label: 'Starter presets', send: '/presets' },
      { label: 'Draft a new snipe', act: 'draft-new' },
    ];
    if (p.comps) base.push({ label: `Profit on ${A.exMoney(480)} to ${A.exMoney(690)}`, send: '/profit 480 690' });
    return base;
  }
  /* Suggestions written from this user's own snipes and deals. */
  function shortTitle(t) {
    const words = String(t || '').replace(/[,(].*$/, '').trim().split(/\s+/);
    return words.slice(0, 4).join(' ');
  }
  function ownSuggestions() {
    const wls = A.state.watchlists || [];
    const deals = (A.state.allDeals || []).filter((d) => d.status !== 'dismissed' && !A.isSkip(d));
    const items = [];
    const best = deals.map((d) => ({ d, w: A.worthOf(d) })).sort((a, b) => ({ great: 3, good: 2 }[b.w.v] || 0) - ({ great: 3, good: 2 }[a.w.v] || 0))[0];
    if (best) {
      const q = `Is the ${shortTitle(best.d.title)} at ${A.money(best.d.price, best.d.currency, { exact: true })} worth it?`;
      items.push({ label: q, send: q });
    }
    wls.slice(0, 2).forEach((w) => {
      const q = `What should I ask a seller about ${/^[aeiou]/i.test(w.query) ? 'an' : 'a'} ${w.query}?`;
      items.push({ label: q, send: q });
    });
    if (wls.length) items.push({ label: 'Scan my snipes: /scan', send: '/scan' });
    if (deals.length) items.push({ label: 'Show my newest deals: /deals', send: '/deals' });
    if (!wls.length) {
      items.push({ label: 'Draft a new snipe', act: 'draft-new' });
      items.push({ label: 'Starter presets', send: '/presets' });
    }
    return items.slice(0, 5);
  }
  function suggestHtml(items) {
    return items.map((s) => `<button class="chip" type="button" ${s.send ? `data-send="${esc(s.send)}"` : `data-sugg="${esc(s.act)}"`}>${esc(s.label)}</button>`).join('');
  }
  function renderDockSuggest() {
    const host = $('#ax-suggest');
    const input = $('#ax-composer-input');
    const empty = !(input && input.value.trim()) && !ui.images.length;
    const talked = Boolean($('#ax-transcript-inner .msg'));
    if (ui.streaming || !empty) host.innerHTML = '';
    else if (ui.attached) host.innerHTML = suggestHtml(suggestionsFor(ui.attached));
    else host.innerHTML = talked ? suggestHtml(ownSuggestions().slice(0, 3)) : '';
    renderCost();
  }
  function renderAttach() {
    const host = $('#ax-attach');
    const d = ui.attached;
    if (!d) {
      host.hidden = true;
      host.innerHTML = '';
    } else {
      host.hidden = false;
      host.innerHTML = `${A.thumbHtml(d)}<span class="attach__text"><b>${esc(d.title)}</b><span>${esc(A.money(d.price, d.currency))} on ${esc(A.siteLabel(d.site))}, ${esc(d.id)}</span></span>
        <button class="iconbtn iconbtn--sm" type="button" data-act="attach-open" title="Open the deal" aria-label="Open the deal">${icon('panel', 14)}</button>
        <button class="iconbtn iconbtn--sm" type="button" data-act="attach-clear" title="Remove" aria-label="Remove the attached deal">${icon('x', 14)}</button>`;
    }
    renderDockSuggest();
  }

  function resetChat() {
    if (ui.streaming) ui.abortCtrl?.abort();
    ui.history = [];
    ui.attached = null;
    ui.images = [];
    picNote('');
    renderPics();
    renderAttach();
    renderEmpty();
  }
  function renderEmpty() {
    const inner = $('#ax-transcript-inner');
    const ready = A.aiReady();
    inner.innerHTML = `
      <div class="chatempty sky sky--soft">
        <h2>Ask Atlas anything</h2>
        <p>${ready ? 'Ask in your own words, paste a picture of something you found, or use a command.' : 'Commands work now. Questions and pictures need an AI model.'}</p>
        ${teachHtml()}
        <div class="suggest">${suggestHtml(ownSuggestions())}</div>
      </div>`;
    renderDockSuggest();
  }
  /* The empty chat teaches a few commands by example. A command that needs words after it is
     put in the message box ready to finish; the others run when tapped. */
  function teachHtml() {
    const rows = ['/snipe', '/scan', '/check', '/help'].map((n) => findCommand(n)).filter(Boolean);
    if (!rows.length) return '';
    return `<div class="cmdlist" role="group" aria-label="Commands to try">${rows.map((c) => {
      const eg = c.needs_args ? c.example : c.name;
      return `<button type="button" ${c.needs_args ? `data-fill="${esc(eg)}"` : `data-send="${esc(eg)}"`}><code>${esc(eg)}</code><span>${esc(c.desc)}</span></button>`;
    }).join('')}</div>`;
  }

  function addUserMessage(text, deal, pics) {
    const inner = $('#ax-transcript-inner');
    inner.querySelector('.chatempty')?.remove();
    const el = document.createElement('div');
    el.className = 'msg msg--me';
    const shots = (pics || []).filter((p) => p.dataUrl);
    el.innerHTML = `${deal ? `<span class="t3 xs">About ${esc(deal.title)}</span>` : ''}${shots.length ? `<div class="msg__pics">${shots.map((p, i) => `<button class="msg__pic" type="button" data-act="pic-zoom" data-i="${i}" aria-label="Picture ${i + 1} of ${shots.length}, view larger"><img src="${p.dataUrl}" alt="" /></button>`).join('')}</div>` : ''}${text ? `<div class="bubble">${esc(text)}</div>` : ''}`;
    inner.appendChild(el);
    return el;
  }
  function createTurn() {
    const inner = $('#ax-transcript-inner');
    ui.turnSeq += 1;
    const el = document.createElement('div');
    el.className = 'msg msg--atlas';
    el.innerHTML = `
      <div class="msg__who">Atlas</div>
      <div class="trace" data-state="working" aria-expanded="true">
        <button class="trace__head" type="button"><span class="mini-spin"></span><span class="trace__label">Working</span>${icon('chev-r', 14)}</button>
        <div class="trace__steps"></div>
      </div>
      <div class="msg__body"></div>
      <div class="arts"></div>
      <div class="approval-slot"></div>
      <div class="msg__acts" hidden><button class="iconbtn iconbtn--sm" type="button" data-copy-turn title="Copy answer" aria-label="Copy answer">${icon('copy', 14)}</button></div>`;
    inner.appendChild(el);
    const trace = el.querySelector('.trace');
    el.querySelector('.trace__head').addEventListener('click', () => trace.setAttribute('aria-expanded', String(trace.getAttribute('aria-expanded') !== 'true')));
    const turn = {
      el, trace, label: el.querySelector('.trace__label'), steps: el.querySelector('.trace__steps'), body: el.querySelector('.msg__body'),
      arts: el.querySelector('.arts'), approval: el.querySelector('.approval-slot'), acts: el.querySelector('.msg__acts'),
      tools: new Map(), text: '', stepCount: 0, keys: new Set(),
    };
    el.querySelector('[data-copy-turn]').addEventListener('click', () => A.copyText(gateText(voiceText(turn.text)), 'Answer'));
    return turn;
  }
  function addStep(turn, ev) {
    turn.stepCount += 1;
    const step = document.createElement('div');
    step.className = 'step';
    step.dataset.status = 'running';
    step.setAttribute('aria-expanded', 'false');
    step.innerHTML = `<div class="step__row"><span class="step__icon"><span class="mini-spin"></span></span><span class="step__text">${esc(stepWords(ev))}</span><time></time></div>`;
    turn.steps.appendChild(step);
    turn.tools.set(ev.id || ev.name, step);
  }
  function endStep(turn, ev) {
    const step = turn.tools.get(ev.id || ev.name);
    if (!step) return;
    const ok = ev.status !== 'error';
    step.dataset.status = ok ? 'ok' : 'error';
    step.querySelector('.step__icon').innerHTML = icon(ok ? 'check' : 'x', 14);
    if (!ok) {
      const why = String(ev.summary || '').replace(/\s—\s/g, ': ');
      step.querySelector('.step__text').textContent = why && !/_/.test(why) ? `${step.querySelector('.step__text').textContent}. ${why}` : `${step.querySelector('.step__text').textContent}. Did not work`;
    }
    step.querySelector('time').textContent = fmtDur(ev.duration_ms);
  }

  function artCardHtml(spec) {
    const kind = KIND_LABEL[spec.kind] || 'Artifact';
    const deal = spec.deal || (spec.id && A.dealById(spec.id));
    const lead = deal && (spec.kind === 'deal' || spec.kind === 'verify') ? A.thumbHtml(deal) : `<span class="art__glyph">${icon(KIND_ICON[spec.kind] || 'spark', 20)}</span>`;
    const meta = [spec.kind === 'deal' ? '' : kind, spec.meta || ''].filter(Boolean).join(', ');
    return `<button class="art" type="button" data-art-open="${esc(artKey(spec))}" aria-expanded="false">
      ${lead}
      <span class="art__text"><span class="art__title">${esc(spec.cardTitle || artTitle(spec))}</span>${meta ? `<span class="art__meta">${esc(meta)}</span>` : ''}</span>
      <span class="art__open">Open ${icon('chev-r', 14)}</span>
    </button>`;
  }
  const cardSpecs = new Map();
  function addCard(turn, spec, autoOpen) {
    const key = artKey(spec);
    cardSpecs.set(key, spec);
    if (turn.keys.has(key)) {
      const old = turn.arts.querySelector(`[data-art-open="${CSS.escape(key)}"]`);
      if (old) old.outerHTML = artCardHtml(spec);
    } else {
      turn.keys.add(key);
      turn.arts.insertAdjacentHTML('beforeend', artCardHtml(spec));
    }
    if (autoOpen && onChatTab() && !isMobile()) {
      openArtifact(spec, { flash: true });
      markCards();
    } else if (ui.paneOpen && ui.active === key) {
      openArtifact(spec, { flash: true });
    }
  }
  function markCards() {
    $$('.art[data-art-open]').forEach((c) => c.setAttribute('aria-expanded', String(ui.paneOpen && c.dataset.artOpen === ui.active)));
  }
  function openCard(key) {
    const spec = cardSpecs.get(key);
    if (!spec) return;
    // From the side bar on desktop, move to the Chat tab so the chat and the artifact sit side by side.
    if (!onChatTab() && !isMobile()) A.setTab('agent');
    openArtifact(spec);
    markCards();
  }

  function artifactFromEvent(payload) {
    const tab = payload.tab;
    const data = payload.data || {};
    if (tab === 'deal') {
      const deals = Array.isArray(data.deals) ? data.deals : [];
      if (deals.length > 1) return { kind: 'deals', title: `${deals.length} deals`, deals, meta: deals.slice(0, 2).map((d) => d.title).join(', ') };
      const d = data.deal || deals[0];
      if (d && d.id) return { kind: 'deal', id: d.id, deal: d, meta: `${A.money(d.price, d.currency)} on ${A.siteLabel(d.site)}` };
      return null;
    }
    if (tab === 'watchlist') {
      const n = Array.isArray(data.watchlists) ? data.watchlists.length : A.state.watchlists.length;
      return { kind: 'snipes', title: `${n} snipe${n === 1 ? '' : 's'}`, meta: n ? 'Open to see each one' : 'None yet' };
    }
    if (tab === 'comps') return { kind: 'comps', title: payload.title || 'eBay comps', data, meta: data.requires_paid ? 'Atlas Cloud' : `${data.sold_count ?? ''} sold` };
    if (tab === 'autobuy') return { kind: 'autobuy', title: 'Buying', data, meta: data.plan_allowed ? (data.dry_run ? 'Dry run' : 'Live') : 'Atlas Cloud' };
    return null;
  }

  function sendLocalDraft(sentence) {
    addUserMessage(sentence, null);
    const turn = createTurn();
    turn.trace.remove();
    const draft = A.parseSnipe(sentence);
    turn.text = 'Here is a snipe draft from your sentence. Check it, then create it.';
    turn.body.innerHTML = renderMarkdown(turn.text);
    addCard(turn, { kind: 'draft', sentence, draft, title: draft.query ? `Snipe: ${draft.query}` : 'Snipe draft', meta: draft.max_price ? `Under ${A.money(draft.max_price, draft.currency)}` : 'Add a max price' }, true);
    turn.acts.hidden = false;
    scrollToEnd();
  }
  const SNIPE_INTENT = /^(?:please\s+)?(?:snipe|find me|hunt for|watch for|look for|alert me (?:about|to|when))\b/i;

  /* Pictures the composer handed over go back to it when a message could not use them. */
  function returnPics(pics, why) {
    if (!pics.length) return;
    ui.images = pics.concat(ui.images).slice(0, picLimits.max);
    renderPics();
    picNote(why);
  }
  const PIC_ERRORS = new Set(['images_invalid', 'too_many_images', 'image_unreadable', 'image_too_large', 'images_too_large', 'image_type_not_supported', 'image_dimensions', 'request_too_large']);

  /* opts.pics: prepared pictures from the composer. opts.shownAs: what the bubble says when it
     should differ from what is sent (a confirm button, for one). */
  async function sendChatMessage(raw, opts = {}) {
    let text = String(raw || '').trim();
    let pics = (opts.pics || []).filter((p) => p && p.base64);
    if ((!text && !pics.length) || ui.streaming) {
      returnPics(pics, '');
      return;
    }
    if (pics.length && /^\//.test(text) && !/^\/(?:check|verify|snipe)\b/i.test(text)) {
      returnPics(pics, 'Commands do not read pictures, so yours are still here for your next message. Type /check for a photo check of them.');
      pics = [];
    }
    if (/^\/snipe\b/i.test(text)) {
      const sentence = text.replace(/^\/snipe\b/i, '').trim();
      returnPics(pics, 'A snipe draft does not read pictures. They are still here for your next message.');
      if (!sentence) {
        A.toast(`Add the snipe after /snipe, for example /snipe PS5 Slim under ${A.exMoney(260)}`, 'bad');
        return;
      }
      sendLocalDraft(sentence);
      return;
    }
    if (!pics.length && SNIPE_INTENT.test(text)) {
      sendLocalDraft(text);
      return;
    }
    const deal = ui.attached || (/^\//.test(text) ? null : dealForLink(text));
    if (deal && !ui.attached) {
      ui.attached = deal;
      renderAttach();
    }
    if (deal && !pics.length && /^\/(?:verify|check)\s*$/i.test(text)) text = `/check ${deal.id}`;
    if (!text) text = picLimits.default_question;
    const listingPhotos = dealPhotoCount(pics.length);
    addUserMessage(opts.shownAs || text, deal, pics);
    const turn = createTurn();
    scrollToEnd();
    ui.streaming = true;
    ui.abortCtrl = new AbortController();
    const send = $('#ax-composer-send');
    const status = $('#ax-status-text');
    send.dataset.mode = 'stop';
    send.disabled = false;
    send.innerHTML = icon('pause', 14);
    send.setAttribute('aria-label', 'Stop');
    status.hidden = false;
    renderDockSuggest();
    const t0 = Date.now();
    const timer = setInterval(() => {
      const s = Math.max(1, Math.floor((Date.now() - t0) / 1000));
      status.textContent = `Working ${s}s`;
      turn.label.textContent = `Working ${s}s`;
    }, 1000);
    let errors = 0;
    try {
      const resp = await fetch('/api/chat/stream', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify({
          message: text,
          history: ui.history.slice(-10),
          model: ui.model || '',
          deal_id: deal ? String(deal.id) : '',
          deal_photos: listingPhotos,
          ...(pics.length ? { images: pics.map((p) => ({ mime: p.mime, data_base64: p.base64 })) } : {}),
        }),
        signal: ui.abortCtrl.signal,
      });
      if (resp.status === 401) {
        throw new Error('Your session ended. Sign in again.');
      }
      if (!resp.ok || !resp.body) {
        let data = null;
        try { data = await resp.json(); } catch (_) { /* not json */ }
        const code = atlasCode(data && (data.error || data.message));
        if (code) {
          turn.atlasCode = code;
          throw new Error(A.errorText(code));
        }
        const refused = String((data && data.error) || '');
        if (pics.length && (PIC_ERRORS.has(refused) || resp.status === 413)) {
          const why = (data && PIC_ERRORS.has(refused) && data.message) || 'Those pictures are too large to send together. Remove one and try again.';
          returnPics(pics, String(why));
          throw new Error(`${why} Nothing was sent to the AI.`);
        }
        throw new Error(`The assistant did not answer (HTTP ${resp.status}).`);
      }
      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const frames = buf.split('\n\n');
        buf = frames.pop() || '';
        frames.forEach((frame) => {
          if (!frame.trim()) return;
          let evName = 'message';
          let dataStr = '';
          frame.split('\n').forEach((line) => {
            if (line.startsWith('event:')) evName = line.slice(6).trim();
            else if (line.startsWith('data:')) dataStr += line.slice(5).trim();
          });
          let payload = {};
          try { payload = JSON.parse(dataStr || '{}'); } catch (_) { /* skip */ }
          handleEvent(turn, evName, payload, () => { errors += 1; });
        });
        scrollToEnd();
      }
      const sentNote = pics.length ? ` [${pics.length} picture${pics.length === 1 ? '' : 's'} attached]` : '';
      ui.history.push({ role: 'user', content: `${text}${sentNote}` }, { role: 'assistant', content: turn.text });
      /* Never a blank bubble: if the stream ended with nothing to show, say so. */
      if (!turn.text && !turn.arts.children.length && !turn.approval.children.length && !turn.atlasCode) {
        turn.text = 'No answer came back. Try again.';
        turn.body.innerHTML = renderMarkdown(turn.text);
      }
    } catch (err) {
      turn.trace.dataset.state = 'error';
      turn.trace.querySelector('.mini-spin')?.remove();
      if (err.name === 'AbortError') {
        turn.label.textContent = 'Stopped';
        turn.trace.dataset.state = 'done';
      } else {
        turn.label.textContent = 'Did not finish';
        turn.body.innerHTML = renderMarkdown(err.message || 'The assistant did not answer. Check that the server is running and try again.');
      }
    } finally {
      clearInterval(timer);
      ui.streaming = false;
      ui.abortCtrl = null;
      send.dataset.mode = 'send';
      send.innerHTML = icon('up');
      send.setAttribute('aria-label', 'Send');
      status.hidden = true;
      turn.acts.hidden = !turn.text;
      if (!turn.stepCount && turn.trace.dataset.state !== 'error') turn.trace.remove();
      if (turn.atlasCode) {
        turn.body.insertAdjacentHTML('beforeend', atlasNoticeHtml(turn.atlasCode));
        A.hydrateIcons && A.hydrateIcons(turn.body);
      }
      /* Out of credits: nothing was sent, so the pictures wait in the box for after the refill. */
      if (turn.atlasCode === 'atlas_ai_no_credits' && pics.length && !ui.images.length) {
        returnPics(pics, 'Your pictures are still here for when you have credits.');
      }
      if (turn.credits && A.atlasRefillHtml) {
        turn.body.insertAdjacentHTML('beforeend', `<div class="ainote" role="status"><span>${turn.credits.low ? 'Your balance is running low.' : 'You can add credits whenever you like.'}</span>${A.atlasRefillHtml({ from: 'chat' })}</div>`);
        A.hydrateIcons && A.hydrateIcons(turn.body);
      }
      if (A.refreshAtlasAi) A.refreshAtlasAi();
      syncSend();
      renderDockSuggest();
      scrollToEnd();
      if (turn.refresh || (errors === 0 && /^\/(scan|verify|check)/i.test(text))) {
        Promise.all([A.loadDeals(), A.loadAllDeals(), A.loadWatchlists()]).then(() => { A.refreshAll(); }).catch(() => {});
      }
    }
  }

  function handleEvent(turn, ev, payload, countError) {
    if (ev === 'thinking') {
      if (payload.text) {
        const row = document.createElement('div');
        row.className = 'step__reason';
        row.innerHTML = `<span>${esc(String(payload.text).replace(/…$/, ''))}</span>`;
        turn.steps.appendChild(row);
      }
    } else if (ev === 'tool_start') {
      addStep(turn, payload);
    } else if (ev === 'tool_end') {
      if (payload.status === 'error') {
        countError();
        const code = atlasCode(payload.result && payload.result.error, payload.result && payload.result.code, payload.summary);
        if (code) turn.atlasCode = code;
      }
      endStep(turn, payload);
    } else if (ev === 'error') {
      countError();
      const code = atlasCode(payload.error, payload.code, payload.message);
      if (code) turn.atlasCode = code;
    } else if (ev === 'verification') {
      const deal = payload.deal || {};
      const ver = payload.verification || {};
      if (deal.id) {
        const known = A.dealById(deal.id);
        addCard(turn, { kind: 'verify', id: deal.id, deal: known || deal, verification: ver, pending: false, meta: ver.ok ? `grade ${ver.grade}, ${ver.score} of 100` : 'needs an AI model' }, true);
      }
    } else if (ev === 'artifact') {
      if (payload.tab === 'grade') return;
      const spec = artifactFromEvent(payload);
      if (spec) addCard(turn, spec, true);
    } else if (ev === 'approval_required') {
      renderApproval(turn, payload);
    } else if (ev === 'confirm') {
      renderConfirm(turn, payload);
    } else if (ev === 'refresh') {
      turn.refresh = true;
    } else if (ev === 'credits') {
      turn.credits = payload;
    } else if (ev === 'delta') {
      if (!turn.text) turn.trace.setAttribute('aria-expanded', 'false');
      turn.text += String(payload.text || '');
      turn.body.innerHTML = renderMarkdown(gateText(voiceText(turn.text)));
    } else if (ev === 'done') {
      const n = Number(payload.error_count || 0);
      const ms = Number(payload.elapsed_ms || 0);
      turn.trace.dataset.state = n ? 'error' : 'done';
      turn.label.textContent = n ? `${turn.stepCount} step${turn.stepCount === 1 ? '' : 's'}, ${n} did not work` : `${turn.stepCount} step${turn.stepCount === 1 ? '' : 's'} in ${fmtDur(ms)}`;
      turn.trace.querySelector('.mini-spin')?.remove();
      turn.trace.setAttribute('aria-expanded', n ? 'true' : 'false');
    }
  }

  function renderApproval(turn, ev) {
    const card = document.createElement('div');
    card.className = 'approval';
    const args = ev.args || {};
    const dealId = args.deal_id;
    if (!ev.plan_allowed || !A.plan().autobuy) {
      card.innerHTML = `<div class="approval__q">${icon('lock', 14)} Buying from chat is part of Atlas Cloud.</div><div class="approval__btns"><button class="btn btn--sm" type="button" data-act="upgrade">See what Atlas Cloud adds</button></div>`;
    } else {
      const isHold = /hold/.test(String(ev.action || ''));
      card.innerHTML = `<div class="approval__q">${esc(String(ev.question || 'Approve this?').replace(/\s—\s/g, ': '))}</div>
        <p class="t3 sm">Nothing happens until you confirm. Your caps and dry run setting apply.</p>
        <div class="approval__btns">
          ${dealId ? `<button class="btn btn--sm btn--primary" type="button" data-act="${isHold ? 'deal-hold' : 'deal-buy'}" data-id="${esc(dealId)}">${isHold ? 'Review the hold' : 'Review the buy'}</button>` : ''}
          <button class="btn btn--sm" type="button" data-deny>Not now</button>
        </div>`;
      card.querySelector('[data-deny]')?.addEventListener('click', () => { card.querySelector('.approval__btns').innerHTML = '<span class="t3 sm">Skipped. Nothing was bought.</span>'; });
    }
    A.hydrateIcons(card);
    turn.approval.appendChild(card);
  }

  /* A destructive command asks first: one tap to go ahead, one to back out. The question is in
     the answer above, so the card carries only its two buttons. */
  function renderConfirm(turn, ev) {
    const card = document.createElement('div');
    card.className = 'approval approval--confirm';
    card.setAttribute('role', 'group');
    card.setAttribute('aria-label', String(ev.question || 'Confirm'));
    card.innerHTML = `<div class="approval__btns">
        <button class="btn btn--sm btn--danger" type="button" data-yes>${esc(ev.confirm_label || 'Confirm')}</button>
        <button class="btn btn--sm" type="button" data-no>${esc(ev.cancel_label || 'Cancel')}</button>
      </div>`;
    const btns = card.querySelector('.approval__btns');
    card.querySelector('[data-yes]').addEventListener('click', () => {
      if (ui.streaming || !ev.send) return;
      btns.innerHTML = '<span class="t3 sm">Confirmed.</span>';
      sendChatMessage(String(ev.send), { shownAs: String(ev.shown_as || ev.confirm_label || 'Yes') });
    });
    card.querySelector('[data-no]').addEventListener('click', () => { btns.innerHTML = '<span class="t3 sm">Kept. Nothing was changed.</span>'; });
    turn.approval.appendChild(card);
  }

  /* Ask AI on a deal: attach it to the chat, show the deal beside the chat, pre-fill a real command. */
  async function askAboutDeal(id) {
    const deal = A.dealById(id) || (await fetchDeal(id));
    if (!deal) return;
    ui.attached = deal;
    renderAttach();
    if (isMobile()) openDrawer(false);
    else {
      A.setTab('agent');
      openArtifact({ kind: 'deal', id: deal.id, deal });
    }
    const input = $('#ax-composer-input');
    input.value = `/check ${deal.id}`;
    autosize(input);
    renderCost();
    focusComposer();
  }

  function autosize(el) {
    el.style.height = 'auto';
    el.style.height = `${Math.min(160, el.scrollHeight)}px`;
  }

  /* The "/" menu. Its rows are the server's command list: typing filters them, the arrow keys
     move, Enter or Tab picks, Esc closes, a tap picks on phones. After a pick that takes words,
     one hint row says what to type. */
  const slash = { items: [], i: 0, muted: false, replace: false };
  function closeSlash() {
    const input = $('#ax-composer-input');
    $('#ax-slash').hidden = true;
    slash.items = [];
    slash.replace = false;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
  }
  function slashNote(menu, html) {
    slash.items = [];
    menu.setAttribute('role', 'status');
    menu.innerHTML = html;
    menu.hidden = false;
    $('#ax-composer-input').removeAttribute('aria-activedescendant');
  }
  function slashRowHtml(c, i) {
    const cost = cmdCost(c);
    const on = i === slash.i;
    const eg = c.example && c.example !== c.name ? c.example : '';
    return `<button type="button" role="option" id="ax-slash-opt-${i}" aria-selected="${on}" class="${on ? 'is-active' : ''}" data-cmd="${esc(c.name)}" aria-label="${esc(`${c.name}. ${c.desc}${eg ? ` Example: ${eg}.` : ''} ${cost.text}.`)}">
      <span class="slashmenu__name">${esc(c.name)}</span>
      <span class="slashmenu__what"><span class="slashmenu__desc">${esc(c.desc)}</span>${eg ? `<span class="slashmenu__eg">${esc(eg)}</span>` : ''}</span>
      <span class="slashmenu__cost ${cost.ai ? 'is-ai' : ''}">${esc(cost.text)}</span></button>`;
  }
  function renderSlash(value) {
    const menu = $('#ax-slash');
    const input = $('#ax-composer-input');
    const m = String(value == null ? input.value : value).match(/^(\/\S*)(\s[^\n]*)?$/);
    if (!m) {
      closeSlash();
      return;
    }
    input.setAttribute('aria-expanded', 'true');
    if (!cmds.loaded) {
      slashNote(menu, '<div class="slashmenu__empty">Loading the commands. If this stays, send /help to list them.</div>');
      loadCommands(true);
      return;
    }
    const word = m[1].toLowerCase();
    if (m[2] !== undefined) {
      // A command is typed and the cursor is in its words: say what goes there.
      const c = findCommand(word);
      if (!c || !c.takes_args) {
        closeSlash();
        return;
      }
      const eg = c.example && c.example !== c.name ? ` Example: ${c.example}` : '';
      slashNote(menu, `<div class="slashmenu__hint"><code>${esc(c.usage)}</code><span>${esc(`${c.more || c.desc}${eg}`)}</span></div>`);
      return;
    }
    const tail = word.slice(1);
    let items = cmds.list.filter((c) => !tail || c.name.startsWith(word) || (c.aliases || []).some((a) => a.startsWith(word)));
    if (!items.length) items = cmds.list.filter((c) => c.name.includes(tail) || String(c.desc).toLowerCase().includes(tail));
    if (!items.length) {
      slashNote(menu, `<div class="slashmenu__empty">No command matches ${esc(word)}. Send /help to see them all.</div>`);
      return;
    }
    // What was typed exactly goes first, so Enter never picks a longer neighbour (/deal, /deals).
    items = items.slice().sort((x, y) => Number(y.name === word || (y.aliases || []).includes(word)) - Number(x.name === word || (x.aliases || []).includes(word)));
    const grouped = !tail;
    if (grouped) {
      const order = cmds.groups.length ? cmds.groups : Array.from(new Set(items.map((c) => c.group)));
      items = order.flatMap((g) => items.filter((c) => c.group === g)).concat(items.filter((c) => !order.includes(c.group)));
    }
    slash.items = items;
    slash.i = 0;
    let last = '';
    menu.setAttribute('role', 'listbox');
    menu.innerHTML = items.map((c, i) => {
      const head = grouped && c.group !== last ? `<div class="slashmenu__group" role="presentation">${esc(c.group)}</div>` : '';
      last = c.group;
      return head + slashRowHtml(c, i);
    }).join('');
    menu.hidden = false;
    menu.scrollTop = 0;
    input.setAttribute('aria-activedescendant', 'ax-slash-opt-0');
  }
  function moveSlash(delta) {
    const menu = $('#ax-slash');
    const n = slash.items.length;
    if (!n) return;
    slash.i = (slash.i + delta + n) % n;
    $$('button[role="option"]', menu).forEach((b, j) => {
      b.classList.toggle('is-active', j === slash.i);
      b.setAttribute('aria-selected', String(j === slash.i));
      if (j === slash.i) b.scrollIntoView({ block: 'nearest' });
    });
    $('#ax-composer-input').setAttribute('aria-activedescendant', `ax-slash-opt-${slash.i}`);
  }
  function pickSlash(name) {
    const c = findCommand(name);
    const input = $('#ax-composer-input');
    if (!c) return;
    slash.muted = false;
    input.value = c.takes_args ? `${c.name} ` : c.name;
    autosize(input);
    if (c.takes_args) renderSlash(input.value);
    else closeSlash();
    renderDockSuggest();
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }
  /* The Commands button: the whole list, whatever is in the message box. */
  function toggleSlashMenu() {
    const menu = $('#ax-slash');
    const input = $('#ax-composer-input');
    if (!menu.hidden) {
      closeSlash();
      input.focus();
      return;
    }
    slash.muted = false;
    if (!input.value.trim()) input.value = '/';
    renderSlash('/');
    slash.replace = true;
    input.focus();
  }

  function initChat() {
    const input = $('#ax-composer-input');
    const form = $('#ax-composer-form');
    const transcript = $('#ax-transcript');
    const scrollBtn = $('#ax-scroll-down');
    const chat = $('#ax-agent-chat');
    const drop = $('#ax-drop');
    input.setAttribute('aria-expanded', 'false');
    transcript.addEventListener('scroll', () => {
      scrollBtn.hidden = transcript.scrollHeight - transcript.scrollTop - transcript.clientHeight < 120;
    }, { passive: true });
    scrollBtn.addEventListener('click', scrollToEnd);
    input.addEventListener('keydown', (e) => {
      if (e.isComposing) return;
      const menu = $('#ax-slash');
      const listOpen = !menu.hidden && slash.items.length > 0;
      if (listOpen && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
        e.preventDefault();
        moveSlash(e.key === 'ArrowDown' ? 1 : -1);
        return;
      }
      if (listOpen && (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey))) {
        const c = slash.items[slash.i];
        const typed = input.value.trim().toLowerCase();
        // Enter on a finished command that needs no words sends it; otherwise complete the highlighted one.
        const finished = c && !c.needs_args && !slash.replace && (typed === c.name || (c.aliases || []).includes(typed));
        if (c && !(e.key === 'Enter' && finished)) {
          e.preventDefault();
          pickSlash(c.name);
          return;
        }
      }
      if (e.key === 'Escape' && !menu.hidden) {
        slash.muted = true;
        closeSlash();
        e.stopPropagation();
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        form.requestSubmit();
      }
    });
    input.addEventListener('input', () => {
      autosize(input);
      renderDockSuggest();
      const v = input.value;
      if (!v.startsWith('/')) slash.muted = false;
      if (!slash.muted && /^\/\S*(\s[^\n]*)?$/.test(v)) renderSlash(v);
      else closeSlash();
    });
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      if (ui.streaming) {
        ui.abortCtrl?.abort();
        return;
      }
      if (picsBusy()) return;
      const text = input.value.trim();
      const pics = ui.images.filter((p) => p.base64);
      if (!text && !pics.length) {
        input.focus();
        return;
      }
      closeSlash();
      slash.muted = false;
      input.value = '';
      autosize(input);
      ui.images = [];
      picNote('');
      renderPics();
      sendChatMessage(text, { pics });
    });
    $('#ax-slash').addEventListener('mousedown', (e) => { e.preventDefault(); }); // keep the caret in the message box
    $('#ax-slash').addEventListener('click', (e) => {
      const b = e.target.closest('[data-cmd]');
      if (b) pickSlash(b.dataset.cmd);
    });
    document.addEventListener('click', (e) => {
      if ($('#ax-slash').hidden || e.target.closest('#ax-composer-form')) return;
      closeSlash();
    });

    /* Pictures: paste. Plain text pastes exactly as before. Text that arrives with a picture
       keeps both. Copying cells or a page selection puts the text on the clipboard next to a
       rendered picture of it: there the text is what was meant, so the picture is left out. */
    input.addEventListener('paste', (e) => {
      const cd = e.clipboardData;
      if (!cd) return;
      let files = Array.from(cd.files || []);
      if (!files.length && cd.items) files = Array.from(cd.items).filter((it) => it.kind === 'file').map((it) => it.getAsFile()).filter(Boolean);
      if (!files.length) {
        setTimeout(attachPastedLink, 0);
        return;
      }
      const text = cd.getData('text/plain') || '';
      const html = cd.getData('text/html') || '';
      if (text.trim() && html && !/<img[\s>]/i.test(html)) return;
      const names = files.map((f) => f.name).filter(Boolean);
      const onlyNames = text.split(/\r?\n/).every((line) => !line.trim() || names.includes(line.trim()));
      if (!text.trim() || onlyNames) e.preventDefault();
      addPictures(files);
    });
    /* Pictures: drag and drop anywhere on the chat column. */
    const hasFiles = (e) => Array.from((e.dataTransfer && e.dataTransfer.types) || []).includes('Files');
    let dragDepth = 0;
    chat.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth += 1;
      drop.hidden = false;
    });
    chat.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    });
    chat.addEventListener('dragleave', (e) => {
      if (!hasFiles(e)) return;
      dragDepth = Math.max(0, dragDepth - 1);
      if (!dragDepth) drop.hidden = true;
    });
    chat.addEventListener('drop', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      dragDepth = 0;
      drop.hidden = true;
      addPictures(e.dataTransfer.files);
      focusComposer();
    });
    /* Pictures: the Picture button (on phones this offers the photo library or the camera). */
    $('#ax-pic-input').addEventListener('change', (e) => {
      addPictures(e.target.files);
      e.target.value = '';
      focusComposer();
    });

    $('#ax-model-picker').addEventListener('change', (e) => {
      ui.model = e.target.value;
      try { localStorage.setItem(MODEL_KEY, ui.model); } catch (_) { /* ignore */ }
      A.toast(`Chat model: ${e.target.selectedOptions[0].textContent}`, 'good');
    });
    $('#ax-new-chat').addEventListener('click', () => { resetChat(); focusComposer(); });
    $('#ax-chat-clear').addEventListener('click', () => { resetChat(); focusComposer(); });
    resetChat();
  }

  /* ---------------------------------------------------------------- lightbox */
  /* Lightbox: every photo of the deal, arrows and keys to step, click to zoom about 2.5x
     and move the pointer to look around. */
  const lb = { photos: [], i: 0, deal: null };
  function renderLightbox() {
    const box = $('#ax-lightbox');
    const img = $('#ax-lightbox-img');
    const stage = box.querySelector('.lightbox__stage');
    stage.classList.remove('is-zoomed');
    img.style.transformOrigin = '50% 50%';
    stage.querySelector('.thumb')?.remove();
    const many = lb.photos.length > 1;
    $$('.gal-nav', stage).forEach((b) => { b.hidden = !many; });
    const count = $('#ax-lightbox-count');
    count.hidden = !many;
    count.textContent = `${lb.i + 1}/${lb.photos.length}`;
    if (lb.photos.length) {
      img.hidden = false;
      img.src = lb.photos[lb.i];
    } else {
      img.hidden = true;
      img.removeAttribute('src');
      stage.insertAdjacentHTML('beforeend', `<span class="thumb">${A.glyphSvg(lb.deal && lb.deal.title)}</span>`);
    }
  }
  function openLightbox(id, index) {
    const deal = A.dealById(id) || (ui.artifacts.find((a) => a.id === id) || {}).deal;
    if (!deal) return;
    lb.deal = deal;
    lb.photos = A.dealPhotos(deal);
    lb.i = Math.min(Math.max(0, Number(index) || 0), Math.max(0, lb.photos.length - 1));
    $('#ax-lightbox-title').textContent = deal.title || '';
    const link = $('#ax-lightbox-link');
    link.hidden = !/^https?:\/\//.test(String(deal.url || ''));
    link.href = deal.url || '#';
    renderLightbox();
    $('#ax-lightbox').hidden = false;
  }
  /* The same lightbox for pictures the user added to a message. */
  function openPictures(urls, index) {
    const list = (urls || []).filter(Boolean);
    if (!list.length) return;
    lb.deal = null;
    lb.photos = list;
    lb.i = Math.min(Math.max(0, Number(index) || 0), list.length - 1);
    $('#ax-lightbox-title').textContent = list.length > 1 ? 'Your pictures' : 'Your picture';
    $('#ax-lightbox-link').hidden = true;
    renderLightbox();
    $('#ax-lightbox').hidden = false;
  }
  function stepLightbox(delta) {
    if (lb.photos.length < 2) return;
    lb.i = (lb.i + delta + lb.photos.length) % lb.photos.length;
    renderLightbox();
  }
  function closeLightbox() {
    $('#ax-lightbox').hidden = true;
    $('#ax-lightbox .lightbox__stage').classList.remove('is-zoomed');
  }
  function initLightbox() {
    const stage = $('#ax-lightbox .lightbox__stage');
    const img = $('#ax-lightbox-img');
    const aim = (e) => {
      const r = img.getBoundingClientRect();
      const x = Math.max(0, Math.min(100, ((e.clientX - r.left) / r.width) * 100));
      const y = Math.max(0, Math.min(100, ((e.clientY - r.top) / r.height) * 100));
      img.style.transformOrigin = `${x}% ${y}%`;
    };
    img.addEventListener('click', (e) => {
      e.stopPropagation();
      const zoomed = stage.classList.toggle('is-zoomed');
      if (zoomed) aim(e);
      img.title = zoomed ? 'Click to zoom out' : 'Click to zoom';
    });
    stage.addEventListener('mousemove', (e) => {
      if (stage.classList.contains('is-zoomed')) aim(e);
    });
    document.addEventListener('keydown', (e) => {
      if ($('#ax-lightbox').hidden) return;
      if (e.key === 'ArrowRight') stepLightbox(1);
      if (e.key === 'ArrowLeft') stepLightbox(-1);
    });
  }

  /* ---------------------------------------------------------------- routing */
  function initRouting() {
    document.addEventListener('click', async (e) => {
      const tabBtn = e.target.closest('.arttab');
      if (tabBtn) {
        const close = e.target.closest('[data-art-close]');
        if (close) closeArtifact(close.dataset.artClose);
        else {
          ui.active = tabBtn.dataset.art;
          syncSide();
          renderPane();
          markCards();
        }
        return;
      }
      const card = e.target.closest('[data-art-open]');
      if (card) {
        openCard(card.dataset.artOpen);
        return;
      }
      const sendChip = e.target.closest('[data-send]');
      if (sendChip) {
        if (!onChatTab() && !ui.drawerOpen) openDrawer(false);
        sendChatMessage(sendChip.dataset.send);
        return;
      }
      const sugg = e.target.closest('[data-sugg]');
      if (sugg) {
        const kind = sugg.dataset.sugg;
        if (kind === 'draft-new') {
          const input = $('#ax-composer-input');
          input.value = '/snipe ';
          input.focus();
        } else if (kind === 'copy-prompt' && ui.attached) {
          const d = ui.attached;
          A.copyText(`Use the Atlas tools to look at deal ${d.id}: "${d.title}", ${A.money(d.price, d.currency, { exact: true })} on ${A.siteLabel(d.site, true)}. Check the listing and its photos, then tell me if it is worth buying and what to ask the seller.`, 'Prompt');
        }
        return;
      }
      const fill = e.target.closest('[data-fill]');
      if (fill) {
        if (!onChatTab() && !ui.drawerOpen) openDrawer(false);
        const input = $('#ax-composer-input');
        input.value = fill.dataset.fill;
        autosize(input);
        renderDockSuggest();
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
        return;
      }
      const lbNav = e.target.closest('#ax-lightbox [data-gal]');
      if (lbNav) {
        stepLightbox(Number(lbNav.dataset.gal) || 1);
        return;
      }
      const el = e.target.closest('[data-act]');
      if (!el) return;
      const act = el.dataset.act;
      if (act === 'pic-add') openPicturePicker();
      else if (act === 'slash-open') {
        e.stopPropagation();
        toggleSlashMenu();
      } else if (act === 'pic-remove') {
        ui.images = ui.images.filter((p) => String(p.id) !== el.dataset.pid);
        picNote('');
        renderPics();
        focusComposer();
      } else if (act === 'pic-view') {
        const ready = ui.images.filter((p) => p.dataUrl);
        openPictures(ready.map((p) => p.dataUrl), ready.findIndex((p) => String(p.id) === el.dataset.pid));
      } else if (act === 'pic-zoom') {
        openPictures($$('img', el.closest('.msg__pics')).map((img) => img.src), el.dataset.i);
      } else if (act === 'lightbox') openLightbox(el.dataset.id, el.dataset.i);
      else if (act === 'lightbox-close') {
        if (e.target.tagName !== 'IMG') closeLightbox();
      } else if (act === 'art-deal') openArtifact({ kind: 'deal', id: el.dataset.id });
      else if (act === 'art-snipe') openArtifact({ kind: 'snipe', id: el.dataset.id });
      else if (act === 'open-verify') openArtifact({ kind: 'verify', id: el.dataset.id });
      else if (act === 'attach-clear') {
        ui.attached = null;
        renderAttach();
      } else if (act === 'attach-open' && ui.attached) {
        if (isMobile()) openArtifact({ kind: 'deal', id: ui.attached.id, deal: ui.attached });
        else {
          if (!onChatTab()) A.setTab('agent');
          openArtifact({ kind: 'deal', id: ui.attached.id, deal: ui.attached });
        }
      } else if (act === 'draft-create') {
        const art = ui.artifacts.find((a) => a.key === el.dataset.key);
        if (art) A.promptToForm(art.sentence);
      } else if (act === 'drawer-close') closeDrawer();
    });
    document.addEventListener('keydown', (e) => {
      const hero = e.target.closest && e.target.closest('.gal--hero[data-act="lightbox"]');
      if (hero && (e.key === 'Enter' || e.key === ' ')) {
        e.preventDefault();
        openLightbox(hero.dataset.id, hero.dataset.i);
        return;
      }
      if (e.key !== 'Escape') return;
      if (!$('#modal-root').hidden) return;
      if (!$('#ax-lightbox').hidden) closeLightbox();
      else if (ui.paneOpen && (isMobile() || isOverlay() || !ui.drawerOpen)) closePane();
      else if (ui.drawerOpen) closeDrawer();
    });
    document.addEventListener('atlas:me', () => {
      populateModelPicker();
      loadCommands(true);
    });
    document.addEventListener('click', (e) => {
      const x = e.target.closest && e.target.closest('[data-note-x]');
      if (!x) return;
      try { sessionStorage.setItem(`atlas_note_${x.dataset.noteX}`, '1'); } catch (_) { /* ignore */ }
      renderAiNotice();
    });
    document.addEventListener('atlas:ai-status', () => {
      renderAiNotice();
      loadCommands();
      renderCost();
      if (ui.paneOpen) renderPane();
    });
    document.addEventListener('atlas:ready', () => {
      populateModelPicker();
      loadCommands(true);
      probeMcp();
      if (!$('#ax-transcript-inner .msg')) renderEmpty();
      syncSide();
    });
    document.addEventListener('atlas:deal', (e) => {
      const d = e.detail && e.detail.deal;
      if (ui.attached && d && ui.attached.id === d.id) ui.attached = d;
      if (ui.paneOpen) renderPane();
    });
    document.addEventListener('atlas:snipes', (e) => {
      if (!$('#ax-transcript-inner .msg')) renderEmpty();
      const gone = e.detail && e.detail.deleted;
      if (gone) ui.artifacts = ui.artifacts.filter((a) => !(a.kind === 'snipe' && a.id === gone));
      if (ui.paneOpen) {
        if (!ui.artifacts.find((a) => a.key === ui.active)) ui.active = ui.artifacts.length ? ui.artifacts[ui.artifacts.length - 1].key : '';
        renderPane();
      }
    });
    document.addEventListener('atlas:comps', (e) => {
      const d = e.detail || {};
      if (d.deal) openArtifact({ kind: 'comps', title: `Comps: ${d.deal.title}`, data: { ...(d.comps || {}), query: d.deal.title } });
    });
    document.addEventListener('atlas:logout', () => {
      ui.artifacts = [];
      ui.active = '';
      ui.drawerOpen = false;
      ui.paneOpen = false;
      resetChat();
      syncSide();
    });
  }

  function boot() {
    initTheme();
    initRail();
    initSide();
    initChat();
    initRouting();
    initLightbox();
    populateModelPicker();
    syncSide();
    window.AtlasAgentUI = {
      openPane, closePane, openDrawer, closeDrawer, closeDrawerOnMobile, openArtifact, closeArtifact, runVerify, askAboutDeal,
      focusChat: () => { if (!onChatTab()) openDrawer(false); focusComposer(); },
      isShowing: (key) => ui.paneOpen && ui.active === key && !$('#ax-pane').hidden,
      runQuickPrompt: (text) => { if (!onChatTab()) openDrawer(false); sendChatMessage(text); },
      openPaywallModal: () => A.openUpgrade(),
      refreshWorkspaceData: () => A.refreshAll(),
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
