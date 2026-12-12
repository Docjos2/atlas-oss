// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Atlas contributors
/* Atlas: the free, open-source deal radar. App shell, views, forms and data.
   The assistant, the artifact pane and the side bar live in agent_ui.js. */
(() => {
  'use strict';

  /* ------------------------------------------------------------------ state */
  const state = {
    me: null,
    mode: 'selfhost',
    mcpUrl: '',
    mcpToken: '',
    limits: {},
    speedPlan: null,
    ai: null,
    deals: [],
    allDeals: [],
    watchlists: [],
    accounts: [],
    locks: [],
    audit: [],
    holds: [],
    domains: [],
    presets: null,
    presetPick: new Set(),
    mcpLocal: null,
    mcpClient: 'claude_code',
    tab: 'deals',
    filter: 'all',
    siteFilter: '',
    gradeFilter: '',
    feed: '',
    settingsSec: 'ai',
    authMode: 'login',
    live: null,
    es: null,
    esRetry: 0,
    busy: new Set(),
    seenIds: new Set(),
    openDealId: '',
    openSnipeId: '',
    view: 'cards',
    feedPaused: false,
    country: 'US',
    sort: 'best',
    showSkips: false,
  };
  const lsGet = (k, d) => {
    try {
      const v = localStorage.getItem(k);
      return v === null ? d : v;
    } catch (err) {
      return d;
    }
  };
  const lsSet = (k, v) => {
    try { localStorage.setItem(k, v); } catch (err) { /* private mode */ }
  };
  state.view = lsGet('atlas_deals_view', 'cards') === 'compact' ? 'compact' : 'cards';
  state.siteFilter = lsGet('atlas_deals_site', '');
  state.sort = lsGet('atlas_deals_sort', 'best') === 'newest' ? 'newest' : 'best';
  /* Autobuy undo timers, one per deal while its Undo window is open. */
  const autobuyTimers = new Map();
  function autobuyUndoMs() {
    const v = Number(lsGet('atlas_autobuy_undo_ms', '500'));
    return [0, 500, 2000].includes(v) ? v : 500;
  }

  /* -------------------------------------------------------------------- dom */
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (m) => ESC_MAP[m]);
  /* The community invite, in one place. A server may send its own (me.discord_url); otherwise this one. */
  const DISCORD_URL = 'https://discord.gg/hNpESD4Pyn';
  function discordUrl() {
    const sent = String((state.me && (state.me.discord_url || state.me.community_url)) || '');
    return /^https:\/\/(discord\.gg|discord\.com)\//i.test(sent) ? sent : DISCORD_URL;
  }
  function discordLinkHtml(text = 'Join the Discord for help', cls = 'btn btn--sm') {
    return `<a class="${cls}" data-discord href="${esc(discordUrl())}" target="_blank" rel="noopener noreferrer">${esc(text)}</a>`;
  }
  function wireDiscord(root = document) {
    root.querySelectorAll('a[data-discord]').forEach((a) => { a.href = discordUrl(); a.target = '_blank'; a.rel = 'noopener noreferrer'; });
  }
  const num = (v, d = 0) => {
    const n = Number(v);
    return Number.isFinite(n) ? n : d;
  };
  const emit = (name, detail) => document.dispatchEvent(new CustomEvent(name, { detail }));

  /* One money formatter for the whole app (Intl.NumberFormat). Each currency is formatted the
     way its own country writes it: £40, €12.50, 1 234,50 zł, CA$60, CHF 12. */
  const CURRENCY_LOCALE = {
    USD: 'en-US', CAD: 'en-US', AUD: 'en-US', NZD: 'en-US', MXN: 'en-US', GBP: 'en-GB', EUR: 'en-IE',
    PLN: 'pl-PL', SEK: 'sv-SE', DKK: 'da-DK', NOK: 'nb-NO', CZK: 'cs-CZ', HUF: 'hu-HU', RON: 'ro-RO', CHF: 'de-CH', JPY: 'ja-JP',
  };
  const CURRENCY_NAME = {
    USD: 'US dollars', GBP: 'British pounds', EUR: 'Euros', CAD: 'Canadian dollars', AUD: 'Australian dollars',
    PLN: 'Polish złoty', SEK: 'Swedish kronor', DKK: 'Danish kroner', CZK: 'Czech koruna', CHF: 'Swiss francs',
    RON: 'Romanian lei', NOK: 'Norwegian kroner', HUF: 'Hungarian forint',
  };
  /* Each marketplace's own currency (the server sends the real one on every deal; this is for
     forms, before there is a deal). Vinted and OLX follow the domain / country. */
  const SITE_CURRENCY = { offerup: 'USD', mercari: 'USD', craigslist: 'USD', facebook: '', kijiji: 'CAD', marktplaats: 'EUR', wallapop: 'EUR', kleinanzeigen: 'EUR', leboncoin: 'EUR', olx: 'PLN', vinted: '' };

  /* Atlas OSS - the 8 free marketplaces a watchlist can scan. */
  const OSS_SITE_OPTIONS = [
    { id: 'facebook', label: 'Facebook Marketplace', tier: 'oss' },
    { id: 'vinted', label: 'Vinted', tier: 'oss' },
    { id: 'wallapop', label: 'Wallapop', tier: 'oss' },
    { id: 'craigslist', label: 'Craigslist', tier: 'oss' },
    { id: 'offerup', label: 'OfferUp', tier: 'oss' },
    { id: 'mercari', label: 'Mercari', tier: 'oss' },
    { id: 'kijiji', label: 'Kijiji', tier: 'oss' },
    { id: 'marktplaats', label: 'Marktplaats', tier: 'oss' },
  ];
  const PAID_SITE_OPTIONS = [];
  const SITE_OPTIONS = [...OSS_SITE_OPTIONS];
  const SITE_IDS = SITE_OPTIONS.map((s) => s.id);
  const SHORT_SITE = { facebook: 'Facebook', craigslist: 'Craigslist', offerup: 'OfferUp', mercari: 'Mercari', vinted: 'Vinted', wallapop: 'Wallapop', kijiji: 'Kijiji', marktplaats: 'Marktplaats', kleinanzeigen: 'Kleinanzeigen', leboncoin: 'Leboncoin', olx: 'OLX', ebay: 'eBay' };
  const POLL_PRESETS = [15, 30, 60, 180, 300, 600];

  /* Where the user lives decides which sites are offered (tabs, new snipe, Settings).
     Ids the plan does not include drop out, so a free user in Germany gets Vinted and Facebook. */
  const COUNTRIES = [
    { id: 'US', label: 'United States', cur: 'USD', sites: ['facebook', 'offerup', 'craigslist', 'mercari', 'vinted'] },
    { id: 'CA', label: 'Canada', cur: 'CAD', sites: ['facebook', 'kijiji', 'craigslist'] },
    { id: 'GB', label: 'United Kingdom', cur: 'GBP', sites: ['facebook', 'vinted'] },
    { id: 'DE', label: 'Germany', cur: 'EUR', sites: ['kleinanzeigen', 'vinted', 'facebook'] },
    { id: 'FR', label: 'France', cur: 'EUR', sites: ['leboncoin', 'vinted', 'facebook'] },
    { id: 'ES', label: 'Spain', cur: 'EUR', sites: ['wallapop', 'vinted', 'facebook'] },
    { id: 'IT', label: 'Italy', cur: 'EUR', sites: ['vinted', 'wallapop', 'facebook'] },
    { id: 'NL', label: 'Netherlands', cur: 'EUR', sites: ['marktplaats', 'vinted', 'facebook'] },
    { id: 'PL', label: 'Poland', cur: 'PLN', sites: ['olx', 'vinted', 'facebook'] },
    { id: 'PT', label: 'Portugal', cur: 'EUR', sites: ['olx', 'wallapop', 'vinted', 'facebook'] },
  ];
  const COUNTRY_ALIAS = { UK: 'GB', AT: 'DE', CH: 'DE', BE: 'FR', LU: 'FR', IE: 'GB' };
  function countryById(id) {
    return COUNTRIES.find((c) => c.id === id) || null;
  }
  /* The browser's region (en-US, de-DE, fr-BE ...), else the United States. */
  function browserCountry() {
    let locale = '';
    try { locale = Intl.DateTimeFormat().resolvedOptions().locale; } catch (err) { locale = ''; }
    const tags = [...(navigator.languages || []), navigator.language, locale];
    for (const tag of tags) {
      const m = String(tag || '').match(/[-_]([A-Za-z]{2})(?:[-_]|$)/);
      if (!m) continue;
      const code = COUNTRY_ALIAS[m[1].toUpperCase()] || m[1].toUpperCase();
      if (countryById(code)) return code;
    }
    return 'US';
  }

  /* Raw rule codes from the scanner, said the way a person would say them. */
  const FLAG_WORDS = {
    missing_price: 'No price listed',
    no_max_price: 'No max price set',
    over_budget: 'Over your max price',
    over_budget_offer: 'Over your max, try an offer',
    below_min_price: 'Suspiciously cheap',
    negative_margin: 'Loses money at resale',
    thin_margin: 'Thin margin',
    strong_margin: 'Strong margin',
    new_seller_high_price: 'New seller, priced high',
    low_seller_rating: 'Low seller rating',
    trusted_seller: 'Trusted seller',
    seller_unknown: 'Seller has no reviews',
    urgency_language: 'Pushy wording',
    brand_from_title: 'Brand only in the title',
    size_from_title: 'Size only in the title',
    'junk:empty_box': 'Box only',
    'junk:for_parts': 'For parts',
    'junk:not_working': 'Not working',
    'junk:damaged': 'Damaged',
  };
  const PROFIT_FLAGS = new Set(['negative_margin', 'thin_margin', 'strong_margin']);
  const SKIP_FLAG = /^(?:junk:|excluded:|missing_required:|brand_mismatch:|size_mismatch:|missing_price$|below_min_price$|over_budget$|scam)/;
  const sentence = (s) => {
    const t = String(s || '').replace(/[_|]+/g, ' ').replace(/\s*:\s*/g, ' ').replace(/\s+/g, ' ').trim();
    return t ? t.charAt(0).toUpperCase() + t.slice(1) : '';
  };
  /* One flag in plain words, or '' when it should not reach the screen. */
  function flagWords(raw) {
    const code = String(raw || '').trim();
    const low = code.toLowerCase();
    if (!code || /^price_ratio:/.test(low)) return '';
    if (FLAG_WORDS[low]) return FLAG_WORDS[low];
    const [head, ...rest] = low.split(':');
    const arg = rest.join(':').replace(/_/g, ' ').trim();
    if (head === 'excluded') {
      if (/icloud/.test(arg)) return 'iCloud locked';
      if (/\blocked\b|carrier|network lock|sim lock/.test(arg)) return 'Carrier locked';
      return arg ? `Mentions ${arg}` : 'Has a word you skip';
    }
    if (head === 'junk') return sentence(arg) || 'Not the real item';
    if (head === 'missing_required') return `Does not mention ${arg.split('|').join(' or ')}`;
    if (head === 'partial_must_include') return `Does not mention ${arg.split('|').join(' or ')}`;
    if (head === 'brand_mismatch') return 'Wrong brand';
    if (head === 'size_mismatch') return 'Wrong size';
    if (head === 'brand_unverified') return 'Brand not confirmed';
    if (head === 'size_unverified') return 'Size not confirmed';
    return sentence(code);
  }
  /* Country lives in this browser (the server's preferences only keep a fixed set of keys). */
  {
    const saved = lsGet('atlas_country', '');
    state.country = countryById(saved) ? saved : browserCountry();
  }

  /* ------------------------------------------------------------------ icons */
  const ICON_PATHS = {
    chat: '<path d="M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12Z"/>',
    tag: '<path d="M3 11V4a1 1 0 0 1 1-1h7l10 10-8 8L3 11Z"/><circle cx="7.5" cy="7.5" r="1"/>',
    eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
    settings: '<path d="M4 6h8M18 6h2M4 12h2M12 12h8M4 18h10M20 18h0"/><circle cx="15" cy="6" r="2.2"/><circle cx="9" cy="12" r="2.2"/><circle cx="17" cy="18" r="2.2"/>',
    radar: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="4.5"/><path d="M12 12l6.2-6.2"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    search: '<circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/>',
    logs: '<path d="M4 5.5h16M4 10h10M4 14.5h16M4 19h7"/>',
    download: '<path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/>',
    up: '<path d="M12 19V5M6 11l6-6 6 6"/>',
    x: '<path d="M6 6l12 12M18 6 6 18"/>',
    check: '<path d="M5 12.5 9.5 17 19 7.5"/>',
    'chev-r': '<path d="M9 6l6 6-6 6"/>',
    'chev-l': '<path d="M15 6l-6 6 6 6"/>',
    'chev-d': '<path d="M6 9l6 6 6-6"/>',
    'chev-ud': '<path d="M8 9l4-4 4 4M8 15l4 4 4-4"/>',
    ext: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
    bolt: '<path d="M13 2 4 14h7l-1 8 9-12h-7l1-8Z"/>',
    cart: '<path d="M3 4h2.5l2.2 11h10.6L20.5 7H6.6"/><circle cx="9" cy="19" r="1.4"/><circle cx="17" cy="19" r="1.4"/>',
    image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M21 16l-5-5L5 20"/>',
    ban: '<circle cx="12" cy="12" r="9"/><path d="M5.6 5.6l12.8 12.8"/>',
    bell: '<path d="M6 16v-5a6 6 0 0 1 12 0v5l2 2H4l2-2ZM10 21h4"/>',
    user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
    users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20a6.5 6.5 0 0 1 13 0M16 4.8a3.5 3.5 0 0 1 0 6.4M18 14.2a6.5 6.5 0 0 1 3.5 5.8"/>',
    plug: '<path d="M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0V8ZM12 17v5"/>',
    shield: '<path d="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6l8-3Z"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    repeat: '<path d="M4 11a8 8 0 0 1 14-4.5L20 8.5M20 4v4.5h-4.5M20 13a8 8 0 0 1-14 4.5L4 15.5M4 20v-4.5h4.5"/>',
    pause: '<path d="M9 5v14M15 5v14"/>',
    play: '<path d="M7 4.5v15l12-7.5-12-7.5Z"/>',
    trash: '<path d="M4 7h16M10 7V4h4v3M6 7l1 13h10l1-13"/>',
    edit: '<path d="M4 20h4L19 9l-4-4L4 16v4ZM13.5 6.5l4 4"/>',
    menu: '<path d="M4 7h16M4 12h16M4 17h16"/>',
    spark: '<path d="M12 3l2.2 6.8L21 12l-6.8 2.2L12 21l-2.2-6.8L3 12l6.8-2.2L12 3Z"/>',
    box: '<path d="M3 8l9-5 9 5v8l-9 5-9-5V8ZM3 8l9 5 9-5M12 13v8"/>',
    dollar: '<path d="M12 3v18M16.5 8c-.6-1.5-2.2-2.5-4.5-2.5-2.5 0-4.5 1.2-4.5 3.2 0 4.3 9.5 2.3 9.5 6.6 0 2-2.1 3.2-5 3.2-2.5 0-4.3-1-5-2.5"/>',
    slash: '<path d="M15 4 9 20"/>',
    moon: '<path d="M20 14.5A8.5 8.5 0 0 1 9.5 4 8.5 8.5 0 1 0 20 14.5Z"/>',
    sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    filter: '<path d="M3 5h18l-7 8.5V20l-4-2v-4.5L3 5Z"/>',
    mappin: '<path d="M12 21s7-6.2 7-11.5a7 7 0 0 0-14 0C5 14.8 12 21 12 21Z"/><circle cx="12" cy="9.5" r="2.5"/>',
    more: '<circle cx="5" cy="12" r="1.2"/><circle cx="12" cy="12" r="1.2"/><circle cx="19" cy="12" r="1.2"/>',
    copy: '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a1 1 0 0 1 1-1h10"/>',
    lock: '<rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
    sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
    'arrow-r': '<path d="M5 12h14M13 6l6 6-6 6"/>',
    trend: '<path d="M3 17l6-6 4 4 8-8M15 7h6v6"/>',
    camera: '<path d="M4 8h3l2-3h6l2 3h3v11H4V8Z"/><circle cx="12" cy="13" r="3.5"/>',
    store: '<path d="M4 9l1.5-5h13L20 9M4 9v11h16V9M4 9h16M9 20v-6h6v6"/>',
    key: '<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>',
    grid: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
    list: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
    receipt: '<path d="M6 3h12v18l-3-2-3 2-3-2-3 2V3ZM9 8h6M9 12h6"/>',
    undo: '<path d="M9 7 4 12l5 5"/><path d="M4 12h10a6 6 0 0 1 6 6v1"/>',
    help: '<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5a2.5 2.5 0 1 1 3.5 2.3c-.7.4-1 1-1 1.7M12 17h.01"/>',
  };
  function icon(name, size) {
    const body = ICON_PATHS[name] || ICON_PATHS.spark;
    const cls = size === 14 ? 'ic ic--14' : size === 20 ? 'ic ic--20' : 'ic';
    const style = size && size !== 14 && size !== 20 && size !== 16 ? ` style="width:${size}px;height:${size}px"` : '';
    return `<svg class="${cls}"${style} viewBox="0 0 24 24" aria-hidden="true">${body}</svg>`;
  }
  function hydrateIcons(root) {
    $$('i[data-icon]:not([data-kit])', root || document).forEach((el) => {
      el.setAttribute('data-kit', '');
      el.innerHTML = icon(el.getAttribute('data-icon'), Number(el.getAttribute('data-size')) || 0);
    });
  }

  /* Product glyphs drawn on a light tile when a listing has no photo (works offline). */
  const INK = '#2b2c31';
  const MID = '#8f9099';
  const GLYPHS = {
    phone: `<rect x="34" y="12" width="32" height="76" rx="7" fill="${MID}"/><rect x="37" y="15" width="26" height="70" rx="5" fill="${INK}"/><rect x="40" y="19" width="12" height="12" rx="4" fill="${MID}"/>`,
    console: `<path d="M38 12h20a4 4 0 0 1 4 4v68a4 4 0 0 1-4 4H38z" fill="#fff" stroke="${MID}" stroke-width="2"/><rect x="44" y="12" width="9" height="76" fill="${INK}"/><rect x="66" y="62" width="20" height="13" rx="6" fill="#fff" stroke="${MID}" stroke-width="2"/>`,
    laptop: `<rect x="20" y="24" width="60" height="40" rx="4" fill="${INK}"/><rect x="24" y="28" width="52" height="32" rx="2" fill="#5b6f9e"/><path d="M12 68h76l-4 8H16z" fill="${MID}"/>`,
    handheld: `<rect x="10" y="32" width="80" height="36" rx="8" fill="${INK}"/><rect x="26" y="36" width="48" height="28" rx="2" fill="#6fb6c9"/><rect x="10" y="32" width="14" height="36" rx="7" fill="#e5484d"/><rect x="76" y="32" width="14" height="36" rx="7" fill="#3b82f6"/>`,
    car: `<path d="M14 58l8-18a6 6 0 0 1 5.5-3.6h31a6 6 0 0 1 4.7 2.3L74 50l10 3a5 5 0 0 1 3.5 4.8V66H12v-5a3 3 0 0 1 2-3z" fill="${INK}"/><path d="M27 41h15v10H23zM46 41h13l8 10H46z" fill="#9fb4c8"/><circle cx="30" cy="67" r="8" fill="${INK}" stroke="#e9e9ec" stroke-width="3"/><circle cx="70" cy="67" r="8" fill="${INK}" stroke="#e9e9ec" stroke-width="3"/>`,
    camera: `<rect x="14" y="30" width="72" height="46" rx="6" fill="${INK}"/><rect x="36" y="22" width="22" height="10" rx="2" fill="${MID}"/><circle cx="50" cy="53" r="16" fill="${MID}"/><circle cx="50" cy="53" r="10" fill="${INK}"/>`,
    headphones: `<path d="M22 60V50a28 28 0 0 1 56 0v10" fill="none" stroke="${INK}" stroke-width="6"/><rect x="14" y="54" width="16" height="28" rx="7" fill="${INK}"/><rect x="70" y="54" width="16" height="28" rx="7" fill="${INK}"/>`,
    watch: `<rect x="38" y="8" width="24" height="84" rx="6" fill="${MID}"/><rect x="30" y="28" width="40" height="44" rx="10" fill="${INK}"/><rect x="35" y="33" width="30" height="34" rx="6" fill="#3d4a66"/>`,
    shoe: `<path d="M10 62c0-6 4-10 4-18l14 2c4 8 12 12 26 16l28 6a8 8 0 0 1 6 7.8V78H10z" fill="${INK}"/><path d="M10 74h78v6H10z" fill="#fff" stroke="${MID}" stroke-width="2"/>`,
    tablet: `<rect x="22" y="12" width="56" height="76" rx="6" fill="${INK}"/><rect x="26" y="16" width="48" height="68" rx="3" fill="#6f7fa6"/>`,
    box: `<path d="M50 12l34 18v40L50 88 16 70V30z" fill="${MID}"/><path d="M50 48l34-18v40L50 88z" fill="${INK}"/><path d="M33 21l34 18" stroke="#e9e9ec" stroke-width="4"/>`,
  };
  function glyphFor(title) {
    const t = String(title || '').toLowerCase();
    if (/ipad|tablet|galaxy tab/.test(t)) return 'tablet';
    if (/iphone|pixel|galaxy|phone|oneplus/.test(t)) return 'phone';
    if (/switch|steam deck|rog ally|game boy/.test(t)) return 'handheld';
    if (/ps5|ps4|playstation|xbox/.test(t)) return 'console';
    if (/macbook|laptop|thinkpad|chromebook|surface/.test(t)) return 'laptop';
    if (/civic|camry|corolla|accord|car\b|truck|honda|toyota|ford/.test(t)) return 'car';
    if (/camera|cyber-shot|canon|nikon|fujifilm|gopro|lens/.test(t)) return 'camera';
    if (/airpods|headphone|earbuds|wh-1000|beats|bose/.test(t)) return 'headphones';
    if (/watch|rolex|seiko|garmin/.test(t)) return 'watch';
    if (/nike|jordan|yeezy|sneaker|shoe|adidas|new balance/.test(t)) return 'shoe';
    return 'box';
  }
  function glyphSvg(title) {
    return `<svg viewBox="0 0 100 100" aria-hidden="true">${GLYPHS[glyphFor(title)]}</svg>`;
  }
  /* Thumbnail: the listing photo when there is one, otherwise a product glyph. */
  function thumbHtml(deal, cls = '') {
    const glyph = glyphSvg(deal && deal.title);
    const photo = deal && /^https?:\/\//.test(String(deal.photo_url || '')) ? deal.photo_url : '';
    const inner = photo
      ? `<img src="${esc(photo)}" alt="" loading="lazy" referrerpolicy="no-referrer" data-fallback="1" />`
      : glyph;
    return `<span class="thumb ${cls}" data-glyph="${esc(glyphFor(deal && deal.title))}">${inner}</span>`;
  }
  /* Broken listing photos fall back to the glyph. */
  document.addEventListener('error', (event) => {
    const img = event.target;
    if (!(img instanceof HTMLImageElement) || !img.dataset.fallback) return;
    const tile = img.closest('.thumb, .gal');
    if (tile) tile.innerHTML = `<svg viewBox="0 0 100 100" aria-hidden="true">${GLYPHS[tile.dataset.glyph] || GLYPHS.box}</svg>`;
  }, true);

  /* --------------------------------------------------------------- format */
  const curCode = (c) => {
    const s = String(c || '').trim().toUpperCase();
    return /^[A-Z]{3}$/.test(s) ? s : '';
  };
  /* "Show prices in": '' = each listing's own currency, else every price converted to it. */
  function displayCur() {
    return curCode(state.ai && state.ai.prefs && state.ai.prefs.display_currency);
  }
  /* The user's own currency: what they type amounts in when nothing else says. */
  function currency() {
    return displayCur() || curCode(state.ai && state.ai.prefs && state.ai.prefs.currency) || (country() && country().cur) || 'USD';
  }
  function fxInfo() {
    return (state.ai && state.ai.fx) || null;
  }
  /* Amount in `from` as `to`; null when either currency has no rate (never guess). */
  function fxConvert(amount, from, to) {
    const n = num(amount, NaN);
    const f = curCode(from);
    const t = curCode(to);
    if (!Number.isFinite(n) || !f || !t) return null;
    if (f === t) return n;
    const rates = (fxInfo() && fxInfo().rates) || {};
    const rf = num(rates[f], 0);
    const rt = num(rates[t], 0);
    if (!(rf > 0 && rt > 0)) return null;
    return (n / rf) * rt;
  }
  const _nfCache = new Map();
  /* Plain formatting in one currency: whole amounts without .00, converted USD always shows cents. */
  function formatMoney(amount, cur, opts = {}) {
    const n = num(amount, NaN);
    if (!Number.isFinite(n)) return '–';
    const code = curCode(cur) || currency();
    const abs = Math.abs(n);
    const whole = !opts.cents && Math.abs(abs - Math.round(abs)) < 0.005;
    const key = `${code}|${whole}`;
    let nf = _nfCache.get(key);
    if (!nf) {
      try {
        nf = new Intl.NumberFormat(CURRENCY_LOCALE[code] || undefined, {
          style: 'currency', currency: code, currencyDisplay: code === 'CAD' || code === 'AUD' ? 'symbol' : 'narrowSymbol',
          minimumFractionDigits: whole ? 0 : 2, maximumFractionDigits: whole ? 0 : 2,
        });
      } catch (err) {
        nf = { format: (v) => `${v.toFixed(whole ? 0 : 2)} ${code}` };
      }
      _nfCache.set(key, nf);
    }
    const body = nf.format(abs);
    const sign = n < 0 ? '-' : opts.signed && n > 0 ? '+' : '';
    return `${sign}${body}`;
  }
  /* Money as the user wants to see it. In "own currency" mode, or for a price on a buy button
     (opts.exact), the listing's own amount. Otherwise converted to the chosen currency and marked
     "≈" (it is an estimate at the daily reference rate); a missing rate shows the original. */
  function money(amount, cur, opts = {}) {
    const own = curCode(cur) || currency();
    const shown = opts.exact ? '' : displayCur();
    if (!shown || shown === own) return formatMoney(amount, own, opts);
    const conv = fxConvert(amount, own, shown);
    if (conv === null) return formatMoney(amount, own, opts);
    return `≈${formatMoney(conv, shown, { ...opts, cents: shown === 'USD' })}`;
  }
  /* Is this amount shown converted? Then the original goes in a hover title / the deal pane. */
  function isConverted(cur) {
    const shown = displayCur();
    const own = curCode(cur) || currency();
    return Boolean(shown && shown !== own && fxConvert(1, own, shown) !== null);
  }
  /* Example amounts in sentences we suggest, in the user's own currency ("under £480"). */
  function exMoney(n) {
    return formatMoney(n, currency());
  }
  function fxNote() {
    const fx = fxInfo();
    return fx && fx.as_of ? `approximate, at the reference rate of ${fx.as_of}` : 'approximate';
  }
  /* title="" text for a converted amount: the listed price, exactly. */
  function moneyTitle(amount, cur) {
    if (!isConverted(cur)) return '';
    return `Listed at ${formatMoney(amount, cur)} (${fxNote()})`;
  }
  function moneyTitleAttr(amount, cur) {
    const t = moneyTitle(amount, cur);
    return t ? ` title="${esc(t)}"` : '';
  }
  function siteLabel(site, long) {
    const s = String(site || '').toLowerCase();
    if (long) return (SITE_OPTIONS.find((o) => o.id === s) || {}).label || SHORT_SITE[s] || s;
    return SHORT_SITE[s] || s;
  }
  /* The real marketplace icon (static/sites/<id>.png) on a white backing. 16px beside a name, 20px alone. */
  const SITE_ICONS = new Set(['facebook', 'offerup', 'craigslist', 'mercari', 'vinted', 'wallapop', 'kijiji', 'marktplaats', 'kleinanzeigen', 'leboncoin', 'olx', 'ebay', 'discord', 'telegram']);
  function siteIcon(site, size = 16) {
    const s = String(site || '').toLowerCase();
    if (!SITE_ICONS.has(s)) return '';
    return `<img class="siteic${size === 20 ? ' siteic--20' : ''}" src="/static/sites/${esc(s)}.png" alt="" width="${size}" height="${size}" decoding="async" draggable="false" />`;
  }
  function siteTag(site) {
    const s = String(site || 'vinted').toLowerCase();
    return `<span class="at-site at-site--flat" data-site="${esc(s)}">${siteIcon(s)}<span>${esc(siteLabel(s))}</span></span>`;
  }
  function timeAgo(ts) {
    const t = num(ts, 0);
    if (!t) return 'never';
    const diff = Date.now() / 1000 - t;
    if (diff < 45) return 'just now';
    if (diff < 3600) return `${Math.max(1, Math.round(diff / 60))}m ago`;
    if (diff < 86400) return `${Math.round(diff / 3600)}h ago`;
    if (diff < 604800) return `${Math.round(diff / 86400)}d ago`;
    return new Date(t * 1000).toLocaleDateString();
  }
  function clockTime(ts) {
    const t = num(ts, 0);
    if (!t) return '';
    return new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }
  function speedLabel(sec) {
    const s = num(sec, 60);
    if (s < 60) return `every ${s}s`;
    if (s % 60 === 0) return `every ${s / 60} min`;
    return `every ${s}s`;
  }

  /* -------------------------------------------------------------- errors */
  const ERROR_TEXT = {
    invalid_credentials: 'That email and password do not match. Try again.',
    email_already_registered: 'That email already has an account. Sign in instead.',
    password_too_short_min_8: 'Use at least 8 characters for the password.',
    invalid_email: 'Enter a valid email address.',
    signup_disabled: 'New accounts are switched off on this server.',
    signup_unavailable_in_selfhost_mode: 'This is a self-hosted Atlas. There is no sign up, you are already in.',
    query_required: 'Say what to look for.',
    max_price_required: 'Add a max price above 0.',
    watchlist_limit_reached: 'You have reached the number of snipes your plan allows. Delete or pause one first.',
    autobuy_requires_pro_tier: 'Autobuy is part of Atlas Cloud.',
    autobuy_unavailable_in_oss: 'Autobuy is not part of the free app.',
    ebay_comps_require_pro_tier: 'eBay sold comps are part of Atlas Cloud.',
    no_vinted_account_connected: 'Connect a Vinted account first.',
    invalid_discord_webhook: 'That is not a Discord webhook link. It should start with https://discord.com/api/webhooks/.',
    unknown_timezone: 'That timezone is not recognised. Try a name like America/Phoenix.',
    invalid_ai_provider: 'Pick a provider from the list.',
    atlas_ai_payment_pending: 'Your payment is still being confirmed. This usually takes a few seconds.',
    atlas_ai_claim_failed: 'Atlas could not add the credits from that payment. Try again, and if it keeps failing, contact support with your payment receipt.',
    atlas_ai_trial_unavailable: 'That is not available right now. Buy a pack or use your own key.',
    atlas_ai_trial_used: 'That was already used on this Atlas. Buy a pack or use your own key.',
    invalid_proxy_list: 'Enter up to 500 proxies, one per line, like http://user:pass@host:port.',
    atlas_ai_no_credits: 'Not enough Atlas AI credits for this request. Refill to continue.',
    atlas_ai_key_format: 'Atlas AI keys start with atl_ai_ and contain only letters, numbers, - and _. Check that you copied the whole key.',
    atlas_ai_key_invalid: 'That Atlas AI key is not valid or was turned off. Paste the key again or buy a new pack.',
    atlas_ai_unreachable: 'Atlas AI is not answering right now. Try again in a few minutes, or switch to your own key.',
    atlas_ai_checkout_failed: 'Secure checkout did not open. Try again in a minute.',
    atlas_ai_handoff_invalid: 'That link was already used or has expired.',
    atlas_ai_key_blocked: 'That key is blocked while a payment on it is in dispute. It works again once that is settled.',
    cookies_required: 'Paste the cookies for the account.',
    could_not_parse_cookies: 'Those cookies could not be read. Paste the Cookie header or a Cookie-Editor export.',
    unsupported_domain: 'That Vinted domain is not supported.',
    deal_not_found: 'That deal no longer exists.',
    watchlist_not_found: 'That snipe no longer exists.',
    account_not_found: 'That account no longer exists.',
    oss_feature_disabled: 'That is part of Atlas Cloud and not in the free app.',
    message_required: 'Type a message first.',
  };
  function errorText(code) {
    const raw = String(code || '').trim();
    const key = raw.split(':')[0];
    if (ERROR_TEXT[key]) return ERROR_TEXT[key];
    if (/^scan_failed/.test(raw)) return `The scan did not finish: ${raw.split(':').slice(1).join(':').trim() || 'the marketplace did not answer'}. Try again in a minute.`;
    if (/network/i.test(raw)) return 'Atlas could not reach the server. Check that it is running and try again.';
    const text = raw.replace(/_/g, ' ');
    return text ? text.charAt(0).toUpperCase() + text.slice(1) : 'Something went wrong. Try again.';
  }

  /* Marketplace errors can carry a whole HTML page; show something a person can read. */
  function cleanError(raw) {
    const s = String(raw || '');
    const http = s.match(/http[_ ](\d{3})/i);
    if (http) {
      const code = http[1];
      return code === '403' || code === '401' ? `The marketplace refused the session (HTTP ${code}). Paste fresh cookies.` : `The marketplace answered HTTP ${code}.`;
    }
    return s.replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 120);
  }

  /* ---------------------------------------------------------------- toast */
  function toast(message, kind = '') {
    const root = $('#toast-root');
    if (!root) return;
    const el = document.createElement('div');
    el.className = `toast ${kind ? `toast--${kind}` : ''}`;
    el.innerHTML = `<span class="dot"></span><span>${esc(message)}</span>`;
    root.appendChild(el);
    while (root.children.length > 3) root.firstElementChild.remove();
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transform = 'translateY(6px)';
      setTimeout(() => el.remove(), 220);
    }, kind === 'bad' ? 5200 : 3000);
  }

  /* ------------------------------------------------------------------ api */
  class ApiError extends Error {
    constructor(message, status, data) {
      super(message);
      this.status = status;
      this.data = data;
    }
  }
  async function api(path, options = {}) {
    const { method = 'GET', body, silent } = options;
    let res;
    try {
      res = await fetch(path, {
        method,
        credentials: 'same-origin',
        headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });
    } catch (err) {
      if (!silent) toast(errorText('network'), 'bad');
      throw new ApiError('network', 0);
    }
    let data = null;
    try {
      data = await res.json();
    } catch (err) {
      data = null;
    }
    if (res.status === 401 && !/\/api\/auth\//.test(path)) {
      showAuth();
      throw new ApiError('unauthorized', 401);
    }
    if (!res.ok || (data && data.ok === false && !options.allowFalse)) {
      const code = (data && (data.error || data.message)) || `request_failed_${res.status}`;
      if (!silent) toast(errorText(code), 'bad');
      throw new ApiError(String(code), res.status, data);
    }
    return data || {};
  }

  /* ---------------------------------------------------------------- plan */
  /* The server decides what each plan may do; tier_limits is its answer. */
  function plan() {
    const l = state.limits || {};
    const autobuy = Boolean(l.autobuy_allowed);
    const comps = Boolean(l.ebay_comps_allowed);
    return {
      autobuy,
      comps,
      paid: autobuy || comps,
      label: autobuy || comps ? (l.label || 'Pro') : 'Free',
      maxWatchlists: l.max_watchlists,
      minPoll: num(l.min_poll_sec, state.mode === 'selfhost' ? 10 : 60),
    };
  }
  function planSiteOptions() {
    return plan().paid ? SITE_OPTIONS : OSS_SITE_OPTIONS;
  }
  function country() {
    return countryById(state.country) || COUNTRIES[0];
  }
  /* What this user is offered: their country's sites that their plan includes, in the country's order. */
  function siteOptions() {
    const allowed = planSiteOptions();
    const out = country().sites.map((id) => allowed.find((o) => o.id === id)).filter(Boolean);
    return out.length ? out : allowed.filter((o) => o.id === 'facebook');
  }
  /* The country's sites that need Atlas Cloud on this plan (shown once, in Settings). */
  function cloudOnlySites() {
    const allowed = planSiteOptions().map((o) => o.id);
    return country().sites.filter((id) => !allowed.includes(id));
  }
  function setCountry(id) {
    if (!countryById(id)) return;
    state.country = id;
    lsSet('atlas_country', id);
    state.siteFilter = '';
    lsSet('atlas_deals_site', '');
    renderDeals();
    emit('atlas:country', { country: id });
  }
  function aiReady() {
    return Boolean(state.ai && state.ai.effective && state.ai.effective.configured);
  }
  /* What the app calls the model in use. Atlas AI is only ever "Atlas AI": never a model id or a vendor. */
  function aiName(eff) {
    const e = eff || (state.ai && state.ai.effective) || {};
    if (e.provider === 'atlas') return 'Atlas AI';
    return e.model_label || e.model || 'your model';
  }

  /* ------------------------------------------------------------ auth gate */
  function showAuth() {
    const gate = $('#auth-gate');
    if (!gate) return;
    gate.hidden = false;
    if (state.es) {
      state.es.close();
      state.es = null;
    }
    setAuthMode(state.authMode);
    if (!gate.contains(document.activeElement)) $('#auth-email').focus();
  }
  function hideAuth() {
    const gate = $('#auth-gate');
    if (gate) gate.hidden = true;
  }
  function setAuthMode(mode) {
    state.authMode = mode;
    const signup = mode === 'signup';
    $('#auth-title').textContent = signup ? 'Create your Atlas account' : 'Sign in to Atlas';
    $('#auth-sub').textContent = signup ? 'Free. Snipe listings on 8 marketplaces and check photos with your own AI.' : 'Your snipes, deals and assistant in one place.';
    $('#auth-submit').textContent = signup ? 'Create account' : 'Sign in';
    $('#auth-switch').textContent = signup ? 'I already have an account' : 'New here? Create an account';
    $('#auth-password').autocomplete = signup ? 'new-password' : 'current-password';
    const note = $('#auth-note');
    note.textContent = '';
    note.classList.remove('is-bad');
  }
  async function submitAuth(event) {
    event.preventDefault();
    const email = $('#auth-email').value || '';
    const password = $('#auth-password').value || '';
    const btn = $('#auth-submit');
    const note = $('#auth-note');
    btn.disabled = true;
    try {
      const path = state.authMode === 'signup' ? '/api/auth/signup' : '/api/auth/login';
      await api(path, { method: 'POST', body: { email, password }, silent: true });
      hideAuth();
      $('#auth-password').value = '';
      toast(state.authMode === 'signup' ? 'Account created. Welcome to Atlas.' : 'Signed in', 'good');
      await startApp();
    } catch (err) {
      note.textContent = errorText(err.message);
      note.classList.add('is-bad');
    } finally {
      btn.disabled = false;
    }
  }
  async function logout() {
    try {
      await api('/api/auth/logout', { method: 'POST', body: {}, silent: true });
    } catch (err) {
      /* the cookie is cleared either way */
    }
    state.me = null;
    state.deals = [];
    state.allDeals = [];
    state.watchlists = [];
    emit('atlas:logout');
    if (state.mode === 'hosted') {
      setAuthMode('login');
      showAuth();
    } else {
      toast('Self-hosted Atlas has no sign in. You are still here.', 'good');
    }
  }

  /* ------------------------------------------------------------------- me */
  function applyMe(payload) {
    const user = payload.user || {};
    state.me = user;
    state.mode = payload.mode || user.mode || state.mode;
    state.mcpUrl = payload.mcp_url || user.mcp_url || state.mcpUrl;
    state.mcpToken = user.mcp_token || state.mcpToken;
    state.limits = payload.tier_limits || user.tier_limits || state.limits || {};
    if (payload.speed_plan) state.speedPlan = payload.speed_plan;
    if (payload.ai) state.ai = payload.ai;
    if (Array.isArray(payload.domains) && payload.domains.length) state.domains = payload.domains;
    document.body.classList.toggle('is-paid', plan().paid);
    document.body.classList.toggle('is-hosted', state.mode === 'hosted');
    renderChrome();
    emit('atlas:me', { me: state.me, ai: state.ai });
    if (state.atlasAi) renderAtlasBadges();
    /* Deals drawn before the settings arrived (or before "Show prices in" changed) are drawn again
       so every amount uses the right currency. */
    const moneyKey = `${displayCur()}|${currency()}|${(fxInfo() && fxInfo().as_of) || ''}`;
    if (state.moneyKey !== moneyKey && (state.allDeals || []).length) {
      usualCache = null;
      try { renderAll(); } catch (err) { /* a later render picks it up */ }
    }
    state.moneyKey = moneyKey;
  }

  function renderChrome() {
    const user = state.me || {};
    const p = plan();
    const hosted = state.mode === 'hosted';
    const email = user.email || (hosted ? 'Atlas account' : 'Self-hosted');
    $('#ax-user-email').textContent = email;
    $('#ax-user-initials').textContent = (String(user.email || 'A').trim()[0] || 'A').toUpperCase();
    $('#ax-user-mode').textContent = hosted ? 'Signed in' : 'Self-host on this machine';
    $('#ax-plan-badge').textContent = p.label;
    $('#ax-plan-badge').className = `tag ${p.paid ? 'tag--accent' : ''}`;
    $('#ax-upgrade-btn').hidden = p.paid;
    $('#brand-sub').textContent = p.paid ? `${p.label} plan` : 'Free and open source';
    $$('[data-free-only]').forEach((el) => { el.hidden = p.paid; });
    $('#set-logout').hidden = !hosted;

    const activePill = $('#pill-active');
    const active = user.active_now !== false;
    $('#pill-active-text').textContent = active ? 'Live' : 'Asleep';
    activePill.title = active
      ? (user.active_hours_enabled ? `Scanning now. Sleep schedule ${pad2(user.active_start_hour ?? 7)}:00 to ${pad2(user.active_end_hour ?? 23)}:00.` : 'Scanning around the clock')
      : 'Outside your awake hours. Snipes are paused.';

    const dry = user.dry_run_global !== false;
    const modePill = $('#pill-mode');
    modePill.textContent = dry ? 'Dry run' : 'Live buying';
    modePill.className = `tag tag--btn ${dry ? '' : 'tag--warn'}`;
    modePill.title = dry ? 'Dry run: nothing is bought. Change it in Settings, Profit and buying.' : 'Live buying is on. Your spend caps still apply.';
    renderCounts();
  }
  const pad2 = (n) => String(num(n, 0)).padStart(2, '0');

  function renderCounts() {
    const fresh = state.allDeals.filter((d) => (d.status || 'new') === 'new').length;
    $('#nav-count-deals').textContent = fresh ? String(fresh) : '';
    $('#nav-count-watchlists').textContent = state.watchlists.length ? String(state.watchlists.length) : '';
    $('#nav-count-accounts').textContent = state.accounts.length ? String(state.accounts.length) : '';
    renderRailSnipes();
  }

  function renderRailSnipes() {
    const root = $('#rail-snipes');
    if (!root) return;
    if (!state.watchlists.length) {
      root.innerHTML = '<button class="sniperow" type="button" data-act="wl-new"><span class="clip">Add your first snipe</span></button>';
      return;
    }
    const counts = {};
    state.allDeals.forEach((d) => { if (d.watchlist_id && d.status !== 'dismissed') counts[d.watchlist_id] = (counts[d.watchlist_id] || 0) + 1; });
    root.innerHTML = state.watchlists.map((w) => `
      <button class="sniperow ${w.enabled ? '' : 'is-paused'}" type="button" data-act="feed" data-id="${esc(w.id)}" aria-current="${state.tab === 'deals' && state.feed === w.id}" title="${esc(w.enabled ? 'Live' : 'Paused')}: ${esc(w.name || w.query)}">
        <span class="clip">${esc(w.name || w.query)}</span>
        <span class="n">${w.enabled ? counts[w.id] || '' : 'Paused'}</span>
      </button>`).join('');
  }

  function showBootError(message) {
    const boot = $('#boot');
    if (!boot) return;
    boot.innerHTML = `<div class="empty sky sky--soft"><div class="empty__title">Atlas could not start. ${esc(errorText(message))}</div><button class="btn btn--primary" type="button" onclick="location.reload()">Try again</button></div>`;
    boot.hidden = false;
  }

  /* --------------------------------------------------------------- views */
  const TABS = ['deals', 'watchlists', 'agent', 'accounts', 'settings', 'logs'];
  const TITLES = { deals: 'Deals', watchlists: 'Watchlists', agent: 'Chat', accounts: 'Accounts', settings: 'Settings', logs: 'Logs' };

  function setTab(tab, opts = {}) {
    if (!TABS.includes(tab)) tab = 'deals';
    const prev = state.tab;
    state.tab = tab;
    document.body.dataset.tab = tab;
    TABS.forEach((t) => {
      const view = $(`#view-${t}`);
      if (view) view.hidden = t !== tab;
    });
    $('#boot').hidden = true;
    $$('#tabbar .tab').forEach((b) => b.setAttribute('aria-current', String(b.dataset.tab === tab)));
    $('#view-title').textContent = TITLES[tab];
    $$('.topbar [data-views]').forEach((el) => {
      el.hidden = !String(el.dataset.views).split(' ').includes(tab);
    });
    $('#ax-shell').classList.remove('is-rail-open');
    renderSub();
    if (tab === 'accounts') loadSafety();
    if (tab === 'settings') openSettings(opts.sec || state.settingsSec);
    if (tab !== 'settings' || !opts.sec) updateHash();
    renderRailSnipes();
    if (prev !== tab || opts.force) emit('atlas:tab', { tab, prev });
  }
  function updateHash() {
    const hash = state.tab === 'settings' ? `#settings/${state.settingsSec}` : `#${state.tab}`;
    if (location.hash !== hash) history.replaceState(null, '', hash);
  }
  function renderSub() {
    const sub = $('#view-sub');
    if (!sub) return;
    const p = plan();
    if (state.tab === 'deals') {
      const fresh = state.allDeals.filter((d) => (d.status || 'new') === 'new').length;
      const live = state.watchlists.filter((w) => w.enabled).length;
      sub.textContent = `${fresh} new, ${live} live snipe${live === 1 ? '' : 's'}`;
    } else if (state.tab === 'watchlists') {
      const max = p.maxWatchlists;
      sub.textContent = `${state.watchlists.length}${max && max < 1000 ? ` of ${max}` : ''} snipes`;
    } else if (state.tab === 'accounts') {
      sub.textContent = `${state.accounts.length} connected`;
    } else if (state.tab === 'agent') {
      sub.textContent = aiReady() ? `Using ${aiName()}` : 'No AI model yet';
    } else {
      sub.textContent = '';
    }
  }

  async function refreshAll() {
    await Promise.all([
      loadDeals().catch(() => {}),
      loadAllDeals().catch(() => {}),
      loadWatchlists().catch(() => {}),
      loadAccounts().catch(() => {}),
    ]);
    renderAll();
  }
  function renderAll() {
    renderChrome();
    renderDeals();
    renderWatchlists();
    renderAccounts();
    renderSub();
  }

  /* ---------------------------------------------------------------- deals */
  async function loadDeals() {
    const q = new URLSearchParams({ limit: '120' });
    if (state.filter !== 'all') q.set('status', state.filter);
    if (state.gradeFilter) q.set('min_grade', state.gradeFilter);
    if (state.feed) q.set('watchlist_id', state.feed);
    const data = await api(`/api/deals?${q.toString()}`, { silent: true });
    state.deals = data.deals || [];
  }
  async function loadAllDeals() {
    const data = await api('/api/deals?limit=300', { silent: true });
    state.allDeals = data.deals || [];
    state.allDeals.forEach((d) => state.seenIds.add(d.id));
    usualCache = null;
  }
  function dealById(id) {
    return state.deals.find((d) => d.id === id) || state.allDeals.find((d) => d.id === id) || null;
  }
  function mergeDeal(fresh) {
    if (!fresh || !fresh.id) return;
    [state.deals, state.allDeals].forEach((list) => {
      const i = list.findIndex((d) => d.id === fresh.id);
      if (i >= 0) list[i] = { ...list[i], ...fresh };
    });
    usualCache = null;
    patchDeal(fresh.id);
    emit('atlas:deal', { deal: dealById(fresh.id) });
  }
  function snipeFor(deal) {
    return state.watchlists.find((w) => w.id === (deal && deal.watchlist_id)) || null;
  }
  function photoCheck(deal) {
    const v = deal && deal.stage2_verdict;
    return v && typeof v === 'object' && v.photo_verify && typeof v.photo_verify === 'object' ? v.photo_verify : null;
  }
  function dealGrade(deal) {
    const pv = photoCheck(deal);
    const g = String((pv && pv.grade) || deal.stage2_grade || deal.stage1_grade || 'C').toUpperCase()[0];
    return 'ABCDF'.includes(g) ? g : 'C';
  }
  /* The grade and 0 to 100 score the server gave, or nothing: never a made-up default. */
  function knownGrade(deal) {
    const pv = photoCheck(deal);
    const g = String((pv && pv.grade) || (deal && (deal.stage2_grade || deal.stage1_grade)) || '').trim().toUpperCase().charAt(0);
    return g && 'ABCDF'.includes(g) ? g : '';
  }
  function knownScore(deal) {
    const pv = photoCheck(deal);
    const raw = pv && pv.score !== undefined && pv.score !== null && pv.score !== '' ? pv.score : deal && deal.stage1_score;
    if (raw === null || raw === undefined || raw === '') return null;
    const n = Number(raw);
    return Number.isFinite(n) ? Math.max(0, Math.min(100, Math.round(n))) : null;
  }
  /* The snipe's max price as the user typed it, and its currency ('' = a snipe from before
     currencies: its max is read in each listing's own currency, as it always was). */
  function snipeMaxRaw(deal) {
    const sent = num(deal && deal.watchlist_max_price, 0);
    const wl = snipeFor(deal);
    const amount = sent > 0 ? sent : wl ? num(wl.max_price, 0) : 0;
    const cur = curCode(deal && deal.watchlist_currency !== undefined ? deal.watchlist_currency : wl && wl.currency);
    return { amount, cur: cur || curCode(deal && deal.currency) };
  }
  /* The snipe's max price in the deal's currency, so the two compare like with like.
     0 when there is no max, or no rate to convert it (then nothing is compared). */
  function snipeMax(deal) {
    const raw = snipeMaxRaw(deal);
    if (!(raw.amount > 0)) return 0;
    const conv = fxConvert(raw.amount, raw.cur, curCode(deal && deal.currency) || raw.cur);
    return conv === null ? 0 : conv;
  }
  /* The max price for display: the user's own number in the snipe's currency. */
  function snipeMaxText(deal) {
    const raw = snipeMaxRaw(deal);
    return raw.amount > 0 ? money(raw.amount, raw.cur) : '–';
  }
  /* Under a converted figure in the deal pane: the amount as listed, exactly. */
  function origLine(amount, cur, signed) {
    if (!isConverted(cur) || !Number.isFinite(num(amount, NaN))) return '';
    return `<small class="figs__orig" title="As listed, exactly">${esc(formatMoney(amount, cur, { signed }))}</small>`;
  }
  /* The eBay site the comps came from: the user's Settings choice, else the listing's country. */
  function ebaySiteName(deal) {
    const fx = fxInfo();
    const chosen = String((state.ai && state.ai.prefs && state.ai.prefs.ebay_marketplace) || '');
    const list = (fx && fx.ebay_marketplaces) || [];
    const cur = curCode(deal && deal.ebay_currency);
    if (deal && deal.ebay_host) return String(deal.ebay_host).replace(/^www\./, '');
    if (String(deal && deal.comp_source || '') === 'vinted_median') return '';
    const picked = list.find((x) => x.host === chosen);
    const m = picked && (!cur || picked.currency === cur) ? picked : list.find((x) => x.currency === cur);
    return m ? m.host.replace(/^www\./, '') : '';
  }
  /* Profit maths is a paid feature: only computed and shown when the plan allows it. */
  function dealProfit(deal) {
    if (!plan().paid) return null;
    const wl = snipeFor(deal);
    const cur = curCode(deal.currency) || currency();
    const ask = num(deal.estimated_total, 0) || num(deal.price, 0);
    /* Every number in the listing's currency: the eBay median is in the eBay site's currency and
       the snipe's target in the snipe's, so both are converted first (no rate: not used). */
    const ebayCur = curCode(deal.ebay_currency) || cur;
    const inCur = (v, from) => { const c = fxConvert(v, from, cur); return c === null ? 0 : c; };
    const resale = inCur(num(deal.ebay_median_sold, 0), ebayCur) || num(deal.estimated_resale_price, 0)
      || inCur(num(wl && wl.target_resale_price, 0), curCode(wl && wl.currency) || cur);
    let net = deal.estimated_net_profit;
    /* Rows saved before currencies mixed an eBay median in one currency with a price in another:
       recompute those instead of trusting the stored number. */
    if (ebayCur !== cur && num(deal.ebay_median_sold, 0)) net = null;
    if (net === null || net === undefined || net === '') {
      if (!(resale > 0 && ask > 0)) return null;
      const fee = num(state.ai && state.ai.prefs && state.ai.prefs.resale_fee_pct, 13.25);
      net = resale * (1 - fee / 100) - ask;
    }
    net = num(net, NaN);
    if (!Number.isFinite(net)) return null;
    const roi = ask > 0 ? (net / ask) * 100 : null;
    return { net, roi, resale, ask };
  }

  /* The deal artifact: what opens in the pane (desktop) or sheet (phone). */
  function dealArtifactHtml(deal) {
    const wl = snipeFor(deal);
    const p = plan();
    const pv = photoCheck(deal);
    const profit = dealProfit(deal);
    const grade = dealGrade(deal);
    const status = String(deal.status || 'new');
    const rating = num(deal.seller_rating, 0);
    const flags = flagLabels(deal);
    const stageIdx = status === 'bought' ? 2 : pv || deal.stage2_status === 'approved' ? 1 : 0;
    const stages = ['Found', 'Graded', 'Bought', 'Listed', 'Sold'];
    const reason = deal.stage1_reason || '';
    return `
      <article class="at-deal" data-deal="${esc(deal.id)}">
        ${galleryHtml(deal, 'gal--hero', `data-act="lightbox" data-id="${esc(deal.id)}" role="button" tabindex="0" aria-label="Open the photo full size" title="Open full size"`)}
        ${worthHtml(deal, 'worth--lg')}
        <div class="stack gap-6">
          <h3 class="art-title">${esc(deal.title || 'Listing')}</h3>
          <div class="art-meta">${siteTag(deal.site)}${wl ? `<span>${esc(wl.name || wl.query)}</span>` : ''}<span>Found ${esc(timeAgo(deal.created_at))}</span>${status !== 'new' ? `<span class="tag">${esc(status.replace(/_/g, ' '))}</span>` : ''}</div>
        </div>
        ${p.paid ? `<ol class="stages" aria-label="Flip stages">${stages.map((s, i) => `<li class="${i < stageIdx ? 'is-done' : i === stageIdx ? 'is-now' : ''}">${s}</li>`).join('')}</ol>` : ''}
        ${p.paid && profit ? `
        <div class="figs">
          <div><span>Asking</span><b${moneyTitleAttr(deal.price, deal.currency)}>${esc(money(deal.price, deal.currency))}</b>${origLine(deal.price, deal.currency)}</div>
          <div><span>Resale</span><b>${esc(money(profit.resale, deal.currency))}</b>${origLine(profit.resale, deal.currency)}</div>
          <div><span>Est. profit</span><b class="at-profit ${profit.net < 0 ? 'at-profit--neg' : ''}">${esc(money(profit.net, deal.currency, { signed: true }))}</b>${origLine(profit.net, deal.currency, true)}</div>
          <div><span>ROI</span><b>${profit.roi !== null ? `${profit.roi.toFixed(1)}%` : '–'}</b></div>
        </div>` : `
        <div class="figs">
          <div><span>Asking</span><b${moneyTitleAttr(deal.price, deal.currency)}>${esc(money(deal.price, deal.currency))}</b>${origLine(deal.price, deal.currency)}</div>
          <div><span>With shipping</span><b>${deal.estimated_total ? esc(money(deal.estimated_total, deal.currency)) : '–'}</b>${deal.estimated_total ? origLine(deal.estimated_total, deal.currency) : ''}</div>
          <div><span>Your max</span><b>${esc(snipeMaxText(deal))}</b></div>
          <div><span>Seller</span><b>${rating > 0 ? `${rating.toFixed(1)} of 5` : '–'}</b></div>
        </div>`}
        <section class="art-sec">
          <div class="art-sec__title"><span class="grow">Photo check</span>${pv ? `<span class="at-grade" data-grade="${esc(String(pv.grade || grade).toUpperCase()[0])}">${esc(String(pv.grade || grade).toUpperCase()[0])}</span>` : ''}</div>
          ${pv
            ? `<p class="notes"><b>${esc(String(pv.verdict || 'review').replace(/^./, (c) => c.toUpperCase()))}.</b> ${esc(pv.condition_notes || '')} ${esc(pv.authenticity_notes || '')}</p>
               <button class="btn btn--sm" type="button" data-act="open-verify" data-id="${esc(deal.id)}" style="align-self:flex-start">Open the full photo check</button>`
            : !aiReady() && atlasOffered() && dealPhotos(deal).length
              ? `<div class="art-invite"><span class="art-invite__shot"><img src="${esc(dealPhotos(deal)[0])}" alt="" loading="lazy" referrerpolicy="no-referrer" /><i></i></span><div><span class="aitag">Built for flipping</span><p class="notes">See the grade and what Atlas AI spots in these photos, before you drive out.</p></div></div>
               <button class="btn btn--sm art-invite__btn" type="button" data-act="deal-verify" data-id="${esc(deal.id)}" style="align-self:flex-start">Check these photos with Atlas AI</button>`
              : '<p class="notes">Not checked yet.</p>'}
        </section>
        ${reason || flags.length ? `
        <section class="art-sec">
          <div class="art-sec__title">Worth knowing</div>
          ${flags.length ? `<p class="notes">${esc(flags.slice(0, 8).join('. '))}.</p>` : ''}
          ${reason ? `<p class="notes">${esc(String(reason).replace(/\b[a-z]+_[a-z_]+(?::\S+)?/g, (m) => flagWords(m) || '').replace(/\s{2,}/g, ' ').slice(0, 400))}</p>` : ''}
        </section>` : ''}
        <section class="art-sec">
          <div class="art-sec__title">Details</div>
          <dl class="kv">
            <dt>Marketplace</dt><dd>${esc(siteLabel(deal.site, true))}</dd>
            <dt>Snipe</dt><dd>${wl ? esc(wl.name || wl.query) : '–'}</dd>
            <dt>Max price</dt><dd>${esc(snipeMaxText(deal))}</dd>
            <dt>Currency</dt><dd>${esc(curCode(deal.currency) || currency())}${isConverted(deal.currency) ? `, shown in ${esc(displayCur())} (${esc(fxNote())})` : ''}</dd>
            <dt>Seller</dt><dd>${esc(deal.seller_name || '–')}${num(deal.seller_reviews, 0) ? `, ${esc(deal.seller_reviews)} reviews` : ''}</dd>
            <dt>Listing id</dt><dd class="mono">${esc(deal.item_id || '–')}</dd>
            <dt>Deal id</dt><dd class="mono">${esc(deal.id)}</dd>
          </dl>
        </section>
        ${p.comps ? `
        <section class="art-sec" data-paid>
          <div class="art-sec__title"><span class="grow">eBay sold comps</span>${num(deal.ebay_sold_count, 0) ? `<span class="t3">${esc(deal.ebay_sold_count)} sold</span>` : ''}</div>
          ${num(deal.ebay_median_sold, 0) ? `<p class="notes">Median sold ${esc(money(deal.ebay_median_sold, deal.ebay_currency || deal.currency))}${isConverted(deal.ebay_currency || deal.currency) ? ` (${esc(formatMoney(deal.ebay_median_sold, deal.ebay_currency || deal.currency))})` : ''}${deal.ebay_p25 ? `, most between ${esc(money(deal.ebay_p25, deal.ebay_currency || deal.currency))} and ${esc(money(deal.ebay_p75, deal.ebay_currency || deal.currency))}` : ''}${ebaySiteName(deal) ? ` on ${esc(ebaySiteName(deal))}` : ''}.</p>` : '<p class="notes">Not fetched yet.</p>'}
          <button class="btn btn--sm" type="button" data-act="ebay-comps" data-id="${esc(deal.id)}" style="align-self:flex-start">${num(deal.ebay_median_sold, 0) ? 'Refresh comps' : 'Get eBay comps'}</button>
        </section>` : ''}
      </article>`;
  }

  /* Every photo the API gives for a deal. Today the server stores one (photo_url);
     photo_urls / photos are read too so a gallery appears as soon as it sends more. */
  function dealPhotos(deal) {
    const out = [];
    const add = (u) => {
      const s = String(u || '').trim();
      if (/^https?:\/\//.test(s) && !out.includes(s)) out.push(s);
    };
    if (!deal) return out;
    add(deal.photo_url);
    let more = deal.photo_urls || deal.photos;
    if (typeof more === 'string') more = more.split(/[\s,]+/);
    if (Array.isArray(more)) more.forEach((p) => add(typeof p === 'string' ? p : p && (p.url || p.full_size_url || p.thumbnail)));
    return out.slice(0, 12);
  }
  /* A photo gallery: arrows, a counter and drag to swipe when there is more than one photo. */
  function galleryHtml(deal, cls, attrs = '') {
    const photos = dealPhotos(deal);
    const glyph = glyphFor(deal && deal.title);
    if (!photos.length) return `<div class="gal ${cls} gal--empty" data-glyph="${esc(glyph)}" data-i="0" ${attrs}>${glyphSvg(deal && deal.title)}</div>`;
    const many = photos.length > 1;
    return `<div class="gal ${cls}" data-glyph="${esc(glyph)}" data-photos="${esc(JSON.stringify(photos))}" data-i="0" ${attrs}>
      <img src="${esc(photos[0])}" alt="" loading="lazy" referrerpolicy="no-referrer" data-fallback="1" draggable="false" />
      ${many ? `<button class="gal-nav gal-nav--prev" type="button" data-gal="-1" aria-label="Previous photo">${icon('chev-l')}</button>
      <button class="gal-nav gal-nav--next" type="button" data-gal="1" aria-label="Next photo">${icon('chev-r')}</button>
      <span class="gal-count num">1/${photos.length}</span>` : ''}
    </div>`;
  }
  function galleryStep(gal, delta) {
    let photos = [];
    try { photos = JSON.parse(gal.dataset.photos || '[]'); } catch (err) { photos = []; }
    if (photos.length < 2) return;
    const i = (num(gal.dataset.i, 0) + delta + photos.length) % photos.length;
    gal.dataset.i = String(i);
    const img = gal.querySelector('img');
    if (img) img.src = photos[i];
    const count = gal.querySelector('.gal-count');
    if (count) count.textContent = `${i + 1}/${photos.length}`;
  }
  /* Arrows step the gallery without opening the deal (capture phase runs before the row handlers). */
  document.addEventListener('click', (event) => {
    const nav = event.target.closest && event.target.closest('.gal [data-gal]');
    if (!nav) return;
    event.preventDefault();
    event.stopPropagation();
    galleryStep(nav.closest('.gal'), num(nav.dataset.gal, 1));
  }, true);
  let galDrag = null;
  document.addEventListener('pointerdown', (event) => {
    const gal = event.target.closest && event.target.closest('.gal[data-photos]');
    if (gal && !event.target.closest('[data-gal]')) galDrag = { gal, x: event.clientX };
  });
  document.addEventListener('pointerup', (event) => {
    if (!galDrag) return;
    const dx = event.clientX - galDrag.x;
    const { gal } = galDrag;
    galDrag = null;
    if (Math.abs(dx) > 40) {
      galleryStep(gal, dx < 0 ? 1 : -1);
      const stop = (e) => { e.stopPropagation(); e.preventDefault(); };
      document.addEventListener('click', stop, { capture: true, once: true });
      setTimeout(() => document.removeEventListener('click', stop, true), 0);
    }
  });

  /* Every flag in plain words. Profit-maths flags only reach paid plans. */
  function flagLabels(deal) {
    const flags = Array.isArray(deal && deal.stage1_flags) ? deal.stage1_flags : [];
    const paid = plan().paid;
    const out = [];
    /* Deals saved before the scanner learned better can still carry "priced high" on a cheap
       listing: only say it when the price really is near or over the max. */
    const max = snipeMax(deal);
    const cheap = max > 0 && num(deal && deal.price, 0) > 0 && num(deal.price, 0) <= max * 0.9;
    flags.forEach((f) => {
      const code = String(typeof f === 'string' ? f : (f && (f.code || f.label)) || '').trim();
      if (!paid && PROFIT_FLAGS.has(code.toLowerCase())) return;
      if (cheap && code.toLowerCase() === 'new_seller_high_price') return;
      const words = flagWords(code);
      if (words && !out.includes(words)) out.push(words);
    });
    return out;
  }
  /* Why a deal is not worth it, in words, or '' when it is fine. */
  function skipReason(deal) {
    if (!deal) return '';
    const flags = (Array.isArray(deal.stage1_flags) ? deal.stage1_flags : []).map((f) => String(typeof f === 'string' ? f : (f && f.code) || '').trim().toLowerCase());
    const hard = flags.find((f) => SKIP_FLAG.test(f));
    if (hard) return flagWords(hard) || 'Not the real item';
    const pv = photoCheck(deal);
    if (pv && String(pv.verdict || '').toLowerCase() === 'skip') return 'Photo check says skip';
    const g = dealGrade(deal);
    if (g === 'D' || g === 'F') {
      const why = flags.map(flagWords).find(Boolean);
      return why ? `Grade ${g}, ${why.charAt(0).toLowerCase()}${why.slice(1)}` : `Grade ${g}`;
    }
    return '';
  }
  const isSkip = (deal) => Boolean(skipReason(deal));

  /* The usual asking price for a snipe: the median of its current listings that are not skips.
     Under 5 listings it is not known yet. Cached per render pass. */
  let usualCache = null;
  function usualPrice(watchlistId) {
    if (!usualCache) usualCache = new Map();
    const key = String(watchlistId || '');
    if (usualCache.has(key)) return usualCache.get(key);
    const rows = (state.allDeals || [])
      .filter((d) => String(d.watchlist_id || '') === key && key && d.status !== 'dismissed' && num(d.price, 0) > 0 && !isSkip(d));
    /* A snipe can span marketplaces in different currencies: work in its most common one. */
    const tally = {};
    rows.forEach((d) => { const c = curCode(d.currency) || currency(); tally[c] = (tally[c] || 0) + 1; });
    const cur = Object.keys(tally).sort((a, b) => tally[b] - tally[a])[0] || currency();
    const prices = rows
      .map((d) => fxConvert(d.price, curCode(d.currency) || cur, cur))
      .filter((v) => v !== null && v > 0)
      .sort((a, b) => a - b);
    const n = prices.length;
    const median = n ? (n % 2 ? prices[(n - 1) / 2] : (prices[n / 2 - 1] + prices[n / 2]) / 2) : 0;
    const out = { n, median: n >= 5 ? median : 0, cur };
    usualCache.set(key, out);
    return out;
  }
  /* How good the price is, as one level with one colour, always paired with words:
       great (green), good (soft green), fair (amber), poor (red), unknown (neutral).
     Paid plans with profit maths: the profit decides it (great $100+ and 20% under the eBay
     price, good $40+, thin below). The free app has no profit maths, so it compares the asking
     price with the snipe's max price (else the usual asking price for the snipe) and the grade:
       great  20% or more under, and grade A or B
       good   10% or more under, grade not D or F (or no grade yet)
       fair   at or under, but less than that
       poor   over your max, or a skip (bad grade, locked, not the real item)
       unknown  no max price and too few listings to know the usual price */
  const VERDICT_WORD = { great: 'Great deal', good: 'Good deal', fair: 'Fair price', thin: 'Thin profit', poor: 'Over your max', skip: 'Skip' };
  const VERDICT_SHORT = { great: 'Great', good: 'Good', fair: 'Fair', thin: 'Thin', poor: 'Over max', skip: 'Skip' };
  const VERDICT_RANK = { great: 4, good: 3, fair: 1, thin: 1, poor: 0, skip: -1 };
  const LEVEL_OF = { great: 'great', good: 'good', fair: 'fair', thin: 'fair', poor: 'poor', skip: 'poor' };
  const PQ_GREAT_PCT = 20;
  const PQ_GOOD_PCT = 10;

  function worthOf(deal) {
    /* Everything below is in the listing's own currency (the snipe's max and the usual price are
       converted to it first); money() then shows it in the user's chosen currency if they set one. */
    const cur = curCode(deal.currency) || currency();
    const price = num(deal.price, 0);
    const grade = knownGrade(deal);
    const pts = knownScore(deal);
    const skip = skipReason(deal);
    const base = { grade, pts };
    const finish = (w) => {
      const level = w.v ? LEVEL_OF[w.v] || 'unknown' : 'unknown';
      return { ...base, ...w, level, word: w.word || (w.v ? VERDICT_WORD[w.v] : 'Unrated'), short: w.v ? VERDICT_SHORT[w.v] : '' };
    };
    const profit = dealProfit(deal);
    if (profit) {
      const pct = profit.resale > 0 ? ((profit.resale - profit.ask) / profit.resale) * 100 : null;
      let v = profit.net >= 100 && (pct === null || pct >= 20) ? 'great' : profit.net >= 40 ? 'good' : 'thin';
      if (skip) v = 'skip';
      const common = fxConvert(profit.net, cur, currency());
      return finish({
        v, kind: 'profit', score: common === null ? profit.net : common,
        big: money(profit.net, cur, { signed: true }), money: profit.net >= 0, bigTitle: moneyTitle(profit.net, cur),
        why: skip || (num(deal.ebay_median_sold, 0) && pct !== null ? `${Math.round(pct)}% under eBay price` : 'est. profit'),
      });
    }
    /* Free: the big number is the asking price; the line under it says how it compares. */
    const versus = (ref, refWord) => {
      const save = Math.round((ref - price) * 100) / 100;
      const pct = (save / ref) * 100;
      let v = 'fair';
      if (save < 0) v = refWord === 'max' ? 'poor' : (pct <= -PQ_GOOD_PCT ? 'poor' : 'fair');
      else if (pct >= PQ_GREAT_PCT && (grade === 'A' || grade === 'B')) v = 'great';
      else if (pct >= PQ_GOOD_PCT && grade !== 'D' && grade !== 'F') v = 'good';
      if (skip) v = 'skip';
      const refTxt = refWord === 'max' ? `your max ${snipeMaxText(deal)}` : `the usual ${money(ref, cur)} for this search`;
      let why;
      let whyHtml;
      if (skip) why = skip;
      else if (save > 0) {
        why = `Saves ${money(save, cur)} vs ${refTxt}`;
        whyHtml = `Saves <b class="pq__save">${esc(money(save, cur))}</b> vs ${esc(refTxt)}`;
      } else if (save < 0) why = `${money(-save, cur)} over ${refTxt}`;
      else why = refWord === 'max' ? `Right at your max ${snipeMaxText(deal)}` : `Right at the usual price for this search`;
      return finish({
        v, kind: refWord, score: pct, big: money(price, cur), bigTitle: moneyTitle(price, cur), money: false, why, whyHtml,
        word: v === 'poor' && refWord !== 'max' ? 'Pricey' : undefined, save, ref,
      });
    };
    const max = snipeMax(deal);
    if (max > 0 && price > 0) return versus(max, 'max');
    const usual = usualPrice(deal.watchlist_id);
    const usualHere = usual.median ? fxConvert(usual.median, usual.cur, cur) : null;
    if (usualHere && price) return versus(usualHere, 'usual');
    const v = skip ? 'skip' : '';
    return finish({ v, kind: 'learning', score: grade === 'A' ? 0.5 : 0, big: money(price, cur), bigTitle: moneyTitle(price, cur), money: false, why: skip || 'New search, still learning prices', rank: skip ? -1 : grade === 'A' ? 2 : 0.5 });
  }
  /* The grade and score, as plain text (never a pill). */
  function pqGradeHtml(w) {
    if (!w.grade && (w.pts === null || w.pts === undefined)) return '<span class="pq__grade pq__grade--none">No score yet</span>';
    const label = `${w.grade ? `Grade ${w.grade}` : 'No grade yet'}${w.pts !== null && w.pts !== undefined ? `, score ${w.pts} out of 100` : ''}`;
    return `<span class="pq__grade" title="${esc(label)}" aria-label="${esc(label)}">${w.grade ? `<b data-grade="${esc(w.grade)}">${esc(w.grade)}</b>` : ''}${w.pts !== null && w.pts !== undefined ? `<span class="num">${esc(w.pts)}</span>` : ''}</span>`;
  }
  /* Is the price good? One chip with the level's colour and its word, the grade and score,
     the big number, and one plain line of why. */
  function pqHtml(w, cls = '') {
    return `<div class="pq ${cls}" data-q="${esc(w.level || 'unknown')}" data-v="${esc(w.v || 'learning')}">
      <div class="pq__top"><span class="pq__chip">${esc(w.word || 'Unrated')}</span>${pqGradeHtml(w)}</div>
      <b class="pq__big ${w.money && w.v !== 'skip' ? 'pq__big--money' : ''}"${w.bigTitle ? ` title="${esc(w.bigTitle)}"` : ''}>${esc(w.big)}</b>
      <span class="pq__why">${w.whyHtml || esc(w.why || '')}</span>
    </div>`;
  }
  function worthHtml(deal, cls = '') {
    return pqHtml(worthOf(deal), cls === 'worth--lg' ? 'pq--lg' : cls);
  }
  /* Best: verdict first, then how far under (or profit), then newest. Newest: as found. */
  function sortDeals(deals) {
    const scored = deals.map((d) => {
      const w = worthOf(d);
      const rank = w.rank !== undefined ? w.rank : VERDICT_RANK[w.v] ?? 0;
      return { d, rank, score: num(w.score, 0), t: num(d.created_at, 0) };
    });
    if (state.sort === 'newest') scored.sort((a, b) => b.t - a.t);
    else scored.sort((a, b) => (b.rank - a.rank) || (b.score - a.score) || (b.t - a.t));
    return scored.map((s) => s.d);
  }

  function canAutobuy(deal) {
    const status = String(deal.status || 'new');
    return plan().autobuy && String(deal.site || '').toLowerCase() === 'vinted' && status !== 'dismissed' && status !== 'bought';
  }
  function autobuyLabel(deal, mode) {
    if (mode === 'undo') return 'Undo';
    if (mode === 'sending') return 'Buying';
    /* A buy button always shows the listing's exact price, never a converted one. */
    return `Autobuy ${money(deal && deal.price, deal && deal.currency, { exact: true })}`;
  }
  function autobuyBtn(deal, cls = 'btn--sm') {
    const mode = autobuyTimers.has(deal.id) ? 'undo' : 'idle';
    return `<button class="btn ${cls} btn--primary btn--autobuy" type="button" data-act="deal-autobuy" data-id="${esc(deal.id)}" data-mode="${mode}" style="--undo-ms:${autobuyUndoMs()}ms" title="Buy now. You get a moment to undo.">${icon(mode === 'undo' ? 'undo' : 'cart', 14)}<span class="lbl">${esc(autobuyLabel(deal, mode))}</span></button>`;
  }
  function listingLink(deal, cls = 'iconbtn') {
    const url = /^https?:\/\//.test(String(deal.url || '')) ? deal.url : '';
    return url ? `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer" data-guard="open" title="Open the listing" aria-label="Open the listing"><i data-icon="ext"></i></a>` : '';
  }
  /* The big, obvious way to the listing: opens it on the marketplace in a new tab.
     The free app's main action on every deal; next to Autobuy on paid plans. */
  function openListingBtn(deal, opts = {}) {
    const url = /^https?:\/\//.test(String(deal && deal.url || '')) ? deal.url : '';
    const cls = `btn btn--open ${opts.primary ? 'btn--primary' : ''} ${opts.cls || ''}`;
    if (!url) return opts.fallback ? `<button class="${cls}" type="button" data-act="${opts.fallback}" data-id="${esc(deal.id)}" title="See the whole deal">${icon('tag', 14)}<span class="lbl">See deal</span></button>` : '';
    const where = siteLabel(deal.site);
    return `<a class="${cls}" href="${esc(url)}" target="_blank" rel="noopener noreferrer" data-guard="open" title="Open the listing on ${esc(where)} in a new tab">${icon('ext', 14)}<span class="lbl">Open listing</span></a>`;
  }

  /* Compact row: the worth line leads, then what and where. */
  function dealRow(deal, opts = {}) {
    const wl = snipeFor(deal);
    const pv = photoCheck(deal);
    const busy = state.busy.has(deal.id);
    const status = String(deal.status || 'new');
    const statusTag = status === 'new' ? '' : `<span>${esc(sentence(status))}</span>`;
    const w = worthOf(deal);
    const skip = w.v === 'skip';
    const buy = canAutobuy(deal);
    return `
      <article class="dealrow ${opts.fresh ? 'is-fresh' : ''} ${state.openDealId === deal.id ? 'is-open' : ''} ${status === 'dismissed' ? 'is-dismissed' : ''} ${skip ? 'is-skip' : ''}" data-act="deal-open" data-id="${esc(deal.id)}" data-grade="${dealGrade(deal)}" data-q="${esc(w.level)}" tabindex="0" aria-label="${esc(`${deal.title}. ${w.word}`)}">
        ${thumbHtml(deal, 'dealrow__thumb')}
        <div class="dealrow__main">
          <div class="dealrow__title">${esc(deal.title || 'Listing')}</div>
          <div class="dealrow__meta">
            ${siteTag(deal.site)}
            ${wl ? `<span class="clip">${esc(wl.name || wl.query)}</span>` : ''}
            <span>${esc(timeAgo(deal.created_at))}</span>
            ${pv ? '<span>Photos checked</span>' : ''}
            ${statusTag}
          </div>
        </div>
        <div class="dealrow__worth pq" data-q="${esc(w.level)}" data-v="${esc(w.v || 'learning')}">
          <div class="pq__top"><span class="pq__chip">${esc(w.word)}</span>${pqGradeHtml(w)}</div>
          <span class="pq__why">${w.kind === 'profit' ? `<b class="${w.money && !skip ? 'pq__save' : ''}">${esc(w.big)}</b> ${esc(w.why)}` : (w.whyHtml || esc(w.why))}</span>
        </div>
        <div class="dealrow__price"><b${moneyTitleAttr(deal.price, deal.currency)}>${esc(money(deal.price, deal.currency))}</b><span>asking</span></div>
        <div class="dealrow__acts">
          ${buy ? autobuyBtn(deal) : ''}
          ${openListingBtn(deal, { primary: !buy, cls: 'btn--sm' })}
          <button class="btn btn--sm btn--tool" type="button" data-act="deal-verify" data-id="${esc(deal.id)}" ${busy ? 'disabled' : ''} title="Check the photos with your AI model"><i data-icon="image" data-size="14"></i><span class="lbl">${busy ? 'Checking' : 'Verify photo'}</span></button>
          <button class="btn btn--sm btn--tool" type="button" data-act="deal-ask" data-id="${esc(deal.id)}" title="Ask Atlas about this deal"><i data-icon="spark" data-size="14"></i><span class="lbl">Ask</span></button>
          ${status !== 'dismissed' ? `<button class="iconbtn iconbtn--tool" type="button" data-act="deal-dismiss" data-id="${esc(deal.id)}" title="Dismiss" aria-label="Dismiss"><i data-icon="ban"></i></button>` : ''}
        </div>
      </article>`;
  }

  /* The big photo card: the photo, then is it worth it, then what it is. */
  function dealCard(deal, opts = {}) {
    const example = Boolean(opts.example);
    const wl = example ? null : snipeFor(deal);
    const pv = photoCheck(deal);
    const busy = state.busy.has(deal.id);
    const status = String(deal.status || 'new');
    const where = example ? deal._where : wl ? wl.name || wl.query : '';
    const w = example ? deal._worth : worthOf(deal);
    const skip = w.v === 'skip';
    const notes = example ? [] : flagLabels(deal).filter((f) => f !== w.why).slice(0, 2);
    const worth = pqHtml(w);
    const buy = !example && canAutobuy(deal);
    return `
      <article class="dealcard ${opts.fresh ? 'is-fresh' : ''} ${state.openDealId === deal.id ? 'is-open' : ''} ${status === 'dismissed' ? 'is-dismissed' : ''} ${example ? 'is-example' : ''} ${skip ? 'is-skip' : ''}" data-grade="${dealGrade(deal)}" data-q="${esc(w.level || 'unknown')}" ${example ? 'aria-label="Example deal"' : `data-act="deal-open" data-id="${esc(deal.id)}" tabindex="0" aria-label="${esc(`${deal.title}. ${w.word}`)}"`}>
        <div class="dealcard__media">
          ${galleryHtml(deal, 'gal--card')}
          <span class="dealcard__site">${siteTag(deal.site)}</span>
          ${example ? '<span class="dealcard__badge">Example</span>' : pv ? '<span class="dealcard__badge" title="Photos checked by your AI model">Photos checked</span>' : ''}
        </div>
        <div class="dealcard__body">
          ${worth}
          <h3 class="dealcard__title">${esc(deal.title || 'Listing')}</h3>
          <div class="dealcard__meta">${w.kind === 'profit' ? `<span>Asking <b class="num"${moneyTitleAttr(deal.price, deal.currency)}>${esc(money(deal.price, deal.currency))}</b></span>` : ''}${where ? `<span class="clip">${esc(where)}</span>` : ''}<span>${esc(example ? deal._ago : timeAgo(deal.created_at))}</span>${status !== 'new' ? `<span>${esc(sentence(status))}</span>` : ''}</div>
          ${notes.length ? `<div class="dealcard__note">${esc(notes.join(', '))}</div>` : ''}
        </div>
        ${example ? '' : `<div class="dealcard__acts">
          <div class="dealcard__main ${buy ? 'has-buy' : ''}">
            ${buy ? autobuyBtn(deal, '') : ''}
            ${openListingBtn(deal, { primary: !buy, fallback: 'deal-open' })}
          </div>
          <div class="dealcard__tools">
            <button class="btn btn--sm btn--tool" type="button" data-act="deal-verify" data-id="${esc(deal.id)}" ${busy ? 'disabled' : ''} title="Check the photos with your AI model"><i data-icon="image" data-size="14"></i><span class="lbl">${busy ? 'Checking' : 'Verify photo'}</span></button>
            <button class="btn btn--sm btn--tool" type="button" data-act="deal-ask" data-id="${esc(deal.id)}" title="Ask Atlas about this deal"><i data-icon="spark" data-size="14"></i><span class="lbl">Ask</span></button>
            <span class="grow"></span>
            ${status !== 'dismissed' ? `<button class="iconbtn iconbtn--tool" type="button" data-act="deal-dismiss" data-id="${esc(deal.id)}" title="Dismiss" aria-label="Dismiss"><i data-icon="ban"></i></button>` : ''}
          </div>
        </div>`}
      </article>`;
  }

  /* A site that blocked or failed its last scan: one quiet button in the feed bar to its log. */
  function renderSiteAlert() {
    const el = $('#deal-site-alert');
    if (!el) return;
    const shown = new Set(marketTabs());
    const bad = Object.values(state.siteHealth || {}).filter((h) => h && shown.has(h.site) && (h.status === 'blocked' || h.status === 'error')
      && (!state.siteFilter || state.siteFilter === h.site));
    if (!bad.length) {
      el.hidden = true;
      el.innerHTML = '';
      return;
    }
    const h = bad[0];
    const more = bad.length > 1 ? ` and ${bad.length - 1} more` : '';
    const word = h.status === 'blocked' ? 'blocked' : 'failing';
    const key = `${h.site}:${h.status}:${bad.length}`;
    if (el.dataset.key === key && !el.hidden) return;
    el.dataset.key = key;
    el.hidden = false;
    el.innerHTML = `<button class="btn btn--sm btn--warn" type="button" data-act="open-logs" data-site="${esc(bad.length > 1 ? '' : h.site)}" title="${esc(h.last_error || '')}">${icon('logs', 14)}<span>${esc(siteLabel(h.site))} ${word}${esc(more)}, see logs</span></button>`;
  }
  document.addEventListener('atlas:site-health', (e) => {
    state.siteHealth = (e.detail && e.detail.health) || {};
    renderSiteAlert();
  });

  /* ---------------------------------------------------------- marketplace tabs */
  function marketTabs() {
    const allowed = siteOptions().map((s) => s.id);
    const prefs = (state.ai && state.ai.prefs && state.ai.prefs.enabled_sites) || [];
    const used = new Set([
      ...(Array.isArray(prefs) ? prefs : []),
      ...state.watchlists.flatMap((w) => watchlistSites(w)),
      ...state.allDeals.map((d) => String(d.site || '').toLowerCase()),
    ]);
    const ids = allowed.filter((id) => used.has(id));
    return ids.length ? ids : allowed;
  }
  function newCountFor(site) {
    return state.allDeals.filter((d) => (d.status || 'new') === 'new'
      && (!site || String(d.site || '').toLowerCase() === site)
      && (!state.feed || d.watchlist_id === state.feed)).length;
  }
  function renderDealTabs() {
    const host = $('#deal-site-filter');
    if (!host) return;
    const ids = marketTabs();
    if (state.siteFilter && !ids.includes(state.siteFilter)) state.siteFilter = '';
    const tabs = [{ id: '', label: 'All' }, ...ids.map((id) => ({ id, label: siteLabel(id) }))];
    host.innerHTML = tabs.map((t, i) => {
      const n = newCountFor(t.id);
      return `<button class="mtab" role="tab" type="button" data-site-tab="${esc(t.id)}" aria-selected="${state.siteFilter === t.id}" title="${esc(t.id ? siteLabel(t.id, true) : 'Every marketplace')}${i < 9 ? ` (key ${i + 1})` : ''}">
        ${t.id ? siteIcon(t.id) : ''}<span>${esc(t.label)}</span>${n ? `<span class="mtab__n num" aria-label="${n} new">${n}</span>` : ''}
      </button>`;
    }).join('');
  }
  function setSiteFilter(id) {
    state.siteFilter = id || '';
    lsSet('atlas_deals_site', state.siteFilter);
    renderDeals();
    const active = $(`#deal-site-filter [data-site-tab="${CSS.escape(state.siteFilter)}"]`);
    if (active) active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  function setDealView(view) {
    state.view = view === 'compact' ? 'compact' : 'cards';
    lsSet('atlas_deals_view', state.view);
    renderDeals();
  }
  function setDealSort(sort) {
    state.sort = sort === 'newest' ? 'newest' : 'best';
    lsSet('atlas_deals_sort', state.sort);
    renderDeals();
  }

  function renderDealFilters() {
    $$('#deal-filters .chip').forEach((c) => c.setAttribute('aria-pressed', String(c.dataset.filter === state.filter)));
    $$('#deal-view-toggle button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.view === state.view)));
    $$('#deal-sort button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.sort === state.sort)));
    const gradeSel = $('#deal-grade-filter');
    if (gradeSel) gradeSel.value = state.gradeFilter;
    const chip = $('#deal-feed-chip');
    const wl = state.watchlists.find((w) => w.id === state.feed);
    if (chip) {
      if (wl) {
        chip.hidden = false;
        chip.innerHTML = `<span>${esc(wl.name || wl.query)}</span><button class="iconbtn iconbtn--sm" type="button" data-act="feed-clear" aria-label="Show every snipe"><i data-icon="x" data-size="14"></i></button>`;
        hydrateIcons(chip);
      } else {
        chip.hidden = true;
        chip.innerHTML = '';
      }
    }
  }
  function renderFeedBar() {
    const paused = state.feedPaused;
    const text = $('#deal-live-text');
    renderSiteAlert();
    const held = feedHold.ids.size;
    if (text) text.textContent = paused ? (held ? `Paused. ${held} new deal${held === 1 ? '' : 's'} waiting` : 'Paused. New deals wait for you') : state.live ? 'Live, updating' : 'Connecting';
    const btn = $('#deal-pause');
    if (btn) {
      btn.setAttribute('aria-pressed', String(paused));
      btn.innerHTML = `${icon(paused ? 'play' : 'pause', 14)}<span>${paused ? 'Resume' : 'Pause'}</span>`;
      btn.title = paused ? 'Show new deals as they arrive' : 'Stop new deals from appearing until you resume';
    }
  }

  function snipeWatchRow(w) {
    const sites = watchlistSites(w).map((s) => siteLabel(s)).join(', ');
    return `<button class="watchrow" type="button" data-act="art-snipe" data-id="${esc(w.id)}">
      <span class="watchrow__t">${esc(w.name || w.query)}</span>
      <span class="watchrow__m">Under ${esc(money(w.max_price, w.currency))} on ${esc(sites)}${w.last_polled_at ? `, scanned ${esc(timeAgo(w.last_polled_at))}` : ''}</span>
    </button>`;
  }

  function renderDeals() {
    const list = $('#deals-list');
    if (!list) return;
    usualCache = null;
    renderDealTabs();
    renderDealFilters();
    renderFeedBar();
    const summary = $('#deals-summary');
    let deals = (state.deals || []).filter((d) => !feedHold.ids.has(d.id));
    if (state.siteFilter) deals = deals.filter((d) => String(d.site || '').toLowerCase() === state.siteFilter);
    if (state.filter === 'all') deals = deals.filter((d) => d.status !== 'dismissed');

    const front = !state.watchlists.length && !state.allDeals.length;
    document.body.classList.toggle('is-front', front);
    feedHold.later.clear();
    if (front) {
      summary.textContent = '';
      list.className = 'frontdoor';
      list.innerHTML = frontDoorHtml('deals');
      hydrateIcons(list);
      renderPresetsInto($('#deals-presets'));
      return;
    }
    const live = state.watchlists.filter((w) => w.enabled);
    const wl = state.watchlists.find((w) => w.id === state.feed);
    summary.textContent = `${deals.length} deal${deals.length === 1 ? '' : 's'}${state.siteFilter ? ` on ${siteLabel(state.siteFilter, true)}` : ''}${wl ? ` from ${wl.name || wl.query}` : ''}`;
    if (!deals.length) {
      const filtered = state.filter !== 'all' || state.gradeFilter || state.siteFilter;
      const watching = (wl ? [wl] : live).slice(0, 4);
      list.className = 'list';
      list.innerHTML = `
        <div class="empty sky sky--soft">
          <div class="empty__title">${filtered
            ? `Nothing ${state.siteFilter ? `on ${esc(siteLabel(state.siteFilter, true))} ` : ''}matches yet.`
            : live.length ? `${wl ? esc(wl.name || wl.query) : `Your ${live.length} snipe${live.length === 1 ? ' is' : 's are'}`} scanning. Deals land here the moment they are listed.` : 'Every snipe is paused. Resume one to start finding deals.'}</div>
          ${filtered ? '<button class="btn btn--primary" type="button" data-act="filters-clear">Show everything</button>'
            : live.length ? '<button class="btn btn--primary" type="button" data-act="scan-all"><i data-icon="repeat"></i>Scan now</button>'
              : '<button class="btn btn--primary" type="button" data-act="goto" data-tab="watchlists">Open Watchlists</button>'}
          ${!filtered && watching.length ? `<div class="watchlist">${watching.map(snipeWatchRow).join('')}</div>` : ''}
        </div>`;
      hydrateIcons(list);
      return;
    }
    const sorted = sortDeals(deals);
    const good = sorted.filter((d) => !isSkip(d));
    const skips = sorted.filter((d) => isSkip(d));
    const cards = state.view === 'cards';
    const one = (d) => (cards ? dealCard : dealRow)(d);
    list.className = cards ? 'dealgrid' : 'list';
    list.innerHTML = good.map(one).join('') + foldHtml(skips.length) + (state.showSkips ? skips.map(one).join('') : '');
    hydrateIcons(list);
  }
  function foldHtml(n) {
    return n
      ? `<button class="foldrow" type="button" data-act="skips-toggle" aria-expanded="${state.showSkips}"><b class="num">${n}</b> not worth it. ${state.showSkips ? 'Hide' : 'Show'}</button>`
      : '';
  }

  /* What a found deal looks like, shown before the first snipe (clearly marked as examples). */
  const EXAMPLE_DEALS = [
    { id: 'example-1', title: 'iPhone 15 Pro 128GB Natural Titanium, unlocked', site: 'offerup', price: 440, currency: 'USD', stage1_grade: 'A', stage1_score: 94, _where: 'Phoenix, AZ', _ago: '3m ago', _profit: 122, _usual: 520 },
    { id: 'example-2', title: 'PS5 Slim Digital 1TB with 2 controllers', site: 'facebook', price: 220, currency: 'USD', stage1_grade: 'B', stage1_score: 88, _where: 'Mesa, AZ', _ago: '12m ago', _profit: 92, _usual: 260 },
    { id: 'example-3', title: 'MacBook Air M2 13" 8GB 256GB, 22 cycles', site: 'craigslist', price: 480, currency: 'USD', stage1_grade: 'A', stage1_score: 92, _where: 'Tempe, AZ', _ago: '24m ago', _profit: 132, _usual: 610 },
    { id: 'example-4', title: 'Nintendo Switch OLED White, boxed', site: 'mercari', price: 150, currency: 'USD', stage1_grade: 'C', stage1_score: 76, _where: 'Ships nationwide', _ago: '38m ago', _profit: 28, _usual: 160 },
  ];
  /* Examples use the same levels and words as real deals; _usual stands in for "your max". */
  function exampleWorth(d) {
    const base = { grade: d.stage1_grade, pts: d.stage1_score };
    const done = (w) => ({ ...base, ...w, level: LEVEL_OF[w.v], word: VERDICT_WORD[w.v], short: VERDICT_SHORT[w.v] });
    if (plan().paid) {
      const v = d._profit >= 100 ? 'great' : d._profit >= 40 ? 'good' : 'thin';
      return done({ v, kind: 'profit', big: `+${money(d._profit, d.currency)}`, money: true, why: 'est. profit' });
    }
    const save = d._usual - d.price;
    const pct = (save / d._usual) * 100;
    const v = pct >= PQ_GREAT_PCT && (d.stage1_grade === 'A' || d.stage1_grade === 'B') ? 'great' : pct >= PQ_GOOD_PCT ? 'good' : 'fair';
    return done({
      v, kind: 'max', big: money(d.price, d.currency), money: false,
      why: `Saves ${money(save, d.currency)} vs your max ${money(d._usual, d.currency)}`,
      whyHtml: `Saves <b class="pq__save">${esc(money(save, d.currency))}</b> vs your max ${esc(money(d._usual, d.currency))}`,
    });
  }

  /* The front door: one sentence in, a filled-in snipe form out. */
  function frontDoorHtml(where) {
    const sites = siteOptions();
    const ex = (sites.find((s) => s.id === 'offerup') || sites[0] || { label: 'Facebook' }).label;
    return `
      <div class="hero">
        <div class="hero__top sky sky--soft"><div class="hero__inner">
          <h2>Tell Atlas what to snipe</h2>
          <p>Atlas watches ${esc(sites.map((s) => siteLabel(s.id)).join(', '))} for you and shows every match the moment it is listed.</p>
          <form class="composer onsky" data-form="snipe-prompt" autocomplete="off">
            <label class="sr-only" for="${where}-prompt">Describe what to snipe</label>
            <textarea id="${where}-prompt" rows="2" placeholder="iPhone 15 Pro under ${esc(exMoney(480))} in Phoenix on ${esc(ex)}, skip cracked or locked"></textarea>
            <div class="composer__bar">
              <button class="chip" type="button" data-act="prompt-example" data-text="iPhone 15 Pro 128GB under ${esc(exMoney(480))} in Phoenix on ${esc(ex)}, skip cracked or locked">iPhone 15 Pro</button>
              <button class="chip" type="button" data-act="prompt-example" data-text="MacBook Air M2 under ${esc(exMoney(450))} on ${esc(sites.map((s) => siteLabel(s.id)).slice(0, 2).join(' and '))}, skip mdm or locked">MacBook Air M2</button>
              <button class="chip hide-narrow" type="button" data-act="prompt-example" data-text="PS5 Slim disc under ${esc(exMoney(260))} on ${esc(siteLabel((sites[0] || {}).id || 'facebook'))}, skip digital">PS5 Slim</button>
              <span class="grow"></span>
              <button class="send" type="submit" aria-label="Fill in the snipe form"><i data-icon="up"></i></button>
            </div>
          </form>
          ${aiReady() ? '' : `<div class="aisetup"><p class="sm t2">Snipes work without AI. ${atlasOffered() ? 'Atlas AI checks the photos for damage and fakes before you drive out: one avoided bad pickup pays for a pack.' : 'Add an AI key to check photos and ask Atlas questions.'}</p><div class="rowx wrap">${atlasCtaHtml()}</div></div>`}
        </div></div>
        <section class="hero__examples" aria-label="Examples of found deals">
          <div class="hero__sechead"><h3>What a found deal looks like</h3><span class="t3 sm">Examples, not real listings</span></div>
          <div class="dealgrid dealgrid--examples">${EXAMPLE_DEALS.map((d) => dealCard({ ...d, _worth: exampleWorth(d) }, { example: true })).join('')}</div>
        </section>
        <section class="hero__presets">
          <div class="hero__sechead"><h3>Or start from a preset</h3></div>
          <div id="${where}-presets" class="list list--boxed"></div>
        </section>
      </div>`;
  }

  /* Parse one sentence into a snipe draft. Plain pattern matching, no AI: the
     user always checks the filled-in form before saving. */
  function parseSnipe(text) {
    let s = ` ${String(text || '').trim()} `;
    const draft = {};
    const take = (re, fn) => {
      const m = s.match(re);
      if (m) {
        fn(m);
        s = s.replace(m[0], ' ');
      }
    };
    /* "under £40", "max 120 zł", "below 60 eur": the symbol or code says the max price's currency. */
    const CUR_WORD = { '$': '', '£': 'GBP', '€': 'EUR', 'zł': 'PLN', zl: 'PLN', 'kr': '', 'ca$': 'CAD', 'c$': 'CAD', 'a$': 'AUD', 'us$': 'USD' };
    const curOf = (sym) => {
      const k = String(sym || '').trim().toLowerCase();
      if (!k) return '';
      if (k in CUR_WORD) return CUR_WORD[k] || (k === '$' ? (['USD', 'CAD', 'AUD'].includes(currency()) ? currency() : 'USD') : '');
      return curCode(k);
    };
    take(/\b(?:under|below|less than|max(?:imum)?|up to|at most|for|<)\s*(us\$|ca\$|c\$|a\$|\$|£|€|chf\s?)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?\s*(zł|zl|eur|gbp|usd|cad|aud|pln|sek|dkk|czk|chf|kr)?(?![a-z0-9])/i, (m) => {
      draft.max_price = num(m[2].replace(/,/g, ''), 0) * (m[3] ? 1000 : 1);
      const cur = curOf(m[1]) || curOf(m[4]);
      if (cur) draft.currency = cur;
    });
    if (!draft.max_price) take(/(us\$|ca\$|c\$|a\$|\$|£|€)\s*(\d[\d,]*(?:\.\d+)?)\s*(k)?/i, (m) => {
      draft.max_price = num(m[2].replace(/,/g, ''), 0) * (m[3] ? 1000 : 1);
      const cur = curOf(m[1]);
      if (cur) draft.currency = cur;
    });
    take(/\bevery\s+(\d+)\s*(s|sec|secs|seconds|m|min|mins|minutes)\b/i, (m) => {
      draft.poll_interval_sec = num(m[1], 60) * (/^m/i.test(m[2]) ? 60 : 1);
    });
    if (!draft.poll_interval_sec && /\b(hot|asap|fast)\b/i.test(s)) draft.poll_interval_sec = 30;
    take(/\b(?:skip|exclude|excluding|avoid|without|no)\s+([a-z0-9 ,'/-]+?)(?=\s+(?:on|in|near|under|below|every|for)\b|[.;]|\s*$)/i, (m) => {
      draft.exclude_keywords = m[1].split(/,|\bor\b|\band\b|\//i).map((w) => w.trim().toLowerCase()).filter(Boolean).slice(0, 12);
    });
    const sites = [];
    const SITE_WORDS = [
      ['facebook', /\b(facebook|fb marketplace|fb|marketplace)\b/i], ['offerup', /\boffer ?up\b/i], ['craigslist', /\b(craigslist|cl)\b/i],
      ['mercari', /\bmercari\b/i], ['vinted', /\bvinted\b/i], ['wallapop', /\bwallapop\b/i], ['kijiji', /\bkijiji\b/i], ['marktplaats', /\bmarktplaats\b/i],
      ['kleinanzeigen', /\bkleinanzeigen\b/i], ['leboncoin', /\bleboncoin\b/i], ['olx', /\bolx\b/i],
    ];
    const allowed = siteOptions().map((o) => o.id);
    SITE_WORDS.forEach(([id, re]) => {
      if (re.test(s)) {
        s = s.replace(re, ' ');
        if (allowed.includes(id)) sites.push(id);
      }
    });
    if (sites.length) draft.sites = sites;
    take(/\b(?:in|near|around)\s+([a-z][a-z .'-]{1,40}?)(?=\s+(?:on|under|below|for|with|skip|every|and)\b|[,.;]|\s*$)/i, (m) => {
      draft.location = m[1].trim().replace(/\s+/g, ' ');
    });
    take(/\bgrade\s+([abcd])\b/i, (m) => { draft.min_grade = m[1].toUpperCase(); });
    let q = s
      .replace(/\b(please|snipe|find me|find|look for|looking for|hunt for|hunt|watch for|alert me (?:about|to|when)|i want|get me|a|an|any|some|used)\b/gi, ' ')
      .replace(/\b(on|and|or|with|the)\s*$/i, ' ')
      .replace(/[,.;:!?]+/g, ' ')
      .replace(/\s+(on|and|or)\s*$/i, ' ')
      .replace(/\s{2,}/g, ' ')
      .trim()
      .toLowerCase();
    q = q.replace(/^(on|and|or)\s+/i, '').replace(/\s+(on|and|or)$/i, '');
    if (q) draft.query = q.slice(0, 120);
    return draft;
  }

  /* --------------------------------------------------------- deal actions */
  function markBusy(id, on) {
    if (on) state.busy.add(id);
    else state.busy.delete(id);
    patchDeal(id);
  }
  async function dismissDeal(id) {
    try {
      const res = await api(`/api/deals/${encodeURIComponent(id)}/dismiss`, { method: 'POST', body: {} });
      const fresh = res.deal || { id, status: 'dismissed' };
      mergeDeal(fresh);
      if (state.filter === 'new') state.deals = state.deals.filter((d) => d.id !== id);
      renderDeals();
      renderCounts();
      renderSub();
      toast('Deal dismissed', 'good');
    } catch (err) {
      /* toasted */
    }
  }
  async function dealAction(act, id) {
    const deal = dealById(id);
    if (!deal) return;
    if (act === 'deal-dismiss') return dismissDeal(id);
    if (act === 'ebay-comps') {
      if (!plan().comps) return openUpgrade();
      markBusy(id, true);
      try {
        const res = await api(`/api/deals/${encodeURIComponent(id)}/ebay-comps`, { method: 'POST', body: {} });
        markBusy(id, false);
        if (res.deal) mergeDeal(res.deal);
        emit('atlas:comps', { deal: dealById(id), comps: res.comps || {} });
      } catch (err) {
        markBusy(id, false);
      }
      return;
    }
    if (act === 'deal-hold' || act === 'deal-buy') {
      if (!plan().autobuy) return openUpgrade();
      const account = pickAccountFor(deal);
      if (!account) {
        toast('Connect a Vinted account first', 'bad');
        setTab('accounts');
        return;
      }
      const dry = state.me ? state.me.dry_run_global !== false : true;
      const isBuy = act === 'deal-buy';
      openModal({
        title: isBuy ? 'Buy this deal' : 'Hold this deal for 12 minutes',
        size: 'sm',
        body: `
          <dl class="kvlist">
            <dt>Item</dt><dd class="clip">${esc(deal.title)}</dd>
            <dt>Price</dt><dd>${esc(money(deal.price, deal.currency, { exact: true }))}</dd>
            <dt>Account</dt><dd>${esc(account.label)}</dd>
            <dt>Mode</dt><dd class="${dry ? '' : 'warn'}">${dry ? 'Dry run, nothing is spent' : 'Live, real money'}</dd>
          </dl>
          ${isBuy ? `<label class="field"><span class="label">Most you will pay</span><input id="confirm-max-price" class="input num" type="number" step="0.01" min="0" value="${esc((num(deal.price, 0) * 1.02).toFixed(2))}" /></label>` : ''}
          <p class="callout ${dry ? '' : 'callout--warn'}">${dry ? 'Dry run walks through the whole checkout without paying.' : `This spends real money on ${esc(account.domain)}. Your account caps are still enforced by the server.`}</p>`,
        foot: `<button class="btn" type="button" data-close="1">Cancel</button>
               <button class="btn btn--primary" type="button" data-act="confirm-deal" data-id="${esc(id)}" data-kind="${isBuy ? 'buy' : 'hold'}">${isBuy ? `Buy at ${esc(money(deal.price, deal.currency, { exact: true }))}` : 'Hold it'}</button>`,
      });
    }
  }
  function setAutobuyButtons(id, mode) {
    $$(`[data-act="deal-autobuy"][data-id="${CSS.escape(id)}"]`).forEach((b) => {
      b.dataset.mode = mode;
      b.style.setProperty('--undo-ms', `${autobuyUndoMs()}ms`);
      b.disabled = mode === 'sending';
      b.innerHTML = `${icon(mode === 'undo' ? 'undo' : 'cart', 14)}<span class="lbl">${esc(autobuyLabel(dealById(id), mode))}</span>`;
      b.title = mode === 'undo' ? 'Undo this buy' : 'Buy now. You get a moment to undo.';
    });
  }
  async function autobuy(id) {
    if (!plan().autobuy) return openUpgrade();
    if (autobuyTimers.has(id)) {
      clearTimeout(autobuyTimers.get(id));
      autobuyTimers.delete(id);
      setAutobuyButtons(id, 'idle');
      hideUndoBar(id);
      toast('Autobuy undone. Nothing was bought.', 'good');
      return;
    }
    const deal = dealById(id);
    if (!deal) return;
    const account = pickAccountFor(deal);
    if (!account) {
      toast('Connect a Vinted account first', 'bad');
      setTab('accounts');
      return;
    }
    const fire = async () => {
      autobuyTimers.delete(id);
      hideUndoBar(id);
      setAutobuyButtons(id, 'sending');
      try {
        const res = await api(`/api/deals/${encodeURIComponent(id)}/buy`, { method: 'POST', body: { account_id: account.id } });
        const r = res.result && typeof res.result === 'object' ? res.result : {};
        if (r.ok === false) toast(`Autobuy did not go through: ${cleanError(String(r.error || r.stage || 'no answer').replace(/_/g, ' '))}.${res.dry_run ? ' (Dry run)' : ''}`, 'bad');
        else toast(res.dry_run ? 'Autobuy ran in dry run. Nothing was spent.' : 'Autobuy sent', 'good');
        await Promise.all([loadDeals(), loadAllDeals()]);
        renderDeals();
        emit('atlas:deal', { deal: dealById(id) });
      } catch (err) {
        /* toasted */
      } finally {
        setAutobuyButtons(id, 'idle');
      }
    };
    const ms = autobuyUndoMs();
    if (!ms) {
      fire();
      return;
    }
    autobuyTimers.set(id, setTimeout(fire, ms));
    setAutobuyButtons(id, 'undo');
    showUndoBar(deal);
  }
  /* The undo names what is being bought, with its photo: "Buying <title>, $38. Undo". */
  function showUndoBar(deal) {
    let bar = $('#undo-bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'undo-bar';
      bar.className = 'undobar';
      bar.setAttribute('role', 'status');
      document.body.appendChild(bar);
    }
    bar.dataset.id = deal.id;
    bar.style.setProperty('--undo-ms', `${autobuyUndoMs()}ms`);
    bar.innerHTML = `${thumbHtml(deal, 'thumb--40')}<span class="undobar__text">Buying <b>${esc(deal.title || 'this listing')}</b>, ${esc(money(deal.price, deal.currency, { exact: true }))}.</span><button class="btn btn--sm btn--primary" type="button" data-act="deal-autobuy" data-id="${esc(deal.id)}" data-mode="undo">Undo</button><i class="undobar__drain" aria-hidden="true"></i>`;
    bar.hidden = false;
  }
  function hideUndoBar(id) {
    const bar = $('#undo-bar');
    if (bar && (!id || bar.dataset.id === id)) {
      bar.hidden = true;
      bar.innerHTML = '';
    }
  }
  async function confirmDeal(kind, id) {
    const deal = dealById(id);
    const account = deal ? pickAccountFor(deal) : null;
    const body = account ? { account_id: account.id } : {};
    if (kind === 'buy') {
      const input = $('#confirm-max-price');
      if (input && input.value) body.max_price = Number(input.value);
    }
    closeModal();
    if (!deal) return;
    markBusy(id, true);
    try {
      const res = await api(`/api/deals/${encodeURIComponent(id)}/${kind}`, { method: 'POST', body });
      const r = (res.result && typeof res.result === 'object' ? res.result : res.hold) || {};
      if (r && r.ok === false) toast(`The ${kind} did not go through: ${cleanError(String(r.error || r.stage || 'no answer').replace(/_/g, ' '))}.`, 'bad');
      else toast(kind === 'buy' ? (res.dry_run ? 'Dry run buy finished. Nothing was spent.' : 'Buy sent') : 'Hold placed', 'good');
      await Promise.all([loadDeals(), loadAllDeals()]);
    } catch (err) {
      /* toasted */
    }
    markBusy(id, false);
  }
  function pickAccountFor(deal) {
    const accts = state.accounts || [];
    if (!accts.length) return null;
    const wl = snipeFor(deal);
    if (wl && wl.account_id) {
      const match = accts.find((a) => a.id === wl.account_id);
      if (match) return match;
    }
    return accts.find((a) => a.status === 'active') || accts[0];
  }

  /* ----------------------------------------------------------- watchlists */
  async function loadWatchlists() {
    const data = await api('/api/watchlists', { silent: true });
    state.watchlists = data.watchlists || [];
    if (data.speed_plan) state.speedPlan = data.speed_plan;
    if (data.tier_limits) state.limits = { ...state.limits, ...data.tier_limits };
    if (Array.isArray(data.accounts) && !state.accounts.length) state.accounts = data.accounts;
  }
  function watchlistSites(item) {
    let raw = item && item.sites;
    if (typeof raw === 'string') raw = raw.split(',');
    if (!Array.isArray(raw)) raw = item && item.site ? [item.site] : [];
    const clean = raw.map((s) => String(s || '').trim().toLowerCase()).filter((s) => SITE_IDS.includes(s));
    return clean.length ? [...new Set(clean)] : ['vinted'];
  }
  function effectivePoll(wl) {
    const per = (state.speedPlan && state.speedPlan.per_watchlist_sec) || {};
    return wl.enabled && per[wl.id] !== undefined ? num(per[wl.id], wl.poll_interval_sec) : num(wl.poll_interval_sec, 60);
  }
  /* Is the automatic photo check on for this snipe? 'inherit' follows the Settings switch. */
  function snipeAutoCheckOn(wl) {
    const v = String((wl && wl.auto_photo_check) || 'inherit');
    if (v === 'on') return true;
    if (v === 'off') return false;
    return Boolean(state.ai && state.ai.prefs && state.ai.prefs.auto_photo_check);
  }
  /* "every 1 min" or "every 30s to 5 min": how often the live snipes really scan right now. */
  function liveSpeedText() {
    const live = state.watchlists.filter((w) => w.enabled);
    if (!live.length) return '';
    const secs = live.map(effectivePoll);
    const lo = Math.min(...secs);
    const hi = Math.max(...secs);
    return lo === hi ? speedLabel(lo) : `${speedLabel(lo)} to ${speedLabel(hi).replace('every ', '')}`;
  }
  function snipeRow(wl) {
    const counts = state.allDeals.filter((d) => d.watchlist_id === wl.id && d.status !== 'dismissed').length;
    const name = wl.name || wl.query;
    const sites = watchlistSites(wl).map((s) => siteLabel(s));
    /* The max price exactly as typed, in the snipe's own currency (never converted). */
    const bits = [`Under ${money(wl.max_price, wl.currency, { exact: true })}`, sites.length > 1 ? `${sites.slice(0, -1).join(', ')} and ${sites[sites.length - 1]}` : sites[0]];
    if (wl.location) bits.push(wl.location);
    if (plan().paid && wl.target_resale_price) bits.push(`resells ${money(wl.target_resale_price, wl.currency, { exact: true })}`);
    const autoOn = snipeAutoCheckOn(wl);
    const open = state.openSnipeId === wl.id;
    const scanned = wl.last_polled_at ? `scanned ${timeAgo(wl.last_polled_at)}` : 'not scanned yet';
    return `
      <article class="itemrow itemrow--click itemrow--snipe ${open ? 'is-open' : ''}" data-act="wl-open" data-id="${esc(wl.id)}" tabindex="0" ${open ? 'aria-current="true"' : ''} aria-label="${esc(name)}">
        <span class="itemrow__icons" aria-hidden="true">${watchlistSites(wl).slice(0, 4).map((s) => siteIcon(s)).join('')}</span>
        <div class="itemrow__main">
          <div class="itemrow__title"><span>${esc(name)}</span>${wl.enabled ? '' : '<span class="tag">Paused</span>'}${plan().paid && wl.autobuy_enabled ? '<span class="tag">Autobuy</span>' : ''}</div>
          <div class="itemrow__meta">${esc(bits.join(', '))}</div>
          <div class="itemrow__meta itemrow__meta--2"><span>${wl.enabled ? esc(sentence(speedLabel(effectivePoll(wl)))) : 'Paused'}, ${esc(scanned)}</span><span class="itemrow__auto${autoOn ? ' is-on' : ''}">${icon('image', 14)}Photo checks ${autoOn ? 'on' : 'off'}</span></div>
        </div>
        <div class="itemrow__stats"><b class="num">${counts}</b><span>deal${counts === 1 ? '' : 's'}</span></div>
        <div class="itemrow__acts">
          <button class="switch" type="button" role="switch" aria-checked="${wl.enabled ? 'true' : 'false'}" data-act="wl-toggle" data-id="${esc(wl.id)}" data-enabled="${wl.enabled ? '1' : '0'}" title="${wl.enabled ? 'Pause this snipe' : 'Resume this snipe'}" aria-label="${wl.enabled ? 'Pause' : 'Resume'} ${esc(name)}"></button>
          <button class="btn rowbtn rowbtn--icon" type="button" data-act="wl-scan" data-id="${esc(wl.id)}" ${wl.enabled ? '' : 'disabled'} title="Scan now" aria-label="Scan ${esc(name)} now"><i data-icon="repeat" data-size="14"></i></button>
          <button class="btn rowbtn rowbtn--icon" type="button" data-act="wl-edit" data-id="${esc(wl.id)}" title="Edit" aria-label="Edit ${esc(name)}"><i data-icon="edit" data-size="14"></i></button>
          <button class="btn rowbtn rowbtn--icon" type="button" data-act="wl-delete" data-id="${esc(wl.id)}" title="Delete" aria-label="Delete ${esc(name)}"><i data-icon="trash" data-size="14"></i></button>
        </div>
      </article>`;
  }
  /* The box shows two lines; on a narrow box (a phone, or the editor open beside it) the long
     example would hide behind the example chips, so it gets the short one. */
  let promptObserver = null;
  function fitPromptPlaceholder() {
    const prompt = $('#snipe-prompt');
    if (!prompt) return;
    const w = prompt.clientWidth;
    const short = w > 0 ? w < 600 : window.innerWidth < 768;
    const text = short ? `Describe what to snipe, like iPhone 15 Pro under ${exMoney(480)}` : `Describe what to snipe in one sentence, for example: iPhone 15 Pro under ${exMoney(480)} in Phoenix on OfferUp, skip cracked or locked`;
    if (prompt.placeholder !== text) prompt.placeholder = text;
    if (!promptObserver && 'ResizeObserver' in window) {
      promptObserver = new ResizeObserver(() => fitPromptPlaceholder());
      promptObserver.observe(prompt);
    }
  }
  function renderWatchlists() {
    const list = $('#watchlists-list');
    if (!list) return;
    const p = plan();
    const sp = state.speedPlan || {};
    const limitEl = $('#watchlist-limit');
    const max = p.maxWatchlists;
    fitPromptPlaceholder();
    /* Say what is really happening: how often the live snipes scan (the plan's floor is in the form). */
    const parts = [`<span><b class="num">${state.watchlists.length}</b>${max && max < 1000 ? ` of ${max}` : ''} snipes</span>`];
    const speed = liveSpeedText();
    parts.push(`<span>${speed ? `Live snipes scan ${esc(speed)}` : 'Every snipe is paused'}</span>`);
    if (sp.throttled) parts.push('<span class="warn wrapok">Some run slower than set, to stay inside your plan\'s scan budget</span>');
    limitEl.innerHTML = state.watchlists.length ? parts.join('') : '';
    const presetsHost = $('#watchlists-presets');
    $('#view-watchlists').classList.toggle('is-empty', !state.watchlists.length);
    if (!state.watchlists.length) {
      list.innerHTML = `
        <div class="empty sky sky--soft" style="max-width:none">
          <div class="empty__title">No snipes yet. Describe one below, or add a preset.</div>
        </div>`;
      presetsHost.innerHTML = '<h3 class="listhead">Starter presets</h3><div id="watchlists-preset-list" class="list"></div>';
      renderPresetsInto($('#watchlists-preset-list'));
    } else {
      list.innerHTML = state.watchlists.map(snipeRow).join('');
      presetsHost.innerHTML = '';
    }
    hydrateIcons(list);
  }

  function domainLabel(domain) {
    return String(domain || '').replace('www.vinted.', 'vinted.').replace('www.', '');
  }
  function domainOptions(selected) {
    const domains = state.domains && state.domains.length ? state.domains : ['www.vinted.com', 'www.vinted.co.uk', 'www.vinted.fr', 'www.vinted.de', 'www.vinted.es', 'www.vinted.it', 'www.vinted.nl', 'www.vinted.pl'];
    return domains.map((d) => `<option value="${esc(d)}" ${d === selected ? 'selected' : ''}>${esc(domainLabel(d))}</option>`).join('');
  }
  function accountOptions(selected) {
    const opts = ['<option value="">No account, scan anonymously</option>'];
    (state.accounts || []).forEach((a) => {
      opts.push(`<option value="${esc(a.id)}" ${a.id === selected ? 'selected' : ''}>${esc(a.label)} (${esc(domainLabel(a.domain))})</option>`);
    });
    return opts.join('');
  }
  function pollOptions(current) {
    const min = plan().minPoll;
    const list = [...new Set([...POLL_PRESETS.filter((s) => s >= min), min, num(current, min)])].filter((s) => s >= min).sort((a, b) => a - b);
    return list.map((s) => `<option value="${s}" ${num(current, 0) === s ? 'selected' : ''}>${esc(speedLabel(s).replace('every ', 'Every '))}</option>`).join('');
  }
  function defaultSites() {
    const pref = (state.ai && state.ai.prefs && state.ai.prefs.enabled_sites) || [];
    const allowed = siteOptions().map((s) => s.id);
    const clean = (Array.isArray(pref) ? pref : []).filter((s) => allowed.includes(s));
    return clean.length ? clean : allowed.slice(0, 3);
  }
  function defaultPoll() {
    const pref = num(state.ai && state.ai.prefs && state.ai.prefs.default_poll_sec, 60);
    return Math.max(plan().minPoll, pref);
  }

  /* ------------------------------------------------------------ snipe editor */
  /* New and edit open in the right-hand pane beside the list (a pull-up sheet on phones), never
     as a centred modal. One editor at a time. Its unsaved state survives the pane switching to
     another artifact and back; closing or switching snipe asks before throwing changes away. */
  const editor = { open: false, id: '', nonce: 0, w: null, draft: null, initial: '', snapshot: null, forceDirty: false, focusDone: 0 };
  const VINTED_DOMAIN_CUR = { 'www.vinted.com': 'USD', 'www.vinted.co.uk': 'GBP', 'www.vinted.pl': 'PLN', 'www.vinted.cz': 'CZK', 'www.vinted.se': 'SEK', 'www.vinted.dk': 'DKK', 'www.vinted.ro': 'RON', 'www.vinted.hu': 'HUF' };
  const COUNTRY_VINTED = { US: 'www.vinted.com', GB: 'www.vinted.co.uk', DE: 'www.vinted.de', FR: 'www.vinted.fr', ES: 'www.vinted.es', IT: 'www.vinted.it', NL: 'www.vinted.nl', PL: 'www.vinted.pl', PT: 'www.vinted.pt' };
  function vintedDomains() {
    return state.domains && state.domains.length ? state.domains : ['www.vinted.com', 'www.vinted.co.uk', 'www.vinted.fr', 'www.vinted.de', 'www.vinted.es', 'www.vinted.it', 'www.vinted.nl', 'www.vinted.pl'];
  }
  /* The currency a Vinted site lists in (the euro sites share EUR). */
  function vintedDomainCur(domain) {
    const d = String(domain || '');
    return VINTED_DOMAIN_CUR[d] || (/^www\.vinted\./.test(d) ? 'EUR' : '');
  }
  /* A new snipe's Vinted site: the user's country's one when this build offers it. */
  function defaultVintedDomain() {
    const want = COUNTRY_VINTED[country().id];
    const list = vintedDomains();
    return want && list.includes(want) ? want : list.includes('www.vinted.com') ? 'www.vinted.com' : list[0];
  }

  /* The one marketplace picker for the whole app: equal tiles in a fixed grid, each a real
     checkbox (keyboard and screen readers treat it as one). Selected = filled tick box plus a
     soft fill, so it never relies on colour alone. */
  function siteTilesHtml(ids, picked, opts = {}) {
    const name = opts.name ? ` name="${esc(opts.name)}"` : '';
    return ids.map((id) => {
      const long = siteLabel(id, true);
      return `<label class="mtile" title="${esc(long)}"><input type="checkbox"${name} value="${esc(id)}" ${picked.includes(id) ? 'checked' : ''} aria-label="${esc(long)}" />${siteIcon(id, 20)}<span class="mtile__name">${esc(siteLabel(id))}</span><span class="mtile__box" aria-hidden="true">${icon('check', 14)}</span></label>`;
    }).join('');
  }

  function editorTitle() {
    const w = editor.w || {};
    return editor.id ? `Edit ${w.name || w.query || 'snipe'}` : 'New snipe';
  }
  function editorForm() {
    return $('#ax-pane-body #wl-form');
  }
  function editorShown() {
    const AUI = window.AtlasAgentUI;
    return Boolean(editor.open && AUI && AUI.isShowing && AUI.isShowing('edit'));
  }
  /* Everything the form holds, as plain values (for "unsaved changes" and to restore it). */
  function editorState(form) {
    const out = {};
    Array.from(form.elements).forEach((el) => {
      if (!el.name) return;
      if (el.type === 'checkbox') {
        out[el.name] = out[el.name] || [];
        if (el.checked) out[el.name].push(el.value);
      } else out[el.name] = el.value;
    });
    $$('[data-act="form-toggle"]', form).forEach((b) => { out[`toggle:${b.dataset.name}`] = b.getAttribute('aria-checked'); });
    return out;
  }
  function applyEditorState(form, s) {
    Array.from(form.elements).forEach((el) => {
      if (!el.name || !(el.name in s)) return;
      if (el.type === 'checkbox') {
        el.checked = (s[el.name] || []).includes(el.value);
        return;
      }
      const v = s[el.name];
      if (el.tagName === 'SELECT' && v && !Array.from(el.options).some((o) => o.value === v)) {
        const label = el.name === 'poll_interval_sec' ? sentence(speedLabel(v)) : v;
        el.insertAdjacentHTML('beforeend', `<option value="${esc(v)}">${esc(label)}</option>`);
      }
      el.value = v;
    });
    $$('[data-act="form-toggle"]', form).forEach((b) => {
      const v = s[`toggle:${b.dataset.name}`];
      if (v) b.setAttribute('aria-checked', v);
    });
  }
  function editorDirty() {
    if (!editor.open) return false;
    if (editor.forceDirty) return true;
    const form = editorForm();
    const s = form ? editorState(form) : editor.snapshot;
    return Boolean(s && editor.initial) && JSON.stringify(s) !== editor.initial;
  }
  async function confirmDiscard() {
    if (!editorDirty()) return true;
    const w = editor.w || {};
    const what = editor.id ? `Your changes to "${esc(w.name || w.query || 'this snipe')}" are not saved.` : 'This new snipe is not saved yet.';
    return confirmModal({ title: 'Discard your changes?', body: what, confirm: 'Discard changes', danger: true });
  }
  function markOpenRow() {
    $$('#watchlists-list .itemrow').forEach((r) => {
      const on = Boolean(state.openSnipeId) && r.dataset.id === state.openSnipeId;
      r.classList.toggle('is-open', on);
      if (on) r.setAttribute('aria-current', 'true');
      else r.removeAttribute('aria-current');
    });
  }
  /* #watchlists/edit/<id> and #watchlists/new open the editor; plain #watchlists when closed. */
  function editorHash() {
    if (state.tab !== 'watchlists') return;
    const h = editor.open ? (editor.id ? `#watchlists/edit/${encodeURIComponent(editor.id)}` : '#watchlists/new') : '#watchlists';
    if (location.hash !== h) history.replaceState(null, '', h);
  }
  function openEditorFromHash(parts) {
    if (parts[1] === 'new') openWatchlistForm(null);
    else if (parts[1] === 'edit' && parts[2]) {
      const wl = state.watchlists.find((w) => w.id === decodeURIComponent(parts[2]));
      if (wl) openWatchlistForm(wl);
      else {
        toast(errorText('watchlist_not_found'), 'bad');
        editorHash();
      }
    }
  }

  async function openWatchlistForm(wl, draft) {
    const id = (wl && wl.id) || '';
    // The same snipe is already open: just bring it forward.
    if (editor.open && editor.id === id && id && !draft && editorShown()) {
      focusEditor(true);
      return;
    }
    if (editor.open && !(await confirmDiscard())) return;
    editor.open = true;
    editor.id = id;
    editor.w = { ...(wl || { location: lsGet(welcomeKey() + '_area', '') }), ...(draft || {}) };
    editor.draft = draft || null;
    editor.nonce += 1;
    editor.initial = '';
    editor.snapshot = null;
    editor.forceDirty = Boolean(draft && draft._sentence);
    state.openSnipeId = id;
    markOpenRow();
    const AUI = window.AtlasAgentUI;
    if (AUI && AUI.openArtifact) AUI.openArtifact({ kind: 'edit', title: editorTitle() }, { snap: '92' });
    editorHash();
  }
  /* Called by the pane when the editor goes away (saved, cancelled, closed). */
  function editorClosed() {
    if (!editor.open) return;
    const id = editor.id;
    const hadFocus = !document.activeElement || document.activeElement === document.body || Boolean(document.activeElement.closest && document.activeElement.closest('#ax-pane, #modal-root'));
    editor.open = false;
    editor.snapshot = null;
    editor.forceDirty = false;
    if (state.openSnipeId === id) state.openSnipeId = '';
    markOpenRow();
    editorHash();
    // Focus goes back where the editor came from: the row's Edit button, else New snipe.
    if (hadFocus) {
      setTimeout(() => {
        const back = (id && $(`#watchlists-list [data-act="wl-edit"][data-id="${CSS.escape(id)}"]`)) || $('#btn-new-watchlist');
        if (back && back.offsetParent) back.focus();
      }, 30);
    }
  }
  function focusEditor(force) {
    const form = editorForm();
    if (!form) return;
    // On a phone, focusing a field opens the keyboard over half the sheet: focus the sheet title instead.
    if (window.innerWidth < 768) {
      const t = $('#ax-pane-title');
      if (t) {
        t.setAttribute('tabindex', '-1');
        t.focus({ preventScroll: true });
      }
      return;
    }
    const first = $('#wl-prompt', form.parentElement) || form.elements.query;
    if (first && (force || !form.contains(document.activeElement))) first.focus({ preventScroll: true });
  }

  /* The pane asks for the editor's content (agent_ui.js RENDER.edit). */
  function renderSnipeEditor(body, foot) {
    if (!editor.open) {
      body.innerHTML = '<div class="paneempty"><b>Nothing to edit</b><p>Close this tab.</p></div>';
      return;
    }
    let form = body.querySelector('#wl-form');
    if (!form || Number(form.dataset.nonce) !== editor.nonce) {
      body.innerHTML = snipeFormHtml(editor.w, { editing: Boolean(editor.id), draft: editor.draft });
      form = body.querySelector('#wl-form');
      if (!editor.initial) editor.initial = JSON.stringify(editorState(form));
      if (editor.snapshot) applyEditorState(form, editor.snapshot);
      syncEditorBits(form);
      body.scrollTop = 0;
      const prompt = $('#wl-prompt', body);
      if (prompt) {
        prompt.addEventListener('keydown', (e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            fillFromPrompt();
          }
        });
      }
      if (editor.focusDone !== editor.nonce) {
        editor.focusDone = editor.nonce;
        requestAnimationFrame(() => focusEditor(true));
      }
    }
    foot.classList.add('artpane__foot--form');
    foot.innerHTML = `
      <p class="sform__err" id="wl-save-err" role="alert" hidden></p>
      <button class="btn" type="button" data-act="wl-cancel">Cancel</button>
      <button class="btn btn--primary" type="button" data-act="wl-save" data-id="${esc(editor.id)}">${editor.id ? 'Save snipe' : 'Create snipe'}</button>`;
  }

  function snipeFormHtml(w, { editing, draft }) {
    const p = plan();
    const selectedSites = w.sites ? watchlistSites(w) : defaultSites();
    const poll = num(w.poll_interval_sec, defaultPoll());
    // The country's sites, plus any this snipe already uses (an older snipe keeps what it has).
    const offered = siteOptions();
    const visibleSites = [...offered, ...SITE_OPTIONS.filter((s) => selectedSites.includes(s.id) && !offered.some((o) => o.id === s.id))];
    const exclude = Array.isArray(w.exclude_keywords) ? w.exclude_keywords.join(', ') : String(w.exclude_keywords || '');
    const domains = vintedDomains();
    const domain = w.domain || defaultVintedDomain();
    /* The currency the max price (and target, min profit) is typed in. An older snipe without
       one keeps "each listing's currency"; a new one starts on the default for its sites. */
    const snipeCur = editing ? curCode(w.currency) : curCode(w.currency) || defaultSnipeCur(selectedSites, domain);
    const curTag = esc(snipeCur || 'listing currency');
    const running = editing && w.enabled ? effectivePoll(w) : 0;
    const speedHint = `Your plan scans as often as ${speedLabel(p.minPoll)}.${running && running > num(w.poll_interval_sec, 0) ? ` Running ${speedLabel(running)} right now to fit your plan.` : ''}`;
    const moreOpen = editing && (w.grading_rubric || w.account_id);
    const max = p.maxWatchlists;
    const planNote = !editing && max && max < 1000 ? `${state.watchlists.length} of ${max} snipes used on your plan.` : '';
    const err = (key) => `<span class="ferr" id="wl-${key}-err" hidden></span>`;
    return `
      ${editing ? '' : `
      <div class="sform__prompt">
        <div class="promptline">
          ${icon('spark')}
          <input id="wl-prompt" placeholder="Describe it in one sentence and press Enter" value="${esc((draft && draft._sentence) || '')}" aria-label="Describe the snipe in one sentence" aria-describedby="wl-fill-note" />
          <button class="btn btn--sm" type="button" data-act="wl-fill">Fill in</button>
        </div>
        <p class="sform__note" id="wl-fill-note">${draft && draft._sentence ? 'Filled in from your sentence. Check each field, then create the snipe.' : 'Or fill in the fields yourself.'}</p>
      </div>`}
      <form id="wl-form" class="sform" autocomplete="off" novalidate data-nonce="${editor.nonce}">
        <section class="sform__group" aria-labelledby="wl-h-what">
          <h3 class="sform__h" id="wl-h-what">What</h3>
          <div class="sform__grid">
            <div class="field span-2"><label class="label" for="wl-query">What to look for</label>
              <input id="wl-query" class="input" name="query" required placeholder="iphone 15 pro 128gb" value="${esc(w.query || '')}" aria-describedby="wl-query-err" />${err('query')}</div>
            <div class="field span-2"><label class="label" for="wl-skip">Words to skip</label>
              <input id="wl-skip" class="input" name="exclude_keywords" placeholder="cracked, locked, parts, box only" value="${esc(exclude)}" aria-describedby="wl-skip-hint" />
              <span class="hint" id="wl-skip-hint">Separate with commas. Listings with any of them are ignored.</span></div>
          </div>
        </section>

        <section class="sform__group" aria-labelledby="wl-h-price">
          <h3 class="sform__h" id="wl-h-price">Price</h3>
          <div class="sform__grid">
            <div class="field"><label class="label" for="wl-max">Max price</label>
              <input id="wl-max" class="input num" name="max_price" type="number" inputmode="decimal" step="0.01" min="1" required placeholder="480" value="${esc(w.max_price ?? '')}" aria-describedby="wl-max-err" />${err('max')}</div>
            <div class="field"><label class="label" for="wl-cur">Currency</label>
              <select id="wl-cur" class="select" name="currency" title="The currency your max price is in. Listings in other currencies are converted before comparing." data-auto="${editing || w.currency ? '0' : '1'}">${snipeCurOptions(snipeCur)}</select></div>
            ${p.paid ? `
            <div class="field" data-paid><label class="label" for="wl-resale">Target resale <span class="t3" data-cur-tag>${curTag}</span></label>
              <input id="wl-resale" class="input num" name="target_resale_price" type="number" inputmode="decimal" step="1" min="0" placeholder="690" value="${esc(w.target_resale_price ?? '')}" /></div>
            <div class="field" data-paid><label class="label" for="wl-minprofit">Minimum profit <span class="t3" data-cur-tag>${curTag}</span></label>
              <input id="wl-minprofit" class="input num" name="min_profit" type="number" inputmode="decimal" step="1" placeholder="60" value="${esc(w.min_profit ?? '')}" /></div>
            <div class="field span-2" data-paid><label class="label" for="wl-ebayq">eBay comps search</label>
              <input id="wl-ebayq" class="input" name="ebay_query" placeholder="Same as what to look for" value="${esc(w.ebay_query || '')}" /></div>` : ''}
          </div>
        </section>

        <section class="sform__group" aria-labelledby="wl-h-where">
          <h3 class="sform__h" id="wl-h-where">Where</h3>
          <div class="sform__grid">
            <fieldset class="field span-2 sform__fs" aria-describedby="wl-sites-err"><legend class="label">Marketplaces</legend>
              <div class="mtiles">${siteTilesHtml(visibleSites.map((s) => s.id), selectedSites, { name: 'sites' })}</div>${err('sites')}</fieldset>
            <div class="field" data-vinted-only ${domains.length > 1 ? '' : 'data-single'}><label class="label" for="wl-domain">Vinted country</label>
              <select id="wl-domain" class="select" name="domain" aria-describedby="wl-domain-hint">${domainOptions(domain)}</select>
              <span class="hint" id="wl-domain-hint"></span></div>
            <div class="field"><label class="label" for="wl-loc">City or area</label>
              <input id="wl-loc" class="input" name="location" maxlength="80" placeholder="Anywhere" value="${esc(w.location || '')}" /></div>
          </div>
        </section>

        <section class="sform__group" aria-labelledby="wl-h-speed">
          <h3 class="sform__h" id="wl-h-speed">Speed and quality</h3>
          <div class="sform__grid">
            <div class="field"><label class="label" for="wl-poll">Scan speed</label>
              <select id="wl-poll" class="select" name="poll_interval_sec" aria-describedby="wl-poll-hint">${pollOptions(poll)}</select></div>
            <div class="field"><label class="label" for="wl-grade">Lowest grade to show</label>
              <select id="wl-grade" class="select" name="min_grade">${[['A', 'A only'], ['B', 'B or better'], ['C', 'C or better'], ['D', 'D or better']].map(([g, l]) => `<option value="${g}" ${(w.min_grade || 'B') === g ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
            <p class="hint span-2" id="wl-poll-hint">${esc(speedHint)}</p>
            <div class="field span-2"><label class="label" for="wl-auto">Check photos automatically</label>
              <select id="wl-auto" class="select" name="auto_photo_check" aria-describedby="wl-auto-hint">${autoCheckOptions(w.auto_photo_check || 'inherit')}</select>
              <span class="hint" id="wl-auto-hint">1 Atlas AI credit per check, or one call on your own key. Counts toward your daily limit in Settings.</span></div>
          </div>
        </section>

        ${p.paid ? `
        <section class="sform__group" data-paid aria-labelledby="wl-h-buy">
          <h3 class="sform__h" id="wl-h-buy">Buying</h3>
          <div class="sform__switches">
            <div class="switchrow"><div class="stack"><span>Priority</span><small>Twice the share of your scan budget.</small></div><button type="button" class="switch" role="switch" aria-checked="${w.priority ? 'true' : 'false'}" data-act="form-toggle" data-name="priority" aria-label="Priority"></button></div>
            <div class="switchrow"><div class="stack"><span>Autobuy</span><small>${p.autobuy ? 'Grade A deals buy under your caps.' : 'Not on your plan.'}</small></div><button type="button" class="switch" role="switch" aria-checked="${w.autobuy_enabled ? 'true' : 'false'}" data-act="form-toggle" data-name="autobuy_enabled" aria-label="Autobuy" ${p.autobuy ? '' : 'disabled'}></button></div>
            <div class="switchrow"><div class="stack"><span>Dry run</span><small>Walk through checkout without paying.</small></div><button type="button" class="switch" role="switch" aria-checked="${w.dry_run === false ? 'false' : 'true'}" data-act="form-toggle" data-name="dry_run" aria-label="Dry run"></button></div>
          </div>
        </section>` : ''}

        <details class="sform__group sform__more" ${moreOpen ? 'open' : ''}>
          <summary class="sform__h">${icon('chev-r', 14)}More</summary>
          <div class="sform__grid">
            <div class="field span-2"><label class="label" for="wl-name">Name</label>
              <input id="wl-name" class="input" name="name" placeholder="Same as what to look for" value="${esc(editing ? (w.name || '') : '')}" /></div>
            <div class="field span-2"><label class="label" for="wl-rubric">What a good one looks like</label>
              <textarea id="wl-rubric" class="textarea" name="grading_rubric" rows="3" placeholder="A: unlocked, battery 85% or more, no cracks. F: iCloud locked, cracked glass." aria-describedby="wl-rubric-hint">${esc(w.grading_rubric || '')}</textarea>
              <span class="hint" id="wl-rubric-hint">Plain words. Photo checks grade listings against this.</span></div>
            <div class="field span-2"><label class="label" for="wl-acct">Scan with account</label>
              <select id="wl-acct" class="select" name="account_id">${accountOptions(w.account_id || '')}</select></div>
          </div>
        </details>
        ${planNote ? `<p class="sform__note">${esc(planNote)}</p>` : ''}
      </form>`;
  }
  /* Vinted country only matters (and only shows) while Vinted is ticked; it sets the currency. */
  function syncEditorBits(form) {
    const vinted = $$('input[name="sites"]:checked', form).some((el) => el.value === 'vinted');
    const field = $('[data-vinted-only]', form);
    if (field) field.hidden = !vinted || field.hasAttribute('data-single');
    const hint = $('#wl-domain-hint', form);
    const cur = vintedDomainCur(formValue(form, 'domain'));
    if (hint) hint.textContent = cur ? `Prices there are in ${cur}.` : '';
  }
  function fieldError(form, key, message) {
    const box = $(`#wl-${key}-err`, form);
    const ctl = key === 'sites' ? $('input[name="sites"]', form) : $(`#wl-${key}`, form);
    if (box) {
      box.textContent = message;
      box.hidden = false;
    }
    if (ctl) {
      if (key !== 'sites') ctl.setAttribute('aria-invalid', 'true');
      ctl.focus({ preventScroll: true });
      (key === 'sites' ? ctl.closest('fieldset') : ctl).scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
    return null;
  }
  function clearFieldError(el) {
    const form = el.closest('#wl-form');
    if (!form) return;
    const key = el.name === 'sites' ? 'sites' : el.name === 'query' ? 'query' : el.name === 'max_price' ? 'max' : '';
    if (!key) return;
    const box = $(`#wl-${key}-err`, form);
    if (box) box.hidden = true;
    el.removeAttribute('aria-invalid');
  }
  async function closeEditor() {
    const AUI = window.AtlasAgentUI;
    if (AUI && AUI.closeArtifact) await AUI.closeArtifact('edit');
  }
  /* Per snipe: follow Settings, or always on / off for this snipe. */
  function autoCheckOptions(cur) {
    const globalOn = Boolean(state.ai && state.ai.prefs && state.ai.prefs.auto_photo_check);
    const opts = [['inherit', `Same as Settings (${globalOn ? 'on' : 'off'})`], ['on', 'On for this snipe'], ['off', 'Off for this snipe']];
    return opts.map(([v, l]) => `<option value="${v}" ${v === cur ? 'selected' : ''}>${esc(l)}</option>`).join('');
  }
  function fillFromPrompt() {
    const text = ($('#wl-prompt') || {}).value || '';
    const form = $('#wl-form');
    if (!form || !text.trim()) return;
    const d = parseSnipe(text);
    const set = (name, val) => { if (val !== undefined && form.elements[name]) form.elements[name].value = val; };
    set('query', d.query);
    set('max_price', d.max_price || '');
    if (d.currency && form.elements.currency) {
      const sel = form.elements.currency;
      if (![...sel.options].some((o) => o.value === d.currency)) sel.insertAdjacentHTML('beforeend', `<option value="${esc(d.currency)}">${esc(d.currency)}</option>`);
      sel.value = d.currency;
      sel.dataset.auto = '0';
      syncSnipeCurTags(form);
    }
    set('location', d.location || '');
    if (d.exclude_keywords) set('exclude_keywords', d.exclude_keywords.join(', '));
    if (d.min_grade) set('min_grade', d.min_grade);
    if (d.poll_interval_sec) {
      const sel = form.elements.poll_interval_sec;
      const want = Math.max(plan().minPoll, d.poll_interval_sec);
      if (![...sel.options].some((o) => Number(o.value) === want)) sel.insertAdjacentHTML('beforeend', `<option value="${want}">${esc(speedLabel(want).replace('every ', 'Every '))}</option>`);
      sel.value = String(want);
    }
    if (d.sites) $$('input[name="sites"]', form).forEach((el) => { el.checked = d.sites.includes(el.value); });
    syncEditorBits(form);
    $$('input', form).forEach(clearFieldError);
    editor.snapshot = editorState(form);
    editor.forceDirty = true;
    const note = $('#wl-fill-note');
    if (note) note.textContent = d.query ? 'Filled in from your sentence. Check each field, then create the snipe.' : 'Could not find an item in that sentence. Fill in "What to look for".';
  }
  function promptToForm(text) {
    const sentence = String(text || '').trim();
    if (!sentence) return;
    const d = parseSnipe(sentence);
    openWatchlistForm(null, { ...d, _sentence: sentence });
  }

  /* A marketplace's own currency, for the snipe form (Vinted, Facebook follow the country). */
  function siteCur(site, domain) {
    const c = country();
    if (site === 'vinted' && domain) return vintedDomainCur(domain) || c.cur;
    if (site === 'craigslist') return c.id === 'CA' ? 'CAD' : c.id === 'GB' ? 'GBP' : 'USD';
    if (site === 'olx') return c.id === 'PT' ? 'EUR' : 'PLN';
    return SITE_CURRENCY[site] || c.cur;
  }
  /* New snipe: the "Show prices in" currency; else the sites' currency when they share one;
     else '' (each listing compared in its own currency). */
  function defaultSnipeCur(sites, domain) {
    if (displayCur()) return displayCur();
    const set = [...new Set((sites || []).map((s) => siteCur(s, domain)))];
    return set.length === 1 ? set[0] : '';
  }
  function snipeCurOptions(selected) {
    const fx = fxInfo() || {};
    const codes = [...new Set([...(fx.display_currencies || ['USD', 'GBP', 'EUR', 'CAD', 'AUD', 'PLN', 'SEK', 'DKK', 'CZK', 'CHF']), ...(selected ? [selected] : [])])];
    return `<option value="" ${selected ? '' : 'selected'}>Listing's currency</option>${codes.map((c) => `<option value="${c}" ${c === selected ? 'selected' : ''}>${c}</option>`).join('')}`;
  }
  function syncSnipeCurTags(form) {
    const val = formValue(form, 'currency') || '';
    $$('[data-cur-tag]', form).forEach((el) => { el.textContent = val || 'listing currency'; });
  }
  function formValue(form, name) {
    const el = form.elements[name];
    return el ? el.value : undefined;
  }
  function formToggleValue(form, name, fallback) {
    const btn = form.querySelector(`[data-act="form-toggle"][data-name="${name}"]`);
    if (!btn) return fallback;
    return btn.getAttribute('aria-checked') === 'true';
  }
  async function saveWatchlist(id) {
    const form = $('#wl-form');
    if (!form) return;
    const sites = $$('input[name="sites"]:checked', form).map((el) => el.value).filter((v) => SITE_IDS.includes(v));
    const query = String(formValue(form, 'query') || '').trim();
    const max = Number(formValue(form, 'max_price'));
    /* Problems show under the field they belong to, and that field takes focus. */
    if (!query) return fieldError(form, 'query', errorText('query_required'));
    if (!(max > 0)) return fieldError(form, 'max', errorText('max_price_required'));
    if (!sites.length) return fieldError(form, 'sites', 'Tick at least one marketplace.');
    const body = {
      query,
      name: String(formValue(form, 'name') || '').trim() || query.slice(0, 60),
      domain: formValue(form, 'domain'),
      sites,
      location: String(formValue(form, 'location') || '').trim().slice(0, 80),
      max_price: max,
      currency: formValue(form, 'currency') || '',
      min_grade: formValue(form, 'min_grade'),
      poll_interval_sec: Number(formValue(form, 'poll_interval_sec')),
      account_id: formValue(form, 'account_id') || null,
      grading_rubric: formValue(form, 'grading_rubric') || '',
      auto_photo_check: formValue(form, 'auto_photo_check') || 'inherit',
      exclude_keywords: String(formValue(form, 'exclude_keywords') || '').split(',').map((s) => s.trim().toLowerCase()).filter(Boolean).slice(0, 40),
    };
    if (plan().paid) {
      const tr = formValue(form, 'target_resale_price');
      const mp = formValue(form, 'min_profit');
      body.target_resale_price = tr ? Number(tr) : null;
      body.min_profit = mp !== '' && mp !== undefined ? Number(mp) : null;
      body.ebay_query = formValue(form, 'ebay_query') || '';
      body.priority = formToggleValue(form, 'priority', false);
      body.autobuy_enabled = formToggleValue(form, 'autobuy_enabled', false);
      body.dry_run = formToggleValue(form, 'dry_run', true);
    }
    const btn = $('[data-act="wl-save"]');
    const errBox = $('#wl-save-err');
    if (btn) btn.disabled = true;
    if (errBox) errBox.hidden = true;
    try {
      let saved;
      if (id) saved = (await api(`/api/watchlists/${encodeURIComponent(id)}`, { method: 'PATCH', body, silent: true })).watchlist;
      else saved = (await api('/api/watchlists', { method: 'POST', body, silent: true })).watchlist;
      editor.forceDirty = false;
      editor.initial = JSON.stringify(editorState(form));
      const AUI = window.AtlasAgentUI;
      if (AUI && AUI.closeArtifact) await AUI.closeArtifact('edit', { force: true });
      await Promise.all([loadWatchlists(), loadAllDeals()]);
      renderAll();
      toast(id ? 'Snipe saved' : `Snipe created. Atlas is watching for ${query}.`, 'good');
      if (!id && saved && state.tab !== 'watchlists' && state.tab !== 'deals') setTab('watchlists');
      emit('atlas:snipes');
    } catch (err) {
      /* The server's reason, in words, above the buttons (plan limits, a bad value). */
      const box = $('#wl-save-err');
      if (box && err && err.status !== 401) {
        box.textContent = errorText(err.message);
        box.hidden = false;
      } else if (err && err.status !== 401) toast(errorText(err.message), 'bad');
    } finally {
      if (btn) btn.disabled = false;
    }
  }
  async function toggleWatchlist(id, enabled) {
    try {
      await api(`/api/watchlists/${encodeURIComponent(id)}`, { method: 'PATCH', body: { enabled: !enabled } });
      await loadWatchlists();
      renderAll();
      emit('atlas:snipes');
      toast(!enabled ? 'Snipe resumed' : 'Snipe paused', 'good');
    } catch (err) {
      renderWatchlists();
    }
  }
  async function deleteWatchlist(id) {
    const wl = state.watchlists.find((w) => w.id === id);
    const ok = await confirmModal({
      title: 'Delete this snipe?',
      body: `"${esc(wl ? wl.name || wl.query : 'This snipe')}" stops scanning. Deals it already found stay in Deals.`,
      confirm: 'Delete snipe',
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/watchlists/${encodeURIComponent(id)}`, { method: 'DELETE' });
      if (state.feed === id) state.feed = '';
      await Promise.all([loadWatchlists(), loadDeals()]);
      renderAll();
      emit('atlas:snipes', { deleted: id });
      toast('Snipe deleted', 'good');
    } catch (err) {
      /* toasted */
    }
  }
  async function scanWatchlist(id, btn) {
    if (btn) {
      btn.disabled = true;
      btn.classList.add('is-busy');
    }
    toast('Scanning. This can take up to a minute.');
    try {
      const res = await api(`/api/watchlists/${encodeURIComponent(id)}/scan`, { method: 'POST', body: {} });
      const scan = res.scan || {};
      const found = num(scan.new_deals ?? scan.created ?? scan.found, 0);
      await Promise.all([loadWatchlists(), loadDeals(), loadAllDeals()]);
      renderAll();
      toast(found ? `Found ${found} new deal${found === 1 ? '' : 's'}` : 'Scan finished. No new listings under your price.', 'good');
    } catch (err) {
      /* toasted */
    } finally {
      if (btn) {
        btn.disabled = false;
        btn.classList.remove('is-busy');
      }
    }
  }
  async function scanAll() {
    const enabled = state.watchlists.filter((w) => w.enabled);
    if (!enabled.length) {
      toast(state.watchlists.length ? 'Every snipe is paused. Resume one first.' : 'Create a snipe first.', 'bad');
      return;
    }
    const btn = $('#btn-scan');
    btn.disabled = true;
    btn.classList.add('is-busy');
    toast(`Scanning ${enabled.length} snipe${enabled.length === 1 ? '' : 's'}`);
    let total = 0;
    let failed = 0;
    for (const wl of enabled) {
      try {
        const res = await api(`/api/watchlists/${encodeURIComponent(wl.id)}/scan`, { method: 'POST', body: {}, silent: true });
        total += num((res.scan || {}).new_deals ?? (res.scan || {}).created, 0);
      } catch (err) {
        failed += 1;
      }
    }
    await Promise.all([loadWatchlists(), loadDeals(), loadAllDeals()]);
    renderAll();
    btn.disabled = false;
    btn.classList.remove('is-busy');
    if (failed === enabled.length) toast('No marketplace answered. Check your connection or proxies and try again.', 'bad');
    else toast(`Scan finished: ${total} new deal${total === 1 ? '' : 's'}${failed ? `, ${failed} snipe${failed === 1 ? '' : 's'} did not finish` : ''}`, failed ? 'bad' : 'good');
  }
  function openFeed(id) {
    state.feed = id || '';
    state.filter = 'all';
    setTab('deals');
    loadDeals().then(renderDeals).catch(() => {});
    renderRailSnipes();
  }

  /* ------------------------------------------------------------- presets */
  async function loadPresets() {
    if (state.presets) return state.presets;
    try {
      const data = await api('/api/starter-presets', { silent: true });
      state.presets = data.presets || [];
    } catch (err) {
      state.presets = [];
    }
    return state.presets;
  }
  function presetRow(p, mode) {
    const existing = state.watchlists.map((w) => String(w.query || '').toLowerCase());
    const added = (p.queries || []).every((q) => existing.includes(String(q).toLowerCase()));
    const sites = (p.sites || []).map((s) => siteLabel(s)).join(', ');
    const paid = plan().paid;
    const side = paid
      ? `<span class="hide-narrow">resells ${esc(money(p.target_resale_price, p.currency || 'USD'))}</span><span class="at-profit">${esc(money(p.est_net_profit, p.currency || 'USD', { signed: true }))}</span><span class="hide-narrow">${esc(String(p.roi_pct))}% roi</span>`
      : `<span class="hide-narrow">${esc(speedLabel(Math.max(plan().minPoll, p.poll_interval_sec)))}</span>`;
    const lead = mode === 'pick'
      ? `<label class="check" style="padding:0 8px"><input type="checkbox" data-act="preset-pick" value="${esc(p.id)}" ${added ? 'disabled' : ''} ${state.presetPick.has(p.id) ? 'checked' : ''} aria-label="Select ${esc(p.name)}" /></label>`
      : `<span class="thumb thumb--40">${glyphSvg(p.name)}</span>`;
    return `
      <div class="presetrow">
        ${lead}
        <div class="presetrow__main"><b>${esc(p.name)}</b><span>Under ${esc(money(p.max_price, p.currency || 'USD'))} on ${esc(sites)}</span></div>
        <div class="presetrow__side">${side}
          ${mode === 'pick' ? (added ? '<span class="tag">Added</span>' : '') : added ? '<span class="tag">Added</span>' : `<button class="btn btn--sm" type="button" data-act="preset-add" data-id="${esc(p.id)}">${icon('plus', 14)}Add</button>`}
        </div>
      </div>`;
  }
  async function renderPresetsInto(host) {
    if (!host) return;
    host.innerHTML = '<div class="minirow"><span>Loading presets</span><span></span></div>';
    const presets = await loadPresets();
    if (!document.body.contains(host)) return;
    host.innerHTML = presets.length ? presets.map((p) => presetRow(p, 'add')).join('') : '<div class="minirow"><span>No presets on this server.</span><span></span></div>';
  }
  async function renderSettingsPresets() {
    const host = $('#starter-presets');
    const presets = await loadPresets();
    host.innerHTML = presets.map((p) => presetRow(p, 'pick')).join('');
    const p = plan();
    const left = p.maxWatchlists && p.maxWatchlists < 1000 ? Math.max(0, p.maxWatchlists - state.watchlists.length) : null;
    $('#starter-presets-note').textContent = left !== null ? `Your plan has room for ${left} more snipe${left === 1 ? '' : 's'}.` : `${state.presetPick.size} selected`;
  }
  async function applyPresets(ids) {
    if (!ids.length) {
      toast('Tick at least one preset.', 'bad');
      return;
    }
    try {
      const res = await api('/api/starter-presets/apply', { method: 'POST', body: { ids } });
      const created = num(res.count, 0);
      const skipped = (res.skipped || []).filter((s) => s.reason !== 'already_exists');
      state.presetPick.clear();
      await Promise.all([loadWatchlists(), loadAllDeals()]);
      renderAll();
      if (state.tab === 'settings') renderSettingsPresets();
      emit('atlas:snipes');
      if (created) toast(`Added ${created} snipe${created === 1 ? '' : 's'}${skipped.length ? `. ${skipped.length} did not fit your plan.` : ''}`, 'good');
      else toast(skipped.length ? errorText(skipped[0].reason) : 'Those presets are already added.', skipped.length ? 'bad' : 'good');
    } catch (err) {
      /* toasted */
    }
  }

  /* ------------------------------------------------------------- accounts */
  async function loadAccounts() {
    const data = await api('/api/accounts', { silent: true });
    state.accounts = data.accounts || [];
  }
  function accountRow(acct) {
    const healthy = acct.status === 'active';
    const stats = acct.spend_stats || {};
    const cap = num(acct.daily_spend_cap, 0);
    const meta = [domainLabel(acct.domain), `${num(acct.cookie_count, (acct.cookie_names || []).length)} cookies`, `checked ${timeAgo(acct.last_checked_at)}`];
    if (acct.proxy_url) meta.push('proxy set');
    return `
      <article class="itemrow">
        <span class="itemrow__icons" aria-hidden="true">${siteIcon('vinted', 20)}</span>
        <div class="itemrow__main">
          <div class="itemrow__title"><span>${esc(acct.label)}</span><span class="tag ${healthy ? '' : 'tag--bad'}">${esc(healthy ? 'Working' : sentence(acct.status || 'Check needed'))}</span></div>
          <div class="itemrow__meta">${esc(meta.join(', '))}${acct.last_error ? ` <span class="bad">${esc(cleanError(acct.last_error))}</span>` : ''}</div>
        </div>
        <div class="itemrow__stats" data-paid><b class="num">${esc(money(stats.spent_24h || 0))} of ${esc(money(cap))}</b><span>spent today${acct.dry_run ? ', dry run' : ''}</span></div>
        <div class="itemrow__acts">
          <button class="btn btn--sm" type="button" data-act="acct-health" data-id="${esc(acct.id)}">${icon('check', 14)}Test</button>
          <button class="iconbtn" type="button" data-act="acct-edit" data-id="${esc(acct.id)}" title="Edit" aria-label="Edit"><i data-icon="edit"></i></button>
          <button class="iconbtn" type="button" data-act="acct-delete" data-id="${esc(acct.id)}" title="Remove" aria-label="Remove"><i data-icon="trash"></i></button>
        </div>
      </article>`;
  }
  function renderAccounts() {
    const list = $('#accounts-list');
    if (!list) return;
    if (!state.accounts.length) {
      list.innerHTML = `
        <div class="empty sky sky--soft">
          <div class="empty__title">Snipes scan without an account. Connect Vinted to scan as you.</div>
          <button class="btn btn--primary" type="button" data-act="acct-new">${siteIcon('vinted')}Connect Vinted</button>
        </div>`;
    } else {
      list.innerHTML = state.accounts.map(accountRow).join('');
    }
    hydrateIcons(list);
  }
  function renderSafety() {
    const locks = $('#locks-list');
    if (locks) {
      locks.innerHTML = state.locks.length
        ? state.locks.slice(0, 20).map((l) => `<div class="minirow"><span><b>#${esc(l.item_id)}</b> ${esc(String(l.status || '').replace(/_/g, ' '))}${l.price ? `, ${esc(money(l.price, l.currency))}` : ''}</span><span>${esc(timeAgo(l.created_at))}</span></div>`).join('')
        : '<div class="minirow"><span>No buy locks yet. Locks stop the same item being bought twice.</span><span></span></div>';
    }
    const audit = $('#audit-list');
    if (audit) {
      audit.innerHTML = state.audit.length
        ? state.audit.slice(0, 40).map((a) => `<div class="minirow"><span><b>${esc(auditLabel(a.event_type))}</b> ${/^usr_/.test(String(a.ref_id || '')) ? '' : esc(String(a.ref_id || '').slice(0, 22))}</span><span>${esc(clockTime(a.created_at))}</span></div>`).join('')
        : '<div class="minirow"><span>Nothing yet.</span><span></span></div>';
    }
  }
  const AUDIT = {
    'auth.signup': 'Account created', 'auth.login': 'Signed in', 'settings.update': 'Settings saved', 'watchlist.create': 'Snipe created',
    'watchlist.update': 'Snipe changed', 'watchlist.delete': 'Snipe deleted', 'watchlist.scan': 'Scanned', 'deal.dismiss': 'Deal dismissed',
    'deal.evaluate': 'AI check', 'account.create': 'Account connected', 'account.update': 'Account changed', 'account.delete': 'Account removed',
    'account.health': 'Account tested', 'starter_presets.apply': 'Presets added', 'mcp_token.rotate': 'Connector token replaced',
    'photo_verify': 'Photo check', 'photo_verify_error': 'Photo check failed', 'auth.logout': 'Signed out',
    'deal.buy': 'Buy', 'deal.hold': 'Hold', 'hold.fire': 'Hold fired', 'deal.ebay_comps': 'eBay comps',
  };
  const auditLabel = (t) => AUDIT[t] || String(t || '').replace(/[._]/g, ' ');
  async function loadSafety() {
    const results = await Promise.allSettled([
      plan().paid ? api('/api/locks?limit=40', { silent: true }) : Promise.resolve({ locks: [] }),
      api('/api/audit?limit=60', { silent: true }),
    ]);
    if (results[0].status === 'fulfilled') state.locks = results[0].value.locks || [];
    if (results[1].status === 'fulfilled') state.audit = results[1].value.audit || [];
    renderSafety();
  }
  function openAccountForm(acct) {
    const editing = Boolean(acct && acct.id);
    const a = acct || {};
    const p = plan();
    openModal({
      title: editing ? `Edit ${a.label}` : 'Connect a Vinted account',
      body: `
        <form id="acct-form" class="formsec" autocomplete="off">
          <div class="fieldrow">
            <label class="field"><span class="label">Name</span>
              <input class="input" name="label" required placeholder="Main account" value="${esc(a.label || '')}" /></label>
            <label class="field"><span class="label">Vinted country</span>
              <select class="select" name="domain">${domainOptions(a.domain || 'www.vinted.com')}</select></label>
          </div>
          <label class="field"><span class="label">${editing ? 'Replace cookies (optional)' : 'Cookies'}</span>
            <textarea class="textarea mono" name="cookies_raw" rows="4" ${editing ? '' : 'required'} placeholder="Paste the Cookie header, or a Cookie-Editor JSON export"></textarea>
            <span class="hint">Stored on your server. Never shown again after saving.</span></label>
          <label class="field"><span class="label">Proxy (optional)</span>
            <input class="input mono" name="proxy_url" placeholder="http://user:pass@host:port" value="${esc(a.proxy_url || '')}" /></label>
          ${p.paid ? `
          <div class="fieldrow" data-paid>
            <label class="field"><span class="label">Daily spend cap</span><input class="input num" name="daily_spend_cap" type="number" min="0" step="1" value="${esc(a.daily_spend_cap ?? 100)}" /></label>
            <label class="field"><span class="label">Most buys per hour</span><input class="input num" name="max_buys_per_hour" type="number" min="1" max="20" step="1" value="${esc(a.max_buys_per_hour ?? 3)}" /></label>
          </div>
          <div class="switchrow" data-paid><div class="stack"><span>Dry run</span><small>Keep on until you trust the session.</small></div><button type="button" class="switch" role="switch" aria-checked="${a.dry_run === false ? 'false' : 'true'}" data-act="form-toggle" data-name="dry_run"></button></div>` : ''}
        </form>`,
      foot: `<button class="btn" type="button" data-close="1">Cancel</button>
             <button class="btn btn--primary" type="button" data-act="acct-save" data-id="${esc(a.id || '')}">${editing ? 'Save account' : 'Connect account'}</button>`,
    });
  }
  async function saveAccount(id) {
    const form = $('#acct-form');
    if (!form) return;
    const body = {
      label: String(formValue(form, 'label') || '').trim() || 'Vinted account',
      domain: formValue(form, 'domain'),
      proxy_url: formValue(form, 'proxy_url') || '',
    };
    if (plan().paid) {
      body.daily_spend_cap = Number(formValue(form, 'daily_spend_cap'));
      body.max_buys_per_hour = Number(formValue(form, 'max_buys_per_hour'));
      body.dry_run = formToggleValue(form, 'dry_run', true);
    }
    const cookies = formValue(form, 'cookies_raw');
    if (cookies && cookies.trim()) body.cookies_raw = cookies;
    if (!id && !body.cookies_raw) {
      toast(errorText('cookies_required'), 'bad');
      return;
    }
    try {
      if (id) await api(`/api/accounts/${encodeURIComponent(id)}`, { method: 'PATCH', body });
      else await api('/api/accounts', { method: 'POST', body });
      closeModal();
      await loadAccounts();
      renderAccounts();
      renderCounts();
      renderSub();
      loadSafety();
      toast(id ? 'Account saved' : 'Account connected', 'good');
    } catch (err) {
      /* toasted */
    }
  }
  async function accountHealth(id, btn) {
    if (btn) btn.disabled = true;
    try {
      const res = await api(`/api/accounts/${encodeURIComponent(id)}/health`, { method: 'POST', body: {} });
      const health = res.health || {};
      const ok = health.ok !== false && health.status !== 'invalid' && health.valid !== false;
      toast(ok ? 'The session works' : `The session did not work. ${cleanError(health.error || health.detail || 'Signed out.')}`, ok ? 'good' : 'bad');
      await loadAccounts();
      renderAccounts();
      loadSafety();
    } catch (err) {
      /* toasted */
    } finally {
      if (btn) btn.disabled = false;
    }
  }
  async function deleteAccount(id) {
    const acct = state.accounts.find((a) => a.id === id);
    const ok = await confirmModal({ title: 'Remove this account?', body: `"${esc(acct ? acct.label : 'This account')}" and its cookies are deleted from your server.`, confirm: 'Remove account', danger: true });
    if (!ok) return;
    try {
      await api(`/api/accounts/${encodeURIComponent(id)}`, { method: 'DELETE' });
      await loadAccounts();
      renderAccounts();
      renderCounts();
      renderSub();
      toast('Account removed', 'good');
    } catch (err) {
      /* toasted */
    }
  }

  /* ------------------------------------------------------------- settings */
  function openSettings(sec) {
    const allowed = $$('#settings-nav .navrow').filter((b) => !(b.hasAttribute('data-paid') && !plan().paid)).map((b) => b.dataset.sec);
    if (!allowed.includes(sec)) sec = 'ai';
    state.settingsSec = sec;
    if (state.tab !== 'settings') {
      setTab('settings', { sec });
      return;
    }
    $$('#settings-nav .navrow').forEach((b) => b.setAttribute('aria-current', String(b.dataset.sec === sec)));
    $$('.setsec').forEach((s) => { s.hidden = s.dataset.sec !== sec; });
    const active = $(`#settings-nav .navrow[data-sec="${sec}"]`);
    if (active && window.innerWidth < 900) active.scrollIntoView({ block: 'nearest', inline: 'center' });
    updateHash();
    loadSettings(sec);
  }
  /* Sections the user has typed into since they were last filled; a late refresh never overwrites them. */
  const dirtySecs = new Set();
  async function loadSettings(sec) {
    dirtySecs.delete(sec);
    fillSettings(sec);
    if (sec === 'ai' || sec === 'markets' || sec === 'scanning' || sec === 'alerts' || sec === 'buying') {
      try {
        const data = await api('/api/settings/ai', { silent: true });
        state.ai = { ...(state.ai || {}), ...data };
        if (!dirtySecs.has(sec) && state.settingsSec === sec) fillSettings(sec);
      } catch (err) {
        /* keep the last copy */
      }
    }
    if (sec === 'presets') renderSettingsPresets();
    if (sec === 'connector') loadConnector();
  }
  function markDirty(event) {
    const sec = event.target.closest && event.target.closest('.setsec');
    if (sec) dirtySecs.add(sec.dataset.sec);
  }
  function fillSettings(sec) {
    dirtySecs.delete(sec);
    const ai = state.ai || {};
    const prefs = ai.prefs || {};
    const user = state.me || {};
    const p = plan();
    if (sec === 'ai') {
      const providerSel = $('#set-ai-provider');
      const prov = prefs.ai_provider || ((ai.providers || [])[0] || {}).id || 'openrouter';
      providerSel.innerHTML = (ai.providers || []).map((pr) => `<option value="${esc(pr.id)}" ${pr.id === prov ? 'selected' : ''}>${esc(pr.label)}</option>`).join('');
      fillModelList(prov);
      $('#set-ai-model').value = ai.byok_model || '';
      $('#set-ai-base').value = ai.byok_base_url || '';
      $('#set-ai-base').placeholder = ((ai.providers || []).find((x) => x.id === prov) || {}).base_url || 'Provider default';
      const key = $('#set-ai-key');
      key.value = '';
      key.placeholder = ai.has_key ? `Saved: ${ai.key_masked || 'a key is saved'}. Paste a new one to replace it.` : 'Paste your key';
      renderAiStatus();
      updateModelNote();
      syncAiProviderRows(providerSel.value || prov);
      renderAutoCheck();
    }
    if (sec === 'markets') {
      const picked = Array.isArray(prefs.enabled_sites) && prefs.enabled_sites.length ? prefs.enabled_sites : defaultSites();
      const sel = $('#set-country');
      sel.innerHTML = COUNTRIES.map((c) => `<option value="${c.id}" ${c.id === state.country ? 'selected' : ''}>${esc(c.label)}</option>`).join('');
      renderSettingsSites(picked);
      renderCurrencySettings(prefs);
      /* The same place setup asks for: where new snipes on local marketplaces look. */
      const area = $('#set-area');
      if (area && document.activeElement !== area) area.value = lsGet(welcomeKey() + '_area', '');
    }
    if (sec === 'scanning') {
      $('#set-default-poll').innerHTML = pollOptions(defaultPoll());
      $('#set-default-poll-note').textContent = `New snipes start at this speed. Your plan scans as often as ${speedLabel(p.minPoll)}.`;
      $('#set-proxies').value = prefs.proxy_list || '';
      $('#set-proxies-note').textContent = prefs.proxy_count ? `${prefs.proxy_count} prox${prefs.proxy_count === 1 ? 'y' : 'ies'} saved. Passwords are hidden.` : 'No proxies saved. Atlas scans from your own connection.';
      const hours = (h) => Array.from({ length: 25 }, (_, i) => i).map((i) => `<option value="${i}" ${num(h, -1) === i ? 'selected' : ''}>${pad2(i)}:00</option>`).join('');
      $('#set-hours-start').innerHTML = hours(user.active_start_hour ?? 7);
      $('#set-hours-end').innerHTML = hours(user.active_end_hour ?? 23);
      $('#set-tz').value = user.timezone || Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
      setSwitch($('#set-hours-on'), Boolean(user.active_hours_enabled));
      syncHoursState();
    }
    if (sec === 'alerts') {
      $('#set-discord').value = user.discord_webhook || '';
      const tg = $('#set-tg-token');
      tg.value = '';
      tg.placeholder = prefs.has_telegram_token ? `Saved: ${prefs.telegram_bot_token_masked || 'a token is saved'}` : '123456:ABC...';
      $('#set-tg-chat').value = prefs.telegram_chat_id || '';
      $('#set-discord-out').textContent = '';
    }
    if (sec === 'buying' && p.paid) {
      const ms = String(autobuyUndoMs());
      $$('#set-autobuy-undo [data-ms]').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.ms === ms)));
      $('#set-fee').value = num(prefs.resale_fee_pct, 13.25);
      $('#set-min-profit').value = num(prefs.min_net_profit, 40);
      setSwitch($('#set-dry-run'), user.dry_run_global !== false);
      setSwitch($('#set-cloud-agent'), Boolean(user.cloud_agent_enabled));
    }
    if (sec === 'account') {
      $('#set-account-email').textContent = user.email || 'No email (self-hosted)';
      $('#set-account-plan').textContent = p.paid ? `${p.label}` : 'Free, open source';
      $('#set-account-limits').textContent = `${state.watchlists.length}${p.maxWatchlists && p.maxWatchlists < 1000 ? ` of ${p.maxWatchlists}` : ''} snipes, scans as often as ${speedLabel(p.minPoll)}`;
      $('#set-account-mode').textContent = state.mode === 'hosted' ? 'Hosted, signed in with email' : 'Self-hosted on this machine';
      $('#set-account-lede').textContent = state.mode === 'hosted' ? 'Your Atlas account and plan.' : 'This Atlas runs on your own machine. There is no sign in.';
    }
  }
  function renderSettingsSites(picked) {
    const c = country();
    $('#set-sites').innerHTML = siteTilesHtml(siteOptions().map((o) => o.id), picked);
    const cloud = cloudOnlySites();
    $('#set-sites-note').textContent = cloud.length ? `${cloud.map((id) => siteLabel(id)).join(' and ')} come${cloud.length === 1 ? 's' : ''} with Atlas Cloud.` : `What ${c.label} has.`;
  }
  function renderAiStatus() {
    const ai = state.ai || {};
    const eff = ai.effective || {};
    const el = $('#set-ai-status');
    if (!el) return;
    const atlas = (ai.prefs && ai.prefs.ai_provider) === 'atlas';
    if (atlas) {
      el.innerHTML = eff.configured
        ? '<span>Ready. Chat and photo checks use <b>Atlas AI</b> credits.</span>'
        : (() => {
          /* Only mention buying when the server can actually sell packs. */
          const st = atlasState().status;
          const canBuy = !st || (st.packs || []).length > 0;
          const trialOn = Boolean(st && st.trial && st.trial.available);
          return `<span>Atlas AI needs credits. ${trialOn ? (canBuy ? 'Try it free, buy a pack, or paste a key you already have.' : 'Try it free, or paste a key you already have.') : (canBuy ? 'Get credits, or paste a key you already have.' : 'Paste a key you already have.')}</span>`;
        })();
      return;
    }
    if (eff.configured) {
      const src = eff.source === 'user' ? 'your key' : eff.source === 'legacy_vision' ? 'the server vision key' : 'the server key';
      el.innerHTML = `<span>Ready. Using <b>${esc(aiName(eff))}</b> with ${esc(src)}.</span>`;
    } else {
      el.innerHTML = atlasOffered()
        ? '<span>No AI model yet. Pick Atlas AI, or add your own key, to check photos and ask Atlas anything.</span>'
        : '<span>No AI model yet. Add a key to check photos and ask Atlas anything.</span>';
    }
  }
  function fillModelList(provider) {
    const ai = state.ai || {};
    const list = $('#set-ai-model-list');
    list.innerHTML = (ai.models || []).filter((m) => m.ids && m.ids[provider]).map((m) => `<option value="${esc(m.ids[provider])}">${esc(m.label)}${m.vision ? '' : ' (no photos)'}</option>`).join('');
  }
  function updateModelNote() {
    const ai = state.ai || {};
    const id = $('#set-ai-model').value.trim();
    const entry = (ai.models || []).find((m) => Object.values(m.ids || {}).includes(id));
    const note = $('#set-ai-model-note');
    if (!id) note.textContent = 'Empty uses the server default model.';
    else if (entry && !entry.vision) note.innerHTML = `<span class="warn">${esc(entry.label)} cannot read photos. Photo Verification needs a vision model.</span>`;
    else if (entry) note.textContent = `${entry.label}. Reads photos.`;
    else note.textContent = 'Custom model id.';
  }
  /* Settings > AI model > Automatic photo checks: the switch, today's count against the cap,
     and why checks are paused (with Resume and a link to the log). */
  function renderAutoCheck() {
    const ai = state.ai || {};
    const prefs = ai.prefs || {};
    const st = ai.autocheck || {};
    const on = Boolean(prefs.auto_photo_check);
    const cap = num(st.cap || prefs.auto_photo_check_cap, 50);
    const used = num(st.used, 0);
    setSwitch($('#set-auto-check'), on);
    $('#set-auto-state').textContent = on ? 'On for every snipe' : 'Off';
    const capIn = $('#set-auto-cap');
    if (capIn && document.activeElement !== capIn) capIn.value = String(cap);
    $('#set-auto-today').textContent = `${used} of ${cap} used today`;
    setSwitch($('#set-auto-all'), Boolean(prefs.auto_photo_check_all));
    $('#set-auto-all-state').textContent = prefs.auto_photo_check_all ? 'Checking every deal' : 'Skip deals over your max';
    const msg = $('#set-auto-paused');
    const capped = on && used >= cap;
    if (st.paused_reason || capped) {
      msg.hidden = false;
      msg.innerHTML = st.paused_reason
        ? `<span><b>Paused.</b>${esc(st.paused_message || st.paused_reason)} New deals are not checked until this is fixed; Atlas tries again every 15 minutes.</span>
           <button class="btn btn--sm" type="button" data-act="autocheck-resume">Resume now</button>
           <button class="btn btn--sm" type="button" data-act="open-logs" data-source="auto_check">See logs</button>
           ${discordLinkHtml()}`
        : `<span><b>Daily limit reached.</b>${used} of ${cap} checks used today. New deals wait for a manual check until tomorrow, or raise the limit.</span>
           <button class="btn btn--sm" type="button" data-act="open-logs" data-source="auto_check">See logs</button>`;
    } else {
      msg.hidden = true;
      msg.innerHTML = '';
    }
  }
  async function saveAutoCheck(patch, message) {
    try {
      await saveSettings(patch, message);
      const data = await api('/api/settings/ai', { silent: true });
      state.ai = { ...(state.ai || {}), ...data };
    } catch (err) {
      /* toasted */
    }
    renderAutoCheck();
  }
  function setSwitch(el, on) {
    if (el) el.setAttribute('aria-checked', on ? 'true' : 'false');
  }
  function syncHoursState() {
    const on = $('#set-hours-on').getAttribute('aria-checked') === 'true';
    $('#set-hours-state').textContent = on ? 'Sleeping outside the hours below' : 'Scanning around the clock';
  }
  /* Settings: "Show prices in" and "eBay prices from". */
  function renderCurrencySettings(prefs) {
    const fx = fxInfo() || {};
    const codes = fx.display_currencies || ['USD', 'GBP', 'EUR', 'CAD', 'AUD', 'PLN', 'SEK', 'DKK', 'CZK', 'CHF', 'RON', 'NOK', 'HUF'];
    const sel = $('#set-currency');
    const shown = curCode(prefs && prefs.display_currency);
    sel.innerHTML = `<option value="">Each listing's own currency</option>${codes.map((c) => `<option value="${c}">${esc(CURRENCY_NAME[c] || c)} (${esc(formatMoney(12, c).replace(/[\d.,\s\u00a0\u202f']+/g, ' ').trim() || c)})</option>`).join('')}`;
    sel.value = shown;
    const row = $('#set-ebay-row');
    const ebaySel = $('#set-ebay-site');
    if (row) row.hidden = !plan().comps;
    if (ebaySel) {
      const list = fx.ebay_marketplaces || [];
      ebaySel.innerHTML = `<option value="">The listing's country</option>${list.map((m) => `<option value="${esc(m.host)}">${esc(m.label)}, ${esc(m.currency)}</option>`).join('')}`;
      ebaySel.value = String((prefs && prefs.ebay_marketplace) || '');
    }
    updateCurrencyNotes();
  }
  function updateCurrencyNotes() {
    const fx = fxInfo() || {};
    const sel = $('#set-currency');
    const note = $('#set-currency-note');
    if (note && sel) {
      const when = fx.as_of ? ` Rates are the daily reference rates of ${fx.as_of}${fx.builtin ? ' (built in, no live rates yet)' : ''}.` : '';
      note.textContent = sel.value
        ? `Prices from other currencies are converted and marked ≈. Buy buttons keep the listing's exact price.${when}`
        : 'Each listing in the currency it is listed in.';
    }
    const eNote = $('#set-ebay-note');
    const eSel = $('#set-ebay-site');
    if (eNote && eSel) {
      const m = ((fx.ebay_marketplaces || []).find((x) => x.host === eSel.value));
      eNote.textContent = m
        ? `Every eBay comp comes from ${m.host.replace(/^www\./, '')}, in ${m.currency}.`
        : "Sold prices come from the eBay site of each listing's country, in its currency.";
    }
  }
  async function saveSettings(patch, message, btn) {
    if (btn) btn.disabled = true;
    try {
      const res = await api('/api/me/settings', { method: 'PATCH', body: patch });
      applyMe({ user: res.user || state.me, mode: res.mode, ai: res.ai, tier_limits: (res.user && res.user.tier_limits) || state.limits });
      if (message) toast(message, 'good');
      return res;
    } finally {
      if (btn) btn.disabled = false;
    }
  }
  function aiFormValues() {
    if ($('#set-ai-provider').value === 'atlas') {
      /* Atlas AI has no model or base URL to pick; leave the saved bring-your-own values alone. */
      const atlasKey = $('#set-atlas-key').value.trim();
      return atlasKey ? { ai_provider: 'atlas', ai_api_key: atlasKey } : { ai_provider: 'atlas' };
    }
    const out = {
      ai_provider: $('#set-ai-provider').value,
      ai_model: $('#set-ai-model').value.trim(),
      ai_base_url: $('#set-ai-base').value.trim(),
    };
    const key = $('#set-ai-key').value.trim();
    if (key) out.ai_api_key = key;
    return out;
  }
  async function testAi(btn) {
    const out = $('#set-ai-test-out');
    out.className = 't3 sm';
    out.textContent = 'Testing';
    btn.disabled = true;
    try {
      const res = await api('/api/settings/ai/test', { method: 'POST', body: aiFormValues(), silent: true, allowFalse: true });
      const atlas = $('#set-ai-provider').value === 'atlas';
      if (res.ok) {
        out.className = 'sm';
        out.textContent = `Connected to ${atlas ? 'Atlas AI' : aiName(res.effective || {})} in ${num(res.latency_ms, 0)} ms.`;
        if (atlas) loadAtlasAi({ force: true }).catch(() => {});
      } else if (res.error === 'no_api_key') {
        out.className = 'sm warn';
        out.textContent = atlas ? (atlasTrialOn() ? 'No Atlas AI key yet. Try it, buy a pack, or paste a key first.' : 'No Atlas AI key yet. Buy a pack, or paste a key first.') : 'No key to test. Paste your key above first.';
      } else if (/^atlas_ai_/.test(String(res.error || ''))) {
        out.className = 'sm bad';
        out.textContent = errorText(res.error);
      } else {
        out.className = 'sm bad';
        out.textContent = `Could not connect: ${String(res.detail || res.error || 'no answer').slice(0, 140)}`;
      }
    } catch (err) {
      out.className = 'sm bad';
      out.textContent = errorText(err.message);
    } finally {
      btn.disabled = false;
    }
  }
  /* ------------------------------------------------------------- Atlas AI */
  /* Atlas AI is the hosted option: prepaid credits bought through secure checkout, no account.
     The key lives on the server; the browser only ever sees its hint. Bring-your-own-key stays free. */
  const ATLAS_SESSION_KEY = 'atlas_ai_session';
  function atlasState() {
    if (!state.atlasAi) state.atlasAi = { loaded: false, loading: false, status: null, unavailable: false, loadError: '', claim: null, awaitingCheckout: false, pick: '' };
    return state.atlasAi;
  }
  function atlasOffered() {
    const providers = (state.ai && state.ai.providers) || [];
    return providers.some((p) => p.id === 'atlas') && !atlasState().unavailable;
  }
  function atlasActive() {
    const prefs = (state.ai && state.ai.prefs) || {};
    const st = atlasState().status;
    return prefs.ai_provider === 'atlas' || Boolean(st && st.selected);
  }
  function atlasProviderShown() {
    const sel = $('#set-ai-provider');
    return Boolean(sel && sel.value === 'atlas');
  }
  function plural(n, word) {
    return `${Number(n).toLocaleString()} ${word}${Number(n) === 1 ? '' : 's'}`;
  }
  function packPrice(pack) {
    const cents = num(pack && pack.price_cents, 0);
    const cur = String((pack && pack.currency) || 'USD').toUpperCase();
    try {
      return new Intl.NumberFormat(undefined, { style: 'currency', currency: cur, minimumFractionDigits: cents % 100 ? 2 : 0 }).format(cents / 100);
    } catch (err) {
      return `${(cents / 100).toFixed(2)} ${cur}`;
    }
  }
  function atlasCostsText(costs) {
    const c = costs || {};
    const out = [];
    if (c.photo_check != null) out.push(`A photo check uses ${plural(c.photo_check, 'credit')}.`);
    if (c.chat != null) out.push(`A chat reply uses ${plural(c.chat, 'credit')}.`);
    if (c.chat != null && c.photo_check != null) out.push(`Each photo you add to a chat message uses ${plural(c.photo_check, 'credit')} more.`);
    if (out.length > 1) out.unshift('Credits are one balance, used in any mix.');
    return out.join(' ');
  }
  /* The same prices in one short line, for small print under the packs. */
  function atlasCostsShort(costs) {
    const c = costs || (atlasState().status && atlasState().status.costs) || {};
    if (c.photo_check == null || c.chat == null) return '';
    return `One balance, used in any mix: a photo check uses ${plural(c.photo_check, 'credit')}, a chat reply ${num(c.chat, 0).toLocaleString()}, and each photo you add to a chat ${num(c.photo_check, 0).toLocaleString()} more.`;
  }
  const atlasFine = () => `${ATLAS_FINE} ${atlasCostsShort()}`.trim();
  function atlasPacks() {
    const st = atlasState().status;
    return (st && Array.isArray(st.packs)) ? st.packs : [];
  }
  function atlasPickedPack() {
    const packs = atlasPacks();
    const a = atlasState();
    return packs.find((p) => p.id === a.pick) || packs.find((p) => p.popular) || packs[0] || null;
  }
  /* What the first button on a "no AI yet" prompt says. */
  function atlasCtaLabel() {
    const st = atlasState().status;
    if (st && st.has_key) return st.balance === 0 ? 'Refill' : 'Get credits';
    if (st && st.trial && st.trial.available) return 'Try it free';
    return 'Get credits';
  }
  /* The free trial is off unless the gateway turns it on (ATLAS_AI_TRIAL_CREDITS above 0). */
  function atlasTrialOn() {
    const st = atlasState().status;
    return Boolean(st && !st.has_key && st.trial && st.trial.available);
  }
  /* Two ways in, Atlas AI first; used wherever the app says there is no AI yet. */
  function atlasCtaHtml(opts = {}) {
    const size = opts.size === 'md' ? '' : ' btn--sm';
    const offered = atlasOffered();
    return `<button class="btn${size} btn--primary" type="button" data-act="atlas-ai-try" data-atlas-cta${offered ? '' : ' hidden'}>${esc(atlasCtaLabel())}</button>`
      + `<button class="btn${size}" type="button" data-act="atlas-ai-own-key">${offered ? 'Use my own key' : 'Add your own key'}</button>`;
  }

  /* ---- selling Atlas AI: every number here comes from /api/atlas-ai/status (packs, costs) */
  /* What a pack covers, both together: the server's own split when it sends one (pack.covers), else
     the same rule here: half the credits to photo checks, half to chat. */
  function atlasPackCovers(pack, costs) {
    const c = costs || (atlasState().status && atlasState().status.costs) || {};
    const cv = (pack && pack.covers) || {};
    let photo = Math.floor(num(cv.photo_checks != null ? cv.photo_checks : cv.photo_check, -1));
    let chat = Math.floor(num(cv.chat_replies != null ? cv.chat_replies : cv.chat, -1));
    if (photo < 0 || chat < 0) {
      const credits = num(pack && pack.credits, 0);
      const pc = num(c.photo_check, 0);
      const cc = num(c.chat, 0);
      const share = pc > 0 && cc > 0 ? credits / 2 : credits;
      photo = pc > 0 ? Math.floor(share / pc) : 0;
      chat = cc > 0 ? Math.floor(share / cc) : 0;
    }
    return { photo, chat };
  }
  /* What a pack buys, in the reseller's terms. */
  function atlasPackGets(pack, costs) {
    const { photo, chat } = atlasPackCovers(pack, costs);
    const photos = photo ? `${photo.toLocaleString()} photo check${photo === 1 ? '' : 's'}` : '';
    const chats = chat ? `${chat.toLocaleString()} chat ${chat === 1 ? 'reply' : 'replies'}` : '';
    return photos && chats ? `${photos} and ${chats}` : photos || chats;
  }
  /* How far that goes: plain division over a month, no promise about deals. */
  function atlasPackPace(pack, costs) {
    const day = Math.floor(atlasPackCovers(pack, costs).photo / 30);
    return day >= 1 ? `About ${day.toLocaleString()} photo check${day === 1 ? '' : 's'} a day for a month` : '';
  }
  /* Why take a bigger pack: only what the server's own numbers show. */
  function atlasPackEdge(pack, packs) {
    const priced = (packs || []).filter((p) => num(p.price_cents, 0) > 0 && num(p.credits, 0) > 0);
    const base = priced.slice().sort((x, y) => num(x.price_cents, 0) - num(y.price_cents, 0))[0];
    const isBase = !base || !pack || pack.id === base.id;
    if (isBase || num(pack.price_cents, 0) <= num(base.price_cents, 0) || num(pack.credits, 0) <= num(base.credits, 0)) return { base: isBase, times: '', more: 0 };
    const r = Math.round((num(pack.credits, 0) / num(base.credits, 1)) * 10) / 10;
    const sent = pack.extra_per_dollar_pct;
    const more = typeof sent === 'number' && Number.isFinite(sent)
      ? Math.round(sent)
      : Math.floor((num(pack.credits, 0) / num(pack.price_cents, 1)) / (num(base.credits, 0) / num(base.price_cents, 1)) * 100 - 100);
    return { base: false, times: r >= 1.5 ? `${Number.isInteger(r) ? r : r.toFixed(1)}x the credits` : '', more: Math.max(0, more) };
  }
  /* What every pack includes, said once under the cards. */
  function atlasEveryPack() {
    const out = [];
    if ($('#ax-pic-input')) out.push('Paste photos and screenshots into chat');
    out.push('Works the moment you pay: no account, no key');
    const st = atlasState().status || {};
    out.push(st.credits_expire === false ? 'Pay once. Credits do not expire' : 'Pay once, no subscription');
    return out;
  }
  /* The packs: cheapest first, the server's pick dressed as the pick. A card is the buy button, so one
     click goes to checkout. Credits are the headline; what they cover sits right under it. */
  function atlasPacksHtml(opts = {}) {
    const st = atlasState().status;
    const packs = atlasPacks().slice().sort((x, y) => num(x.price_cents, 0) - num(y.price_cents, 0));
    if (!packs.length) return '';
    const refill = Boolean(st && st.has_key);
    const costs = st && st.costs;
    const tick = icon('check', 14);
    const cards = packs.map((p) => {
      const cov = atlasPackCovers(p, costs);
      const edge = atlasPackEdge(p, packs);
      const pace = atlasPackPace(p, costs);
      const price = packPrice(p);
      const verb = refill ? 'Refill' : 'Buy';
      const pick = Boolean(p.popular);
      const better = edge.more >= 1 ? `${edge.more}% more per dollar` : '';
      const badge = pick ? (better ? 'Best value' : 'Our pick') : '';
      const sub = pick ? '' : edge.base ? (pace ? 'Try it for a month' : '') : better || 'Fewer refills';
      const lines = [];
      if (cov.photo) lines.push(`<b>${cov.photo.toLocaleString()} photo check${cov.photo === 1 ? '' : 's'}</b> to grade every deal before you drive`);
      if (cov.chat) lines.push(`<b>${cov.chat.toLocaleString()} chat ${cov.chat === 1 ? 'reply' : 'replies'}</b> to ask what it is worth and what to ask the seller`);
      if (pace) lines.push(esc(pace));
      const win = pick ? [edge.times, better].filter(Boolean).join(', ') : '';
      const gets = atlasPackGets(p, costs);
      return `<button type="button" class="pack pack--buy${pick ? ' pack--popular' : ''}" data-act="atlas-ai-buy" data-pack="${esc(p.id)}" data-from="${esc(opts.from || '')}" aria-label="${esc(`${verb} ${p.label || 'pack'}: ${plural(p.credits, 'credit')} for ${price}${gets ? `, ${gets}` : ''}. Opens secure checkout`)}">
        <span class="pack__top"><span class="pack__label">${esc(p.label || '')}</span>${badge ? `<span class="pack__tag">${esc(badge)}</span>` : sub ? `<span class="pack__sub">${esc(sub)}</span>` : ''}</span>
        <span class="pack__price num">${esc(price)}<small>once</small></span>
        <span class="pack__credits num">${esc(plural(p.credits, 'credit'))}</span>
        <span class="pack__list">${lines.map((l) => `<span class="pack__li">${tick}<span>${l}</span></span>`).join('')}${win ? `<span class="pack__li pack__li--win">${icon('spark', 14)}<span>${esc(win)}</span></span>` : ''}</span>
        <span class="pack__grow"></span>
        <span class="pack__cta">${verb} for ${esc(price)}</span>
      </button>`;
    }).join('');
    return `<div class="packs packs--buy" data-n="${Math.min(3, packs.length)}" role="group" aria-label="Credit packs">${cards}</div>
      <ul class="packs__all" aria-label="With every pack">${atlasEveryPack().map((t) => `<li>${tick}<span>${esc(t)}</span></li>`).join('')}</ul>`;
  }

  /* ---- Atlas AI, shown instead of described: a listing's photo gets checked in front of the person.
     Used in setup, Settings, the picker and the photo check pane. Every listing in it is an example and
     says so; the drawings are ours. */
  let demoSeq = 0;
  const DEMO_KINDS = [
    { id: 'phone', re: /\b(i ?phones?|phones?|galaxy|pixel|samsung|oneplus|android)\b/i },
    { id: 'sneaker', re: /\b(shoes?|sneakers?|jordans?|nike|dunks?|yeezys?|adidas|new balance|boots?|trainers?)\b/i },
    { id: 'gamepad', re: /\b(ps5|ps4|playstation|xbox|switch|controllers?|console|nintendo|dualsense|steam deck)\b/i },
  ];
  const DEMO_COPY = {
    phone: {
      name: 'iPhone 15 Pro 128GB', flaw: 'Cracked corner',
      bad: { say: '“Great condition, barely used”', grade: 'C', score: 58, pins: [[60, 13, 'Corner wear', 'r'], [51, 37, 'Hairline crack', 'l'], [45, 61, 'No serial number photo', 'r']], notes: 'Corner wear and a hairline crack by the camera. No serial number photo to confirm the model.', why: 'corner wear plus a hairline crack', ask: 'Can you send a close-up of the top corner and a photo of the serial number?' },
      good: { say: '“Boxed, one owner”', grade: 'A', score: 94, pins: [[60, 13, 'Clean corners', 'r'], [51, 37, 'No cracks', 'l'], [47, 69, 'Serial shown', 'r']], notes: 'Clean corners and glass, light wear only. The serial number matches the model.', why: 'Clean, boxed and the serial number is shown' },
    },
    sneaker: {
      name: 'Retro high-tops, size 10', flaw: 'Worn-down heel',
      bad: { say: '“Worn twice, like new”', grade: 'C', score: 55, pins: [[45, 76, 'Yellowed sole', 'r'], [76, 64, 'Heel drag', 'l'], [66, 34, 'No size tag photo', 'l']], notes: 'The sole has yellowed and the heel is worn down. No size tag photo to confirm the pair.', why: 'a yellowed sole plus heel drag', ask: 'Can you send a photo of the size tag and one of the heels from behind?' },
      good: { say: '“Kept in the box”', grade: 'A', score: 93, pins: [[45, 76, 'Clean sole', 'r'], [76, 64, 'No heel drag', 'l'], [66, 34, 'Size tag shown', 'l']], notes: 'Clean soles, sharp edges, no creasing. The size tag matches the box label.', why: 'Clean soles, no heel drag and the size tag is shown' },
    },
    gamepad: {
      name: 'Wireless controller', flaw: 'Worn-out stick',
      bad: { say: '“Works perfectly”', grade: 'C', score: 57, pins: [[36, 47, 'Worn left stick', 'r'], [70, 30, 'Scuffed shell', 'l'], [45, 63, 'No serial number photo', 'r']], notes: 'The left stick is worn smooth and the shell is scuffed. No serial number photo to confirm it is genuine.', why: 'a worn stick plus a scuffed shell', ask: 'Can you send a close-up of the left stick and the label on the back?' },
      good: { say: '“Used a handful of times”', grade: 'A', score: 92, pins: [[36, 47, 'Sticks like new', 'r'], [70, 30, 'Clean shell', 'l'], [45, 63, 'Label shown', 'r']], notes: 'Sticks and buttons look unworn, the shell is clean. The label on the back matches a genuine one.', why: 'Clean, barely used and the label is shown' },
    },
  };
  function demoArt(kind, flawed, uid) {
    const u = `${kind}${uid}`;
    if (kind === 'sneaker') {
      return `<svg class="aidemo__art" viewBox="0 0 320 220" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
        <defs><linearGradient id="bg${u}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#e9edf3"/><stop offset="1" stop-color="#aeb7c6"/></linearGradient>
        <linearGradient id="up${u}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#e4e7ee"/></linearGradient></defs>
        <rect width="320" height="220" fill="url(#bg${u})"/>
        <ellipse cx="160" cy="176" rx="118" ry="10" fill="#1b2030" opacity=".2"/>
        <path d="M52 150 Q50 126 86 118 L132 100 Q150 62 190 58 L232 52 Q250 50 254 70 L266 150 Z" fill="url(#up${u})"/>
        <path d="M190 58 L232 52 Q250 50 254 70 L266 150 L214 150 Q222 96 190 58 Z" fill="#e5484d"/>
        <path d="M52 150 Q50 126 86 118 L104 111 Q100 134 112 150 Z" fill="#e5484d"/>
        <path d="M118 132 L206 96" stroke="#1d2233" stroke-width="9" stroke-linecap="round"/>
        <g stroke="#1d2233" stroke-width="2.6" stroke-linecap="round"><path d="M138 100 l14 12"/><path d="M150 90 l14 12"/><path d="M162 80 l14 12"/><path d="M174 70 l14 12"/></g>
        <path d="M46 150 H268 Q274 150 272 160 Q270 172 256 172 H66 Q46 172 46 150 Z" fill="${flawed ? '#e3cf8a' : '#f7f5ee'}"/>
        <path d="M48 158 H272" stroke="${flawed ? '#b99c4a' : '#d6d2c4'}" stroke-width="2"/>
        ${flawed ? '<path d="M240 172 Q262 172 270 160 L272 152 L256 152 Q256 164 240 172 Z" fill="#8a7a52"/><path d="M120 164 h30 M170 166 h22" stroke="#b99c4a" stroke-width="2" stroke-linecap="round"/>' : ''}
      </svg>`;
    }
    if (kind === 'gamepad') {
      return `<svg class="aidemo__art" viewBox="0 0 320 220" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
        <defs><linearGradient id="bg${u}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#d6e4e3"/><stop offset="1" stop-color="#8fa9ad"/></linearGradient>
        <linearGradient id="bd${u}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#d9dde6"/></linearGradient></defs>
        <rect width="320" height="220" fill="url(#bg${u})"/>
        <ellipse cx="160" cy="186" rx="112" ry="9" fill="#12232a" opacity=".22"/>
        <path d="M84 58 Q160 44 236 58 Q262 62 270 104 L282 160 Q286 186 262 184 Q244 182 232 156 L222 136 H98 L88 156 Q76 182 58 184 Q34 186 38 160 L50 104 Q58 62 84 58 Z" fill="url(#bd${u})"/>
        <path d="M122 60 Q160 52 198 60 L204 136 H116 Z" fill="#1c2130"/>
        <circle cx="116" cy="104" r="19" fill="#2a3042"/><circle cx="116" cy="104" r="12" fill="${flawed ? '#8d93a3' : '#141826'}"/>
        <circle cx="198" cy="124" r="19" fill="#2a3042"/><circle cx="198" cy="124" r="12" fill="#141826"/>
        <path d="M82 96 h8 v-8 h8 v8 h8 v8 h-8 v8 h-8 v-8 h-8 Z" fill="#2a3042" transform="translate(-16 -22)"/>
        <circle cx="236" cy="80" r="6.5" fill="#3ecf8e"/><circle cx="252" cy="96" r="6.5" fill="#e5484d"/><circle cx="220" cy="96" r="6.5" fill="#6e8bff"/><circle cx="236" cy="112" r="6.5" fill="#f5b83d"/>
        ${flawed ? '<g stroke="#8a90a0" stroke-width="1.6" stroke-linecap="round"><path d="M214 62 l18 8"/><path d="M222 60 l14 10"/><path d="M240 66 l12 3"/></g><path d="M108 97 q8 -5 16 0" stroke="#c9ccd6" stroke-width="1.6" fill="none" stroke-linecap="round"/>' : ''}
      </svg>`;
    }
    return `<svg class="aidemo__art" viewBox="0 0 320 220" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
      <defs><linearGradient id="bg${u}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#ecdcc6"/><stop offset="1" stop-color="#b3987a"/></linearGradient>
      <linearGradient id="bd${u}" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#dfe1e6"/><stop offset=".5" stop-color="#a9acb5"/><stop offset="1" stop-color="#7c808a"/></linearGradient>
      <radialGradient id="ln${u}" cx=".35" cy=".35" r=".8"><stop offset="0" stop-color="#52607c"/><stop offset=".5" stop-color="#161b28"/><stop offset="1" stop-color="#05070c"/></radialGradient></defs>
      <rect width="320" height="220" fill="url(#bg${u})"/>
      <g stroke="#9c8263" stroke-opacity=".4" fill="none"><path d="M0 42 C80 32 200 54 320 40"/><path d="M0 112 C100 100 220 126 320 110"/><path d="M0 180 C90 172 210 192 320 178"/></g>
      <g transform="rotate(-9 160 112)">
        <rect x="121" y="36" width="88" height="164" rx="17" fill="#2b2118" opacity=".28"/>
        <rect x="116" y="30" width="88" height="164" rx="17" fill="url(#bd${u})"/>
        <rect x="119" y="33" width="82" height="158" rx="14.5" fill="none" stroke="#ffffff" stroke-opacity=".4"/>
        <rect x="123" y="37" width="42" height="44" rx="12" fill="#8f929b"/>
        <circle cx="135.500" cy="49.500" r="8" fill="url(#ln${u})"/><circle cx="152.500" cy="49.500" r="8" fill="url(#ln${u})"/><circle cx="135.500" cy="68" r="8" fill="url(#ln${u})"/>
        <circle cx="153" cy="67" r="3" fill="#f7f3d6"/>
        ${flawed ? '<path d="M189 30 Q204 30 204 46 L204 52 L199 47 Q198 37 189 34 Z" fill="#4e5058"/><path d="M196 34 l3 3 M199 40 l2 2" stroke="#d7d9de" stroke-width="1.2" stroke-linecap="round"/><path d="M168 62 l8 13 -5 9 9 15 -3 12 6 9" stroke="#f7f9fd" stroke-width="1.3" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' : '<rect x="136" y="150" width="48" height="16" rx="3" fill="#f4f1e8"/><path d="M141 155 h38 M141 160 h26" stroke="#6d7078" stroke-width="1.6" stroke-linecap="round"/>'}
      </g>
    </svg>`;
  }
  /* The Star doing the inspecting (art that ships with Atlas Cloud; where the file is missing it steps aside). */
  const demoStar = () => `<span class="aidemo__inspect" aria-hidden="true"><img class="aidemo__star" src="/static/stars/nova.svg" alt="" width="56" height="56" /><svg class="aidemo__lens" viewBox="0 0 32 32" width="30" height="30"><circle cx="13" cy="13" r="8.500" fill="#ffffff30" stroke="#fff" stroke-width="3"/><path d="M19.500 19.500 L28 28" stroke="#fff" stroke-width="3.600" stroke-linecap="round"/></svg></span>`;
  function atlasDemoHtml(opts = {}) {
    const q = String(opts.query || '').trim();
    const hit = DEMO_KINDS.find((k) => k.re.test(q));
    const kind = hit ? hit.id : 'phone';
    const copy = DEMO_COPY[kind];
    const name = hit ? q.slice(0, 60) : copy.name;
    const cur = opts.cur || displayCur() || country().cur;
    const ask = Math.max(20, Math.round(num(opts.ask, 0)) || 400);
    const fmt = (v) => formatMoney(v, cur);
    const offer = Math.max(5, Math.floor((ask * 0.75) / 10) * 10);
    const ask2 = Math.max(10, Math.round((ask * 0.95) / 5) * 5);
    const full = opts.size !== 'compact';
    const uid = ++demoSeq;
    const scene = (ex, i) => {
      const good = i === 1;
      const price = good ? ask2 : ask;
      const word = good ? 'Worth buying' : 'Look closer';
      const chat = !full ? '' : `<div class="aidemo__chat">
          <div class="aidemo__me" data-at="6"><span class="aidemo__thumb">${demoArt(kind, !good, `${uid}t${i}`)}</span><span>worth it at ${esc(fmt(price))}?</span></div>
          <div class="aidemo__ai" data-at="7"><b>Atlas AI</b><p>${good
    ? `Yes. ${esc(ex.why)}: fair at ${esc(fmt(price))}. Go get it.`
    : `Not at ${esc(fmt(price))}. With ${esc(ex.why)} I would offer about ${esc(fmt(offer))}, or skip it.`}</p></div>
          ${good ? '' : `<div class="aidemo__ai aidemo__ai--ask" data-at="8"><p><span>Ask the seller first</span>“${esc(ex.ask)}”</p><button class="btn btn--sm" type="button" data-demo-copy="${esc(ex.ask)}">${icon('copy', 14)}Copy</button></div>`}
        </div>`;
      return `<div class="aidemo__scene" data-scene="${i}"${i ? ' hidden' : ''}>
        <div class="aidemo__card">
          <div class="aidemo__photo">
            ${demoArt(kind, !good, `${uid}s${i}`)}
            <span class="aidemo__sweep" data-at="1"></span>
            ${ex.pins.map(([x, y, label, side], n) => `<span class="aidemo__pin aidemo__pin--${side}${good ? ' aidemo__pin--ok' : ''}" style="--x:${x}%;--y:${y}%" data-at="${2 + n}"><i>${good ? icon('check', 11) : ''}</i><b>${esc(label)}</b></span>`).join('')}
            ${demoStar()}
            <span class="aidemo__eg">Example</span>
            <span class="aidemo__grade" data-grade="${ex.grade}" data-at="5" aria-label="Grade ${ex.grade}">${ex.grade}</span>
          </div>
          <div class="aidemo__meta"><b>${esc(name)}</b><span>${esc(ex.say)}</span><span class="aidemo__price num">${esc(fmt(price))}</span></div>
          <div class="aidemo__result" data-grade="${ex.grade}" data-at="5"><b>${word}</b><span class="num">${ex.score}/100</span><p>${good ? `<i>Clean: go get it.</i> ${esc(ex.notes)}` : esc(ex.notes)}</p></div>
        </div>
        ${chat}
      </div>`;
    };
    return `<figure class="aidemo${full ? '' : ' aidemo--compact'}" data-demo data-keep="demo:${kind}:${ask}:${full ? 1 : 0}" data-ex="0" data-flaw="${esc(copy.flaw)}" aria-label="Example: Atlas AI checking the photos of a listing">
      ${scene(copy.bad, 0)}${scene(copy.good, 1)}
      <div class="aidemo__ctl"><button class="btn btn--sm" type="button" data-demo-replay>${icon('repeat', 14)}Replay</button><button class="btn btn--sm" type="button" data-demo-next>Watch it check another</button></div>
    </figure>`;
  }
  /* A real listing's own photo with the scan passing over it. It stops there: no grade is made up. */
  function atlasTeaserHtml(photo, caption) {
    if (!photo) return '';
    return `<figure class="aidemo aidemo--teaser"><div class="aidemo__photo"><img class="aidemo__real" src="${esc(photo)}" alt="" loading="lazy" referrerpolicy="no-referrer" /><span class="aidemo__sweep aidemo__sweep--loop"></span>${demoStar()}</div><figcaption>${esc(caption || 'Atlas AI goes over every photo for damage and signs of a fake, then grades it A to F.')}</figcaption></figure>`;
  }
  /* The moments of the example, in order: scan, three markers, the grade, then the chat. */
  const DEMO_T = [0, 350, 1500, 2100, 2700, 3500, 4600, 5500, 6800];
  function atlasDemoPlay(fig, instant) {
    (fig._timers || []).forEach(clearTimeout);
    fig._timers = [];
    const scene = fig.querySelector(`.aidemo__scene[data-scene="${fig.dataset.ex === '1' ? 1 : 0}"]`);
    if (!scene) return;
    fig.querySelectorAll('.aidemo__scene').forEach((s) => { s.hidden = s !== scene; });
    const parts = [...scene.querySelectorAll('[data-at]')];
    const still = Boolean(instant) || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    fig.classList.toggle('is-still', still);
    const set = (n) => {
      parts.forEach((p) => p.classList.toggle('is-on', Number(p.dataset.at) <= n));
      fig.dataset.phase = String(n);
      fig.dispatchEvent(new CustomEvent('demo:phase', { bubbles: true, detail: { phase: n, good: fig.dataset.ex === '1' } }));
    };
    if (still) { set(DEMO_T.length); return; }
    set(0);
    DEMO_T.forEach((t, n) => { if (n) fig._timers.push(setTimeout(() => set(n), t)); });
  }
  function atlasDemoMount(root = document) {
    $$('.aidemo__star', root).forEach((img) => {
      if (img._seen) return;
      img._seen = true;
      const drop = () => img.closest('.aidemo__inspect')?.classList.add('aidemo__inspect--plain');
      img.addEventListener('error', drop);
      if (img.complete && !img.naturalWidth) drop();
    });
    $$('[data-demo]', root).forEach((fig) => {
      if (fig._mounted) return;
      fig._mounted = true;
      fig.addEventListener('click', (e) => {
        const copy = e.target.closest('[data-demo-copy]');
        if (copy) {
          e.preventDefault();
          copyText(copy.dataset.demoCopy, 'Message');
          return;
        }
        const next = e.target.closest('[data-demo-next]');
        if (next) {
          fig.dataset.ex = fig.dataset.ex === '1' ? '0' : '1';
          next.textContent = fig.dataset.ex === '1' ? 'Back to the first one' : 'Watch it check another';
          atlasDemoPlay(fig);
          return;
        }
        if (e.target.closest('[data-demo-replay], .aidemo__photo')) atlasDemoPlay(fig);
      });
      if (!('IntersectionObserver' in window)) { atlasDemoPlay(fig); return; }
      const io = new IntersectionObserver((seen) => {
        if (!seen.some((x) => x.isIntersecting)) return;
        io.disconnect();
        atlasDemoPlay(fig);
      }, { threshold: 0.3 });
      io.observe(fig);
    });
  }
  /* The two ways it goes, side by side. The numbers are the example's own. */
  function atlasStakesHtml(opts = {}) {
    const cur = opts.cur || displayCur() || country().cur;
    const ask = Math.max(20, Math.round(num(opts.ask, 0)) || 400);
    const hit = DEMO_KINDS.find((k) => k.re.test(String(opts.query || '')));
    const flaw = DEMO_COPY[hit ? hit.id : 'phone'].flaw;
    return `<div class="aistakes" role="group" aria-label="Example: with and without a check">
      <div class="aistakes__path aistakes__path--bad">${icon('mappin', 18)}<span><b>Without a check</b>40 minute drive. ${esc(flaw)}. ${esc(formatMoney(ask, cur))} gone.</span></div>
      <div class="aistakes__path aistakes__path--good">${icon('spark', 18)}<span><b>With a check</b>Spotted in 5 seconds, from your couch.</span></div>
    </div>`;
  }
  /* What the alternatives charge. Each figure was read off the seller's own public pricing page on the
     date below: change the figure and the date together, and only from that page. */
  const ATLAS_RIVALS = {
    checked: '2026-12-11',
    scanApp: { label: 'Typical scan app', source: 'underpricedai.com/pricing', plan: 'its 1,000-scan plan', usd: 98.99, scans: 1000 },
  };
  function atlasCompareHtml() {
    const st = atlasState().status;
    const packs = atlasPacks().slice().sort((x, y) => num(x.price_cents, 0) - num(y.price_cents, 0));
    const p = packs[0];
    if (!p) return '';
    const cov = atlasPackCovers(p, st && st.costs);
    const usd = String(p.currency || 'usd').toLowerCase() === 'usd';
    const rival = ATLAS_RIVALS.scanApp;
    const mine = cov.photo > 0 ? (num(p.price_cents, 0) / 100) * (rival.scans / cov.photo) : 0;
    const exact = cov.photo === rival.scans;
    const priced = usd && mine > 0 && mine < rival.usd;
    const d = ATLAS_RIVALS.checked.split('-').map(Number);
    const when = new Date(d[0], d[1] - 1, d[2]).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
    const myPrice = exact ? packPrice(p) : formatMoney(Math.ceil(mine * 100) / 100, 'USD');
    const steps = ['Make an account', 'Add a card', 'Create an API key', 'Pick a model', 'Paste it in'];
    return `<figure class="aicmp">
      <figcaption>${priced ? `What ${rival.scans.toLocaleString()} photo checks cost` : 'Three ways to get AI on a listing'}</figcaption>
      <div class="aicmp__row"><div class="aicmp__who"><b>${esc(rival.label)}</b><span>A subscription, in a separate app</span></div>${priced ? `<div class="aicmp__bar"><i style="width:100%"></i></div><div class="aicmp__cost"><b class="num">${esc(formatMoney(rival.usd, 'USD'))}</b><span>every month</span></div>` : ''}</div>
      <div class="aicmp__row"><div class="aicmp__who"><b>Your own AI key</b><span>Free to plug in. You set it up and pay your provider as you go</span></div><ol class="aicmp__steps">${steps.map((s) => `<li>${esc(s)}</li>`).join('')}</ol></div>
      <div class="aicmp__row aicmp__row--us"><div class="aicmp__who"><b>Atlas AI</b><span>One click, built into Atlas. Built for flipping</span></div>${priced ? `<div class="aicmp__bar"><i style="width:${Math.max(3, Math.round((mine / rival.usd) * 100))}%"></i></div><div class="aicmp__cost"><b class="num">${esc(myPrice)}</b><span>once${exact && cov.chat ? `, with ${cov.chat.toLocaleString()} chat replies` : ''}</span></div>` : '<div class="aicmp__cost"><span>Pay once</span></div>'}</div>
      ${priced ? `<p class="aicmp__src">Scan app price from ${esc(rival.source)} (${esc(rival.plan)}), checked ${esc(when)}. Its scans price and list items, a different job from a photo check.</p>` : ''}
    </figure>`;
  }
  /* "Bought on the website? Paste your key": a first-class way in, right beside the packs. */
  function atlasPasteHtml(from) {
    return `<div class="aipaste" data-atlas-paste data-keep="paste:${esc(from || '')}" data-from="${esc(from || '')}">
      <button class="btn aipaste__open" type="button" data-act="atlas-ai-paste-open" aria-expanded="false">${icon('key', 16)}Bought on the website? Paste your key</button>
      <div class="aipaste__form" hidden>
        <label class="field">Atlas AI key<span class="inputgroup"><input class="input mono" type="password" data-atlas-paste-input autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="atl_ai_..." /><button class="btn btn--primary" type="button" data-act="atlas-ai-paste-add">Add</button></span></label>
        <div class="aipaste__msg" role="alert"></div>
      </div>
    </div>`;
  }
  const ATLAS_FINE = 'Secure checkout opens in a new tab. Pay once: no subscription, no account. Credits land here by themselves.';
  /* The whole offer for a place that has room: the product shown, the packs, the key box, the small print. */
  function atlasPitchHtml(opts = {}) {
    const a = atlasState();
    const st = a.status;
    const packs = atlasPacks();
    const has = Boolean(st && st.has_key);
    const msg = atlasMsg();
    const note = msg ? `<div class="aiplan__msg${msg.tone ? ` aiplan__msg--${msg.tone}` : ''}" role="status">${msg.html}</div>` : '';
    const from = esc(opts.from || '');
    const keep = `${opts.photo ? ` data-photo="${esc(opts.photo)}"` : ''}${opts.item ? ` data-item="${esc(opts.item)}"` : ''}${opts.ask ? ` data-ask="${esc(opts.ask)}"` : ''}`;
    if (!packs.length) {
      const why = !a.loaded || (a.loading && !st) ? 'Checking the packs' : a.unavailable ? 'Atlas AI is not available on this server yet.' : 'Credit packs are not on sale right now.';
      return `<div class="aipitch" data-atlas-pitch data-from="${from}"${keep}>${note}<p class="aipitch__line">${note ? '' : esc(why)}${a.loaded ? ' Using your own key from another provider stays free.' : ''}</p>${a.loaded && !has ? atlasPasteHtml(opts.from) : ''}</div>`;
    }
    const show = has || opts.example === false ? '' : opts.photo ? atlasTeaserHtml(opts.photo) : atlasDemoHtml({ size: 'compact', query: opts.item, ask: opts.ask });
    return `<div class="aipitch" data-atlas-pitch data-from="${from}"${opts.example === false ? ' data-example="0"' : ''}${keep}>
      ${note}
      ${show}
      ${has ? '<p class="aipitch__line">A refill adds to what you have left.</p>' : ''}
      ${atlasPacksHtml({ from: opts.from })}
      ${has ? '' : atlasPasteHtml(opts.from)}
      <p class="aipitch__fine">${esc(atlasFine())}</p>
    </div>`;
  }
  /* Put new HTML in a host without restarting what is playing or losing what was typed: nodes marked
     data-keep (the demo, the key box) are carried over when the new HTML has the same one. */
  function atlasSwap(host, html) {
    if (host._html === html) return false;
    const kept = new Map($$('[data-keep]', host).map((n) => [n.dataset.keep, n]));
    host.innerHTML = html;
    host._html = html;
    $$('[data-keep]', host).forEach((n) => {
      const old = kept.get(n.dataset.keep);
      if (old) n.replaceWith(old);
    });
    hydrateIcons(host);
    atlasDemoMount(host);
    return true;
  }
  /* A short refill for a small place (a chat note): the picked pack in one click, the rest one tap away. */
  function atlasRefillHtml(opts = {}) {
    const pack = atlasPickedPack();
    const from = esc(opts.from || '');
    if (!pack) return `<button class="btn btn--sm btn--primary" type="button" data-act="atlas-ai-refill" data-from="${from}">Refill</button>`;
    const others = atlasPacks().length > 1;
    return `<button class="btn btn--sm btn--primary" type="button" data-act="atlas-ai-buy" data-pack="${esc(pack.id)}" data-from="${from}" title="${esc(atlasPackGets(pack))}">Refill ${esc(plural(pack.credits, 'credit'))} for ${esc(packPrice(pack))}</button>`
      + (others ? `<button class="btn btn--sm" type="button" data-act="atlas-ai-refill" data-from="${from}">Other packs</button>` : '');
  }
  /* What the person was doing when they went to pay, so the app can pick it up again afterwards, in
     this tab or in the one checkout returns to. Kept two hours. */
  const ATLAS_INTENT_KEY = 'atlas_ai_intent';
  function atlasSetIntent(from) {
    const [kind, id] = String(from || '').split(':');
    const input = $('#ax-composer-input');
    lsSet(ATLAS_INTENT_KEY, JSON.stringify({ kind: kind || 'settings', id: id || '', tab: state.tab, text: input ? String(input.value || '').slice(0, 4000) : '', ts: Date.now() }));
  }
  function atlasIntent(take) {
    let out = null;
    try { out = JSON.parse(lsGet(ATLAS_INTENT_KEY, '') || 'null'); } catch (err) { out = null; }
    if (take) lsSet(ATLAS_INTENT_KEY, '');
    if (!out || typeof out !== 'object' || Date.now() - num(out.ts, 0) > 2 * 3600 * 1000) return null;
    return out;
  }

  async function loadAtlasAi(opts = {}) {
    const a = atlasState();
    if (a.loading && !opts.force) return a.status;
    a.loading = true;
    if (!a.loaded) renderAtlasAi();
    try {
      const res = await api('/api/atlas-ai/status', { silent: true });
      a.status = res;
      a.unavailable = false;
      a.loadError = '';
      const pend = res && res.pending_checkout;
      if (pend && pend.session_id && !a.watch && !(a.claim && a.claim.phase === 'pending')) {
        atlasWatchCheckout(String(pend.session_id), { quiet: true, limit: Math.max(60000, (30 * 60 - num(pend.age_sec, 0)) * 1000) });
      }
    } catch (err) {
      if (err.status === 404) a.unavailable = true;
      else a.loadError = err.message || 'network';
    } finally {
      a.loading = false;
      a.loaded = true;
    }
    renderAtlasAi();
    renderAiStatus();
    renderAtlasBadges();
    renderAtlasPitches();
    return a.status;
  }
  let atlasRefreshTimer = 0;
  /* After a chat turn or a photo check, the balance moves; refresh it quietly. */
  function refreshAtlasAi() {
    if (!atlasActive()) return;
    clearTimeout(atlasRefreshTimer);
    atlasRefreshTimer = setTimeout(() => loadAtlasAi({ force: true }).catch(() => {}), 800);
  }

  /* Show the Atlas AI panel or the bring-your-own-key rows, by what the provider select says. */
  function syncAiProviderRows(prov) {
    const atlas = prov === 'atlas';
    $$('.setsec[data-sec="ai"] [data-byok]').forEach((el) => { el.hidden = atlas; });
    const panel = $('#set-atlas-ai');
    if (panel) panel.hidden = !atlas;
    /* One primary per view: with Atlas AI showing, buying is the main action and Save steps back. */
    const save = $('.setsec[data-sec="ai"] [data-act="save-ai"]');
    if (save) save.classList.toggle('btn--primary', !(atlas && !$('#set-atlas-buy').hidden));
    if (atlas) {
      renderAtlasAi();
      if (!atlasState().loaded && !atlasState().loading) loadAtlasAi().catch(() => {});
    }
  }

  /* Where a buyer gets their key back: the address the server gives, else the Atlas AI page. */
  function atlasFindKeyHtml() {
    const st = atlasState().status || {};
    /* An empty find_key_url means purchases cannot be looked up: no link. Older servers send no field at all. */
    const known = Object.prototype.hasOwnProperty.call(st, 'find_key_url');
    const url = (known ? [st.find_key_url] : [st.recover_url, st.buy_url]).find((u) => /^https?:\/\//i.test(String(u || '')));
    return url ? `<a class="btn btn--sm" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Find my key</a>` : '';
  }
  function atlasMsg() {
    const a = atlasState();
    const st = a.status;
    const c = a.claim;
    if (c && c.phase === 'pending' && c.handoff) return { html: '<span class="mini-spin" aria-hidden="true"></span><span><b>Adding the key you bought on the website</b> This takes a few seconds.</span>' };
    if (c && c.phase === 'ask') return { tone: 'warn', html: `<span><b>This Atlas already has an Atlas AI key${st && st.key_hint ? ` (${esc(st.key_hint)})` : ''}.</b> Switch to the one you just bought? Credits on the current key stay on that key.</span><button class="btn btn--sm btn--primary" type="button" data-act="atlas-ai-handoff-replace">Use the new key</button><button class="btn btn--sm" type="button" data-act="atlas-ai-handoff-keep">Keep my current key</button>` };
    if (c && c.phase === 'pending') return { html: `<span class="mini-spin" aria-hidden="true"></span><span><b>${c.adding ? 'Payment received, adding your credits' : 'Confirming your payment'}</b> ${c.adding ? 'This page keeps checking.' : 'This usually takes a few seconds.'}</span>` };
    if (c && c.phase === 'done') return { html: `<span><b>You're set${c.added ? `: ${esc(plural(c.added, 'credit'))} added.` : '.'}</b> ${c.kept ? 'Your own key is still the one in use. Pick Atlas AI as the provider to use the credits.' : 'Chat and photo checks now use Atlas AI.'}</span>` };
    if (c && c.phase === 'slow') return { tone: 'warn', html: `<span><b>Your credits are taking longer than usual.</b> ${c.stopped ? 'Press Check again, or paste the key from your receipt below.' : 'This page keeps checking. You can also paste the key from your receipt below.'}</span><button class="btn btn--sm" type="button" data-act="atlas-ai-claim-retry">Check again</button>${atlasFindKeyHtml()}` };
    if (c && c.phase === 'failed') {
      const text = c.code === 'request_failed_404' ? 'This Atlas cannot collect Atlas AI payments yet. If you were charged, the key is on the Atlas AI page you paid from.' : errorText(c.code);
      return { tone: 'bad', html: `<span>${esc(text)} If you paid, your key is safe: find it again, then paste it below.</span>${c.code === 'request_failed_404' || c.code === 'atlas_ai_handoff_invalid' ? '' : '<button class="btn btn--sm" type="button" data-act="atlas-ai-claim-retry">Try again</button>'}${atlasFindKeyHtml()}` };
    }
    if (a.unavailable) return { html: '<span>Atlas AI is not available on this server yet. Paste a key you already have, or pick another provider and use your own key.</span>' };
    if (a.loadError && !st) return { tone: 'bad', html: '<span>Could not load your Atlas AI credits.</span><button class="btn btn--sm" type="button" data-act="atlas-ai-reload">Retry</button>' };
    if (!st) return null;
    if (a.awaitingCheckout) return { html: '<span class="mini-spin" aria-hidden="true"></span><span><b>Finish paying in the checkout tab.</b> Your credits show up here by themselves.</span><button class="btn btn--sm" type="button" data-act="atlas-ai-reload">Check now</button>' };
    if (st.has_key && st.reachable === false) return { tone: 'warn', html: `<span>${esc(errorText(st.error && /^atlas_ai_/.test(st.error) ? st.error : 'atlas_ai_unreachable'))}</span><button class="btn btn--sm" type="button" data-act="atlas-ai-reload">Retry</button>` };
    if (st.error) return { tone: 'bad', html: `<span>${esc(errorText(st.error))}</span>` };
    if (st.has_key && st.on_hold) return { tone: 'warn', html: '<span>These credits are on hold while a payment is reviewed. Contact support with your payment receipt, or switch to your own key meanwhile.</span>' };
    if (st.has_key && st.balance === 0) return { tone: 'warn', html: '<span>You are out of credits. Pick a pack to refill, or switch to your own key.</span>' };
    return null;
  }

  function renderAtlasAi() {
    const panel = $('#set-atlas-ai');
    if (!panel) return;
    const a = atlasState();
    const st = a.status;
    const bal = $('#set-atlas-balance');
    const sub = $('#set-atlas-sub');
    if (a.unavailable) {
      bal.textContent = 'Atlas AI';
      sub.textContent = 'Hosted AI with prepaid credits.';
    } else if (!st) {
      bal.textContent = a.loadError ? 'Atlas AI' : 'Checking your credits';
      sub.textContent = 'Hosted by Atlas. Pay once per pack, no account needed.';
    } else if (!st.has_key) {
      bal.textContent = 'No credits yet';
      sub.textContent = 'Built for flipping. Pay once per pack, no account, no key to set up.';
    } else if (st.balance == null) {
      bal.textContent = 'Balance unavailable';
      sub.textContent = 'Your key is saved.';
    } else {
      bal.textContent = plural(st.balance, 'credit');
      sub.textContent = st.balance === 0 ? 'Out of credits.' : st.costs && st.balance < st.costs.chat ? 'Below the chat price. You can still use remaining credits for photo checks.' : st.low ? 'Running low. A refill adds to what is left.' : 'Ready for chat and photo checks.';
    }
    bal.classList.toggle('warn', Boolean(st && st.has_key && st.balance === 0));
    $('#set-atlas-keyhint').textContent = st && st.has_key && st.key_hint ? `Key ${st.key_hint}` : '';

    const msg = atlasMsg();
    const box = $('#set-atlas-msg');
    box.hidden = !msg;
    box.className = `aiplan__msg${msg && msg.tone ? ` aiplan__msg--${msg.tone}` : ''}`;
    box.innerHTML = msg ? msg.html : '';

    const packs = atlasPacks();
    const buy = $('#set-atlas-buy');
    buy.hidden = a.unavailable || !packs.length;
    const save = $('.setsec[data-sec="ai"] [data-act="save-ai"]');
    if (save && !panel.hidden) save.classList.toggle('btn--primary', buy.hidden);
    const pitch = $('#set-atlas-pitch');
    if (packs.length) {
      /* Before the first pack: show what a photo check gives back, and why it pays for itself. */
      const showPitch = !st.has_key;
      if (pitch && pitch.dataset.sig !== String(showPitch)) {
        atlasSwap(pitch, showPitch ? atlasDemoHtml({ size: 'compact' }) : '');
        pitch.dataset.sig = String(showPitch);
      }
      if (pitch) pitch.hidden = !showPitch;
      /* Each pack is its own buy button. Redrawn only when something changed, so focus stays put. */
      const host = $('#set-atlas-packs');
      atlasSwap(host, atlasPacksHtml({ from: 'settings' }));
      $('#set-atlas-costs').textContent = atlasCostsText(st && st.costs);
      $('#set-atlas-get-note').textContent = ATLAS_FINE;
    } else if (pitch) {
      pitch.hidden = true;
    }
    const trial = st && st.trial;
    const showTrial = Boolean(st && !st.has_key && trial && trial.available);
    $('#set-atlas-trial-row').hidden = !showTrial;
    if (showTrial) $('#set-atlas-trial-note').textContent = trial.credits ? `${plural(trial.credits, 'credit')} to try it. No card needed.` : 'A few credits to try it. No card needed.';
    const paste = $('#set-atlas-paste');
    if (paste && st && st.has_key) paste.querySelector('summary').textContent = 'Use a different key';
    else if (paste) paste.querySelector('summary').textContent = 'Bought on the website? Paste your key';
    /* A payment that is slow to land: the key box is open and waiting. */
    if (paste && a.claim && (a.claim.phase === 'slow' || a.claim.phase === 'failed')) paste.open = true;
    if (paste && (a.unavailable || (st && !packs.length && !showTrial && !st.has_key))) paste.open = true;
  }
  /* Every other place that shows the offer (the picker, the photo check pane, setup) follows the same state. */
  function renderAtlasPitches() {
    renderAtlasPicker();
    $$('[data-atlas-pitch]').forEach((el) => {
      if (el.closest('#atlas-picker')) return;
      const html = atlasPitchHtml({ from: el.dataset.from || '', example: el.dataset.example === '0' ? false : undefined, item: el.dataset.item || '', ask: el.dataset.ask || '', photo: el.dataset.photo || '' });
      if (el._html === html) return;
      const tmp = document.createElement('div');
      tmp.innerHTML = html;
      const next = tmp.firstElementChild;
      const kept = new Map($$('[data-keep]', el).map((n) => [n.dataset.keep, n]));
      $$('[data-keep]', next).forEach((n) => { const old = kept.get(n.dataset.keep); if (old) n.replaceWith(old); });
      next._html = html;
      el.replaceWith(next);
      atlasDemoMount(next);
    });
    $('#atlas-welcome')?.dispatchEvent(new Event('catalog'));
  }

  /* The quiet balance beside the chat model picker, and every "Try it free" button. */
  function renderAtlasBadges() {
    const a = atlasState();
    const st = a.status;
    const tag = $('#ax-ai-credits');
    if (tag) {
      const show = Boolean(atlasActive() && st && st.has_key && st.balance != null && !a.unavailable);
      tag.hidden = !show;
      if (show) {
        const zero = st.balance === 0;
        const short = st.costs && st.balance < st.costs.chat;
        tag.classList.toggle('tag--warn', zero || Boolean(short));
        tag.textContent = zero ? 'Refill' : (short || st.low) ? `${Number(st.balance).toLocaleString()} left, refill` : plural(st.balance, 'credit');
        tag.title = zero ? 'Out of Atlas AI credits. Open the packs.' : short ? 'Refill for chat. Remaining credits can still cover photos.' : st.low ? 'Atlas AI credits are running low. Open the packs.' : 'Atlas AI credits. Press to see packs.';
        tag.setAttribute('aria-label', zero ? 'Out of Atlas AI credits. Refill' : `${plural(st.balance, 'Atlas AI credit')} left. Open the packs`);
      }
    }
    const offered = atlasOffered();
    $$('[data-atlas-cta]').forEach((b) => {
      b.hidden = !offered;
      b.textContent = atlasCtaLabel();
    });
    $$('[data-act="atlas-ai-own-key"]').forEach((b) => { b.textContent = offered ? 'Use my own key' : 'Add your own key'; });
    emit('atlas:ai-status', { status: st, active: atlasActive() });
  }

  /* Pull the AI settings again after Atlas AI changed them on the server. */
  async function reloadAi() {
    try {
      const data = await api('/api/settings/ai', { silent: true });
      state.ai = { ...(state.ai || {}), ...data };
    } catch (err) {
      /* keep the last copy */
    }
    if (state.tab === 'settings' && state.settingsSec === 'ai' && !dirtySecs.has('ai')) fillSettings('ai');
    /* The Deals first-run hero offers AI setup until a model is configured; redraw it once one is. */
    if (state.tab === 'deals') renderDeals();
    renderSub();
    emit('atlas:me', { me: state.me, ai: state.ai });
    renderAtlasBadges();
  }
  /* Credits arrived (trial, claim, pasted key): make Atlas AI the provider if it is not already.
     Someone who set up their own key on purpose keeps it; the answer says whether Atlas AI is now in use. */
  async function selectAtlasAfter(res, opts = {}) {
    if (res && res.selected) {
      await reloadAi();
      return true;
    }
    const eff = (state.ai && state.ai.effective) || {};
    if (opts.respectOwn && eff.configured && eff.provider !== 'atlas' && eff.source === 'user') {
      await reloadAi();
      return false;
    }
    try {
      await saveSettings({ ai_provider: 'atlas' });
    } catch (err) {
      /* toasted */
    }
    dirtySecs.delete('ai');
    await reloadAi();
    return true;
  }

  /* One click on a pack goes straight to its checkout page: no confirm step, no form. */
  async function atlasCheckout(btn, pack = atlasPickedPack(), opts = {}) {
    if (!pack) return;
    const group = btn.closest('.packs');
    const buttons = group ? $$('button', group) : [btn];
    buttons.forEach((b) => { b.disabled = true; });
    /* Open the tab inside the click so pop-up blockers allow it, then point it at checkout. */
    let win = null;
    try {
      win = window.open('', '_blank');
      if (win) win.document.write('<title>Opening secure checkout</title><p style="font:15px system-ui;padding:24px">Opening secure checkout</p>');
    } catch (err) {
      /* fall back to this tab */
    }
    atlasSetIntent(opts.from || btn.dataset.from || '');
    try {
      const res = await api('/api/atlas-ai/checkout', { method: 'POST', body: { pack_id: pack.id }, silent: true });
      if (!res.url || !/^https?:\/\//i.test(String(res.url))) throw new ApiError('atlas_ai_checkout_failed', 500);
      if (win && !win.closed) {
        try { win.opener = null; } catch (err) { /* ignore */ }
        win.location.href = res.url;
        atlasState().claim = null;
        clearTimeout(atlasWatchTimer);
        atlasWatchCheckout(String(res.session_id || ''));
        renderAtlasAi();
        renderAtlasPitches();
      } else {
        location.href = res.url;
      }
    } catch (err) {
      if (win && !win.closed) win.close();
      atlasIntent(true);
      const message = err.status === 404 ? 'Buying Atlas AI credits is not available on this server yet.' : errorText(err.message);
      const alert = btn.closest('dialog')?.querySelector('[role=alert]:not(.aipaste__msg)');
      if (alert) alert.textContent = message;
      else toast(message, 'bad');
    } finally {
      buttons.forEach((b) => { if (b.isConnected) b.disabled = false; });
    }
  }
  /* While a checkout tab is open, this tab keeps an eye out for the credits (slower each time, not
     while hidden, at most twenty minutes), so paying in the other tab and switching back needs no refresh. */
  const ATLAS_WATCH_MS = 20 * 60 * 1000;
  let atlasWatchTimer = 0;
  function atlasWatchCheckout(sessionId, opts = {}) {
    const a = atlasState();
    const st = a.status || {};
    a.watch = { started: Date.now(), n: 0, before: st.has_key && st.balance != null ? num(st.balance, 0) : -1, sessionId: sessionId || '', busy: false, quiet: Boolean(opts.quiet), limit: opts.limit || ATLAS_WATCH_MS };
    if (!a.watch.quiet) a.awaitingCheckout = true;
    atlasWatchNext();
  }
  function atlasWatchNext() {
    clearTimeout(atlasWatchTimer);
    const w = atlasState().watch;
    if (!w) return;
    /* Slower each time; a checkout nobody is looking at is checked less often still. */
    const delay = w.quiet ? Math.min(30000, Math.round(6000 * Math.pow(1.3, w.n))) : Math.min(15000, Math.round(2500 * Math.pow(1.3, w.n)));
    atlasWatchTimer = setTimeout(atlasWatchTick, delay);
  }
  async function atlasWatchTick() {
    const a = atlasState();
    const w = a.watch;
    if (!w || w.busy) return;
    clearTimeout(atlasWatchTimer);
    if (Date.now() - w.started > w.limit) {
      a.watch = null;
      a.awaitingCheckout = false;
      renderAtlasAi();
      renderAtlasPitches();
      return;
    }
    if (document.hidden) return; /* the visibility listener calls back in */
    w.busy = true;
    w.n += 1;
    let res = null;
    let claimed = false;
    try {
      if (w.sessionId) {
        try {
          res = await api('/api/atlas-ai/claim', { method: 'POST', body: { session_id: w.sessionId }, silent: true });
          claimed = true;
        } catch (err) {
          if (err.message !== 'atlas_ai_payment_pending' && err.message !== 'network') w.sessionId = '';
        }
      }
      if (!res) {
        res = await api('/api/atlas-ai/status?refresh=1', { silent: true });
        const pend = res && res.pending_checkout;
        if (!w.sessionId && pend && pend.session_id) w.sessionId = String(pend.session_id);
      }
    } catch (err) {
      res = null;
    }
    w.busy = false;
    if (a.watch !== w) return;
    const paid = Boolean(res && res.has_key && res.balance != null && (claimed || num(res.balance, 0) > w.before));
    if (res && (paid || !a.status || a.status.has_key === res.has_key)) a.status = res;
    if (!paid) {
      atlasWatchNext();
      return;
    }
    a.watch = null;
    a.awaitingCheckout = false;
    a.loaded = true;
    const added = num(res.credits_added, 0) || (w.before >= 0 ? num(res.balance, 0) - w.before : num(res.balance, 0));
    a.claim = { phase: 'done', added };
    try { sessionStorage.removeItem(ATLAS_SESSION_KEY); } catch (err) { /* ignore */ }
    a.claim.kept = !(await selectAtlasAfter(res, { respectOwn: true }));
    renderAtlasAi();
    renderAiStatus();
    renderAtlasBadges();
    await atlasAfterCredits(added);
  }
  /* Credits just arrived (claimed in this tab, or seen from the tab that opened checkout): say so once,
     then pick up what the person was doing: the setup step, the chat message, or the photo check they asked for. */
  async function atlasAfterCredits(added) {
    const a = atlasState();
    const st = a.status || {};
    const n = num(added, 0);
    const inSetup = Boolean($('#atlas-welcome'));
    const kept = Boolean(a.claim && a.claim.kept);
    if (!inSetup) toast(`You're set: ${n ? `${plural(n, 'credit')} added` : st.balance != null ? `${plural(st.balance, 'credit')} ready` : 'your credits are ready'}.${kept ? ' Your own key is still the one in use.' : ''}`, 'good');
    const intent = atlasIntent(true);
    closeAtlasPicker();
    renderAtlasPitches();
    if (!intent || inSetup) return;
    const AUI = window.AtlasAgentUI || {};
    const input = $('#ax-composer-input');
    if (input && intent.text && !input.value) {
      input.value = intent.text;
      input.dispatchEvent(new Event('input', { bubbles: true }));
    }
    if (intent.kind === 'verify' && intent.id && aiReady() && AUI.runVerify) AUI.runVerify(intent.id);
    else if (intent.kind === 'chat' && AUI.focusChat) AUI.focusChat();
  }

  async function atlasTrial(btn) {
    if (btn) btn.disabled = true;
    try {
      const res = await api('/api/atlas-ai/trial', { method: 'POST', silent: true });
      atlasState().status = res;
      renderAtlasAi();
      await selectAtlasAfter(res);
      const n = num(res.balance, 0) || num(res.trial && res.trial.credits, 0);
      toast(n ? `${plural(n, 'credit')} added. Ask Atlas anything.` : 'Credits added. Ask Atlas anything.', 'good');
    } catch (err) {
      toast(err.status === 404 ? 'That is not available on this server yet.' : errorText(err.message), 'bad');
      loadAtlasAi({ force: true }).catch(() => {});
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  /* A key bought on the website. The paste is tidied (spaces, quotes, line breaks, a label in front),
     checked with the server before anything is saved, then stored and made the provider. The saved key
     is never shown back: only the hint the server returns. `say(text, tone, extraHtml)` reports in place. */
  function atlasKeyFrom(raw) {
    const typed = String(raw || '').replace(/[\s"'`\u201c\u201d\u2018\u2019<>]+/g, '');
    const m = typed.match(/atl_ai_[A-Za-z0-9_-]+/);
    return { key: m ? m[0] : '', typed };
  }
  async function atlasUseKey(raw, ui = {}) {
    const say = ui.say || ((text, tone) => { if (tone !== 'busy') toast(text, tone === 'good' ? 'good' : 'bad'); });
    const { key, typed } = atlasKeyFrom(raw);
    if (!typed) {
      say('Paste your key first.', 'bad');
      return false;
    }
    if (!key) {
      const other = /^sk-or-/.test(typed) ? 'an OpenRouter' : /^sk-ant-/.test(typed) ? 'an Anthropic' : /^sk-/.test(typed) ? 'an OpenAI' : /^AIza/.test(typed) ? 'a Google' : /^xai-/.test(typed) ? 'an xAI' : '';
      say(`${other ? `That is ${other} key, not an Atlas AI key` : 'That is not an Atlas AI key'}. Atlas AI keys start with atl_ai_. A key from another provider goes under “Use my own key”.`, 'bad');
      return false;
    }
    say('Checking your key', 'busy');
    const failed = (code) => {
      if (code === 'atlas_ai_key_format') say('That is not an Atlas AI key. Atlas AI keys start with atl_ai_. A key from another provider goes under “Use my own key”.', 'bad');
      else if (code === 'atlas_ai_key_invalid') say('Atlas AI does not recognise that key. Check that you copied all of it.', 'bad', atlasFindKeyHtml());
      else if (code === 'atlas_ai_key_on_hold' || code === 'atlas_ai_key_blocked') say('That key is blocked while a payment on it is in dispute. It works again once that is settled.', 'bad');
      else if (code === 'atlas_ai_unreachable' || code === 'atlas_ai_rate_limited' || code === 'network') say('Could not reach Atlas AI to check the key. Nothing was changed.', 'warn', '<button class="btn btn--sm" type="button" data-act="atlas-ai-paste-add">Retry</button>');
      else say(errorText(code), 'bad', atlasFindKeyHtml());
      return false;
    };
    let res = null;
    let unchecked = false;
    try {
      /* One call: the server cleans the key, checks it with Atlas AI and stores it. */
      res = await api('/api/atlas-ai/key', { method: 'POST', body: { key }, silent: true });
      unchecked = res.verified === false;
      atlasState().status = res;
      atlasState().loaded = true;
      await selectAtlasAfter(res, {});
      await loadAtlasAi({ force: true }).catch(() => {});
    } catch (err) {
      if (err.status !== 404 && err.status !== 405) return failed(err.message);
      /* A server from before that route: check the key, then save it with the provider. */
      try {
        res = await api('/api/settings/ai/test', { method: 'POST', body: { ai_provider: 'atlas', ai_api_key: key }, silent: true, allowFalse: true });
      } catch (e2) {
        res = { ok: false, error: e2.message === 'network' ? 'atlas_ai_unreachable' : e2.message };
      }
      if (!res || !res.ok) return failed((res && res.error) || 'atlas_ai_unreachable');
      try {
        const saved = await api('/api/me/settings', { method: 'PATCH', body: { ai_provider: 'atlas', ai_api_key: key }, silent: true });
        applyMe({ user: saved.user || state.me, mode: saved.mode, ai: saved.ai, tier_limits: (saved.user && saved.user.tier_limits) || state.limits });
        dirtySecs.delete('ai');
        await reloadAi();
        await loadAtlasAi({ force: true });
      } catch (e3) {
        say(errorText(e3.message), 'bad');
        return false;
      }
    }
    const a = atlasState();
    const st = a.status || {};
    const bal = st.balance != null ? num(st.balance, 0) : num(res.balance, 0);
    a.claim = { phase: 'done', added: 0 };
    say(unchecked ? `Key saved${st.key_hint ? ` (${st.key_hint})` : ''}. Atlas AI could not be reached to check it, so your balance shows as soon as it can.` : `You're set: ${plural(bal, 'credit')}.${st.key_hint ? ` Key ${st.key_hint}.` : ''}`, 'good');
    renderAtlasAi();
    renderAiStatus();
    renderAtlasBadges();
    return true;
  }
  function atlasPasteOpen(btn) {
    const box = btn.closest('[data-atlas-paste]');
    const form = box && box.querySelector('.aipaste__form');
    if (!form) return;
    form.hidden = !form.hidden;
    btn.setAttribute('aria-expanded', String(!form.hidden));
    if (!form.hidden) box.querySelector('[data-atlas-paste-input]').focus();
  }
  async function atlasPasteAdd(el) {
    const box = el.closest('[data-atlas-paste]');
    if (!box || box._busy) return;
    const input = box.querySelector('[data-atlas-paste-input]');
    const msg = box.querySelector('.aipaste__msg');
    const add = box.querySelector('.inputgroup [data-act="atlas-ai-paste-add"]');
    const say = (text, tone, extra) => {
      msg.className = `aipaste__msg${tone ? ` aipaste__msg--${tone}` : ''}`;
      msg.innerHTML = `${tone === 'busy' ? '<span class="mini-spin" aria-hidden="true"></span>' : ''}<span>${esc(text)}</span>${extra || ''}`;
      if (tone !== 'busy' && msg.scrollIntoView) msg.scrollIntoView({ block: 'center' });
    };
    const from = box.dataset.from || '';
    box._busy = true;
    if (add) add.disabled = true;
    const ok = await atlasUseKey(input.value, { say });
    box._busy = false;
    if (add && add.isConnected) add.disabled = false;
    if (!ok) {
      if (input.isConnected) input.focus();
      return;
    }
    input.value = '';
    if (from && !$('#atlas-welcome')) atlasSetIntent(from);
    const setup = $('#atlas-welcome');
    await atlasAfterCredits(0);
    if (setup) setup.dispatchEvent(new Event('atlas-key'));
  }
  /* Settings keeps its own key box (same check, same messages). */
  async function atlasSaveKey(btn) {
    const input = $('#set-atlas-key');
    const out = $('#set-atlas-key-msg');
    const say = (text, tone, extra) => {
      if (!out) { if (tone !== 'busy') toast(text, tone === 'good' ? 'good' : 'bad'); return; }
      out.className = `aipaste__msg${tone ? ` aipaste__msg--${tone}` : ''}`;
      out.innerHTML = `${tone === 'busy' ? '<span class="mini-spin" aria-hidden="true"></span>' : ''}<span>${esc(text)}</span>${(extra || '').replace('data-act="atlas-ai-paste-add"', 'data-act="atlas-ai-key-retry"')}`;
    };
    if (btn) btn.disabled = true;
    const ok = await atlasUseKey(input.value, { say });
    if (btn) btn.disabled = false;
    if (!ok) {
      input.focus();
      return;
    }
    input.value = '';
    await atlasAfterCredits(0);
  }

  /* Back from checkout: the URL carries atlas_session. It is kept in sessionStorage until the claim settles,
     so a reload mid-claim tries again instead of losing the payment. The address is tidied to where the
     person was (Settings, AI model unless they came from somewhere else). */
  function takeAtlasSession(hash = '#settings/ai') {
    let id = '';
    try {
      const qs = new URLSearchParams(location.search);
      id = qs.get('atlas_session') || '';
      const hashQ = String(location.hash || '').split('?')[1] || '';
      if (!id && hashQ) id = new URLSearchParams(hashQ).get('atlas_session') || '';
      if (id) {
        sessionStorage.setItem(ATLAS_SESSION_KEY, id);
        qs.delete('atlas_session');
        const rest = qs.toString();
        history.replaceState(null, '', `${location.pathname}${rest ? `?${rest}` : ''}${hash}`);
      } else {
        id = sessionStorage.getItem(ATLAS_SESSION_KEY) || '';
      }
    } catch (err) {
      /* storage blocked: claim once from the URL only */
    }
    return id;
  }
  const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
  async function atlasClaim(sessionId) {
    if (!sessionId) return;
    const a = atlasState();
    const run = (a.claimRun = num(a.claimRun, 0) + 1);
    const started = Date.now();
    a.claim = { phase: 'pending', sessionId, started };
    a.awaitingCheckout = false;
    a.watch = null;
    clearTimeout(atlasWatchTimer);
    renderAtlasAi();
    renderAtlasPitches();
    let added = null;
    for (;;) {
      try {
        const res = await api('/api/atlas-ai/claim', { method: 'POST', body: { session_id: sessionId }, silent: true });
        if (a.claimRun !== run) return;
        a.status = res;
        a.loaded = true;
        added = num(res.credits_added, 0);
        a.claim = { phase: 'done', added };
        try { sessionStorage.removeItem(ATLAS_SESSION_KEY); } catch (err) { /* ignore */ }
        renderAtlasAi();
        a.claim.kept = !(await selectAtlasAfter(res, { respectOwn: true }));
        break;
      } catch (err) {
        if (a.claimRun !== run) return;
        const code = err.message || 'atlas_ai_claim_failed';
        const waited = Date.now() - started;
        if ((code === 'atlas_ai_payment_pending' || code === 'network') && waited < ATLAS_CLAIM_MS) {
          /* Still settling: say so, keep checking (slower as time goes on), and after a minute show the ways out. */
          const phase = waited > 60000 ? 'slow' : 'pending';
          const adding = waited > 8000;
          if (a.claim.phase !== phase || Boolean(a.claim.adding) !== adding) {
            a.claim = { phase, sessionId, started, adding };
            renderAtlasAi();
            renderAtlasPitches();
            if (phase === 'slow') atlasPasteReveal();
          }
          await sleep(waited > 60000 ? 10000 : waited > 8000 ? 3000 : 2000);
          if (a.claimRun !== run) return;
          continue;
        }
        const pending = code === 'atlas_ai_payment_pending' || code === 'network';
        a.claim = pending ? { phase: 'slow', code, sessionId, stopped: true } : { phase: 'failed', code, sessionId };
        if (!pending) {
          try { sessionStorage.removeItem(ATLAS_SESSION_KEY); } catch (e) { /* ignore */ }
        }
        break;
      }
    }
    renderAtlasAi();
    renderAiStatus();
    renderAtlasBadges();
    if (added !== null) await atlasAfterCredits(added);
    else {
      renderAtlasPitches();
      atlasPasteReveal();
    }
  }
  /* Bought on the website: its "Open in Atlas" link carries a one-use code, never the key. The server
     swaps the code for the key and stores it; the browser never sees it. */
  function takeAtlasHandoff() {
    let code = '';
    try {
      const qs = new URLSearchParams(location.search);
      code = qs.get('atlas_handoff') || '';
      const [hash, hashQ] = String(location.hash || '').split('?');
      if (!code && hashQ) code = new URLSearchParams(hashQ).get('atlas_handoff') || '';
      if (code) {
        qs.delete('atlas_handoff');
        const rest = qs.toString();
        history.replaceState(null, '', `${location.pathname}${rest ? `?${rest}` : ''}${hash || '#settings/ai'}`);
      }
    } catch (err) {
      /* no URL API: nothing to take */
    }
    return /^[A-Za-z0-9._~-]{4,200}$/.test(code) ? code : '';
  }
  async function atlasHandoff(code, replace = false) {
    if (!code) return;
    const a = atlasState();
    const run = (a.claimRun = num(a.claimRun, 0) + 1);
    a.claim = { phase: 'pending', handoff: code };
    a.awaitingCheckout = false;
    renderAtlasAi();
    renderAtlasPitches();
    let added = null;
    try {
      const res = await api('/api/atlas-ai/handoff', { method: 'POST', body: { code, replace: Boolean(replace) }, silent: true });
      if (a.claimRun !== run) return;
      a.status = res;
      a.loaded = true;
      added = num(res.credits_added, 0);
      a.claim = { phase: 'done', added };
      renderAtlasAi();
      a.claim.kept = !(await selectAtlasAfter(res, {}));
    } catch (err) {
      if (a.claimRun !== run) return;
      const why = err.message === 'network' ? 'atlas_ai_unreachable' : err.message || 'atlas_ai_handoff_invalid';
      if (!a.loaded) await loadAtlasAi().catch(() => {});
      a.claim = why === 'atlas_ai_handoff_would_replace' ? { phase: 'ask', handoff: code } : { phase: 'failed', code: why, handoff: code };
    }
    renderAtlasAi();
    renderAiStatus();
    renderAtlasBadges();
    if (added !== null) await atlasAfterCredits(added);
    else {
      renderAtlasPitches();
      if (a.claim.phase === 'failed') atlasPasteReveal();
    }
  }
  /* Paid but the credits have not landed: the key box is already open wherever it is offered. */
  function atlasPasteReveal() {
    document.querySelectorAll('[data-atlas-paste]').forEach((box) => {
      const form = box.querySelector('.aipaste__form');
      const btn = box.querySelector('.aipaste__open');
      if (!form || !form.hidden) return;
      form.hidden = false;
      if (btn) btn.setAttribute('aria-expanded', 'true');
    });
  }
  const ATLAS_CLAIM_MS = 30 * 60 * 1000;

  /* "Refill" or "Get credits" anywhere: the packs, right where the person is. A pack card buys in one click. */
  function atlasPickerHtml(from) {
    const st = atlasState().status;
    const has = Boolean(st && st.has_key && st.balance != null);
    return `<div class="aipicker" id="atlas-picker" data-from="${esc(from || '')}">
      ${has ? `<div class="aipicker__bal num">${esc(plural(st.balance, 'credit'))} left</div>` : '<p class="aitag">Built for flipping</p>'}
      ${atlasPitchHtml({ from })}
    </div>`;
  }
  async function openAtlasPicker(opts = {}) {
    const from = opts.from || 'picker';
    const st = atlasState().status;
    openModal({
      title: st && st.has_key ? 'Refill Atlas AI' : 'Atlas AI',
      body: atlasPickerHtml(from),
      foot: '<button class="btn" type="button" data-act="atlas-ai-own-key">Use my own key</button><button class="btn" type="button" data-close="1">Not now</button>',
    });
    if (!atlasState().status && !atlasState().loading) await loadAtlasAi();
    /* The picked pack takes focus: Enter buys it. */
    const target = $('#atlas-picker .pack--popular') || $('#atlas-picker .pack');
    if (target) target.focus();
  }
  function renderAtlasPicker() {
    const el = $('#atlas-picker');
    if (!el || $('#modal-root').hidden) return;
    const html = atlasPickerHtml(el.dataset.from || '');
    if (el._html === html) return;
    const had = document.activeElement && el.contains(document.activeElement) ? document.activeElement.dataset.pack : '';
    const tmp = document.createElement('div');
    tmp.innerHTML = html;
    const next = tmp.firstElementChild;
    next._html = html;
    el.replaceWith(next);
    if (had) $(`#atlas-picker .pack[data-pack="${CSS.escape(had)}"]`)?.focus();
  }
  function closeAtlasPicker() {
    if ($('#atlas-picker') && !$('#modal-root').hidden) closeModal();
  }
  /* Settings, AI model, with the Atlas AI panel in view (to paste a key, or to see the balance). */
  function openAtlasSettings() {
    closeAtlasPicker();
    openSettings('ai');
    const sel = $('#set-ai-provider');
    if (sel && sel.value !== 'atlas' && [...sel.options].some((o) => o.value === 'atlas')) {
      sel.value = 'atlas';
      dirtySecs.add('ai');
    }
    syncAiProviderRows(sel ? sel.value : 'atlas');
    if (!atlasState().status && !atlasState().loading) loadAtlasAi().catch(() => {});
    const panel = $('#set-atlas-ai');
    if (panel && !panel.hidden) panel.scrollIntoView({ block: 'nearest' });
  }
  async function atlasTry(btn) {
    if (!atlasState().loaded) await loadAtlasAi();
    const st = atlasState().status;
    if (st && !st.has_key && st.trial && st.trial.available) {
      await atlasTrial(btn);
      return;
    }
    await openAtlasPicker({ from: (btn && btn.dataset.from) || 'picker' });
  }
  function useOwnKey() {
    closeAtlasPicker();
    openSettings('ai');
    const sel = $('#set-ai-provider');
    if (sel && sel.value === 'atlas') {
      const other = [...sel.options].find((o) => o.value !== 'atlas');
      if (other) {
        sel.value = other.value;
        dirtySecs.add('ai');
        fillModelList(other.value);
        const prov = ((state.ai && state.ai.providers) || []).find((x) => x.id === other.value) || {};
        $('#set-ai-base').placeholder = prov.base_url || 'Provider default';
      }
    }
    syncAiProviderRows(sel ? sel.value : '');
    setTimeout(() => $('#set-ai-key') && $('#set-ai-key').focus(), 30);
  }
  async function testDiscord(btn) {
    const out = $('#set-discord-out');
    const url = $('#set-discord').value.trim();
    out.className = 't3 xs';
    out.textContent = 'Sending';
    btn.disabled = true;
    try {
      const res = await api('/api/alerts/discord/test', { method: 'POST', body: { url }, silent: true, allowFalse: true });
      out.className = res.ok ? 'sm' : 'sm bad';
      out.textContent = res.ok ? 'Sent. Check your Discord channel.' : `Discord did not accept it (${String(res.error || res.status_code || 'no answer').replace(/_/g, ' ')}).`;
    } catch (err) {
      out.className = 'xs bad';
      out.textContent = errorText(err.message);
    } finally {
      btn.disabled = false;
    }
  }

  /* connector (MCP) */
  const MCP_HINTS = {
    claude_code: 'Paste into .mcp.json in your project, or run the command below.',
    cursor: 'Paste into ~/.cursor/mcp.json (or .cursor/mcp.json in a project).',
    opencode: 'Paste into opencode.json in your project root.',
    grok: 'Add as a remote MCP server in your Grok client. It connects over the web with your token.',
    gemini: 'Paste into ~/.gemini/settings.json. It connects over the web with your token.',
  };
  async function loadConnector() {
    try {
      state.mcpLocal = await api('/api/mcp/local-config', { silent: true });
    } catch (err) {
      state.mcpLocal = null;
    }
    renderConnector();
  }
  function connectorText(masked) {
    const cfg = state.mcpLocal && state.mcpLocal.configs && state.mcpLocal.configs[state.mcpClient];
    if (!cfg) return '';
    let text = JSON.stringify(cfg, null, 2);
    if (masked && state.mcpToken && state.mcpToken.length > 14) text = text.split(state.mcpToken).join(`${state.mcpToken.slice(0, 9)}••••${state.mcpToken.slice(-4)}`);
    return text;
  }
  function renderConnector() {
    $$('#set-mcp-client button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.client === state.mcpClient)));
    $('#set-mcp-hint').textContent = MCP_HINTS[state.mcpClient] || '';
    const pre = $('#set-mcp-json');
    pre.textContent = state.mcpLocal ? connectorText(true) : 'The connector config could not be loaded. Check that the server is running.';
    $('#set-mcp-cli').innerHTML = state.mcpClient === 'claude_code' && state.mcpLocal && state.mcpLocal.claude_code_cli ? `Or run: <code>${esc(state.mcpLocal.claude_code_cli)}</code>` : '';
    $('#set-mcp-url').value = (state.mcpLocal && state.mcpLocal.mcp_url) || state.mcpUrl || '';
    $('#set-mcp-token').textContent = `Token ${(state.mcpLocal && state.mcpLocal.mcp_token_masked) || (state.me && state.me.mcp_token_masked) || 'not available'}`;
  }

  async function copyText(text, label) {
    if (!text) {
      toast(`${label || 'That'} is not available yet`, 'bad');
      return false;
    }
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (err) {
      ok = false;
    }
    if (!ok) {
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try {
        ok = document.execCommand('copy');
      } catch (err) {
        ok = false;
      }
      ta.remove();
    }
    toast(ok ? `${label || 'Text'} copied` : 'Copy did not work. Select the text and copy it yourself.', ok ? 'good' : 'bad');
    return ok;
  }

  /* ----------------------------------------------------------------- modal */
  let modalResolve = null;
  function openModal({ title, body, foot, size }) {
    const root = $('#modal-root');
    $('#modal-title').textContent = title || '';
    $('#modal-body').innerHTML = body || '';
    $('#modal-foot').innerHTML = foot || '';
    root.querySelector('.modal').classList.toggle('modal--sm', size === 'sm');
    hydrateIcons(root);
    root.hidden = false;
  }
  function closeModal() {
    const root = $('#modal-root');
    if (!root || root.hidden) return;
    root.hidden = true;
    if (modalResolve) {
      const r = modalResolve;
      modalResolve = null;
      r(false);
    }
  }
  function confirmModal({ title, body, confirm, danger }) {
    return new Promise((resolve) => {
      openModal({
        title,
        size: 'sm',
        body: `<p class="t2">${body}</p>`,
        foot: `<button class="btn" type="button" data-close="1">Cancel</button><button class="btn ${danger ? 'btn--danger' : 'btn--primary'}" type="button" data-act="modal-confirm">${esc(confirm || 'Confirm')}</button>`,
      });
      modalResolve = resolve;
    });
  }
  function openUpgrade() {
    openModal({
      title: 'What Atlas Cloud adds',
      size: 'sm',
      body: `
        <ul class="stack gap-6" style="list-style:disc;padding-left:18px">
          <li>Profit on every deal, from eBay sold prices</li>
          <li>Hold, buy and autobuy with hard spend caps</li>
          <li>Kleinanzeigen, Leboncoin and OLX</li>
          <li>Faster scans and more snipes</li>
        </ul>
        <p class="t2">3 days free, then $29 a month for Cloud Pro or $49 for Cloud Turbo.</p>`,
      foot: '<button class="btn" type="button" data-close="1">Not now</button><a class="btn btn--primary" href="/landing#pricing" target="_blank" rel="noopener">Try Pro free for 3 days</a>',
    });
  }

  /* ------------------------------------------------- live feed: new deals join by themselves */
  /* New deals are slotted into the grid or list where the current sort and filters put them,
     one element at a time (the rest of the page is left alone). What the user is looking at
     stays still:
       - the card under the pointer, the focused card, or (when scrolled down) the first card
         on screen is the anchor;
       - in the list, a deal that lands above the anchor goes in and the scroll position is
         moved by its height, so nothing on screen shifts;
       - in the grid, one card above the anchor would push every later card along a column,
         so those wait (no prompt, no click) until the pointer leaves the grid, focus moves on,
         or the user is back at the top; then they slot in;
       - Pause holds every new deal until Resume.
     The click guard below still dims buy and open buttons for a moment after any insert. */
  const feedHold = { ids: new Set(), later: new Set() };
  const DEAL_SEL = '.dealcard, .dealrow';
  function feedScroller() {
    let el = $('#deals-list');
    while (el && el !== document.body) {
      const oy = getComputedStyle(el).overflowY;
      if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 1) return el;
      el = el.parentElement;
    }
    return document.scrollingElement || document.documentElement;
  }
  function scrollerTop(sc) {
    return sc === document.scrollingElement || sc === document.documentElement ? 0 : sc.getBoundingClientRect().top;
  }
  /* The element that must not move, and whether the user is holding it (pointer or focus). */
  function feedAnchor() {
    const list = $('#deals-list');
    if (!list) return null;
    const act = document.activeElement;
    const focused = act && list.contains(act) ? act.closest(DEAL_SEL) : null;
    if (focused) return { el: focused, held: true };
    let hovered = null;
    try { hovered = $$(`${DEAL_SEL}`, list).find((el) => el.matches(':hover')) || null; } catch (err) { hovered = null; }
    if (hovered && !matchMedia('(hover: none)').matches) return { el: hovered, held: true };
    const sc = feedScroller();
    if (sc.scrollTop <= 24) return null;
    const top = scrollerTop(sc);
    const first = $$(DEAL_SEL, list).find((el) => el.getBoundingClientRect().bottom > top + 8);
    return first ? { el: first, held: false } : null;
  }
  function dealShownHere(d) {
    if (!d || feedHold.ids.has(d.id)) return false;
    if (!(state.deals || []).some((x) => x.id === d.id)) return false;
    if (state.siteFilter && String(d.site || '').toLowerCase() !== state.siteFilter) return false;
    if (state.filter === 'all' && d.status === 'dismissed') return false;
    return true;
  }
  function dealEl(id) {
    const list = $('#deals-list');
    return list ? list.querySelector(`${DEAL_SEL.split(', ').map((c) => `${c}[data-id="${CSS.escape(id)}"]`).join(', ')}`) : null;
  }
  function dealHtml(d, fresh) {
    return (state.view === 'cards' ? dealCard : dealRow)(d, { fresh });
  }
  function htmlToEl(html) {
    const t = document.createElement('template');
    t.innerHTML = html.trim();
    return t.content.firstElementChild;
  }
  function markFresh(el) {
    if (!el) return;
    setTimeout(() => el.classList.remove('is-fresh'), 3000);
  }
  /* The fold ("N not worth it") follows the good deals; keep its count right without a redraw. */
  function syncFold(skipCount) {
    const list = $('#deals-list');
    let fold = list.querySelector(':scope > .foldrow');
    if (!skipCount) {
      if (fold) fold.remove();
      return;
    }
    if (fold) {
      const b = fold.querySelector('b');
      if (b) b.textContent = String(skipCount);
      return;
    }
    fold = htmlToEl(foldHtml(skipCount));
    const firstSkip = $$(DEAL_SEL, list).find((el) => el.classList.contains('is-skip'));
    list.insertBefore(fold, firstSkip || null);
  }
  function refreshDealCounts() {
    const summary = $('#deals-summary');
    const n = $$(DEAL_SEL, $('#deals-list')).length;
    if (summary) summary.textContent = `${n} deal${n === 1 ? '' : 's'}${state.siteFilter ? ` on ${siteLabel(state.siteFilter, true)}` : ''}`;
    /* Tab counts in place when the set of tabs is unchanged; a new marketplace redraws the row. */
    const host = $('#deal-site-filter');
    const want = ['', ...marketTabs()].join(',');
    const have = host ? $$('[data-site-tab]', host).map((b) => b.dataset.siteTab).join(',') : '';
    if (!host || want !== have) {
      renderDealTabs();
    } else {
      $$('[data-site-tab]', host).forEach((b) => {
        const k = newCountFor(b.dataset.siteTab);
        let badge = b.querySelector('.mtab__n');
        if (!k && badge) badge.remove();
        else if (k) {
          if (!badge) {
            badge = document.createElement('span');
            badge.className = 'mtab__n num';
            b.appendChild(badge);
          }
          badge.textContent = String(k);
          badge.setAttribute('aria-label', `${k} new`);
        }
      });
    }
    renderFeedBar();
  }
  /* Put new deals into the page where they belong; returns how many still wait. */
  function liveInsert(ids) {
    const list = $('#deals-list');
    const hasDeals = list && list.querySelector(DEAL_SEL);
    if (!list || state.tab !== 'deals' || !hasDeals || list.classList.contains('frontdoor')) {
      // Nothing on screen to keep still (empty, front door or another tab): draw it whole.
      renderDeals();
      return 0;
    }
    usualCache = null;
    const sorted = sortDeals((state.deals || []).filter(dealShownHere));
    const good = sorted.filter((d) => !isSkip(d));
    const skips = sorted.filter((d) => isSkip(d));
    const order = state.showSkips ? good.concat(skips) : good;
    const pos = new Map(order.map((d, i) => [d.id, i]));
    const anchor = feedAnchor();
    const sc = feedScroller();
    const before = anchor ? anchor.el.getBoundingClientRect().top : 0;
    const grid = state.view === 'cards';
    let waiting = 0;
    let added = 0;
    [...new Set(ids)].forEach((id) => {
      const d = order.find((x) => x.id === id);
      if (!d || dealEl(id)) {
        feedHold.later.delete(id);
        return;
      }
      // The first element that sorts after this deal and is already on the page.
      let ref = null;
      for (let i = pos.get(id) + 1; i < order.length; i += 1) {
        const el = dealEl(order[i].id);
        if (el) { ref = el; break; }
      }
      if (!ref && !isSkip(d)) ref = list.querySelector(':scope > .foldrow');
      const lands = !ref ? false : anchor && (ref === anchor.el || Boolean(ref.compareDocumentPosition(anchor.el) & Node.DOCUMENT_POSITION_FOLLOWING));
      if (lands && grid) {
        feedHold.later.add(id);
        waiting += 1;
        return;
      }
      const el = htmlToEl(dealHtml(d, true));
      list.insertBefore(el, ref);
      hydrateIcons(el);
      markFresh(el);
      feedHold.later.delete(id);
      added += 1;
    });
    if (added) {
      syncFold(skips.length);
      if (anchor) {
        const shift = anchor.el.getBoundingClientRect().top - before;
        if (Math.abs(shift) > 0.5) sc.scrollTop += shift;
      }
    } else if (!state.showSkips) {
      syncFold(skips.length);
    }
    refreshDealCounts();
    return waiting;
  }
  /* Deferred cards slot in once nobody is holding the spot they would push. */
  let laterTimer = 0;
  function flushLater() {
    clearTimeout(laterTimer);
    laterTimer = setTimeout(() => {
      if (!feedHold.later.size || state.feedPaused) return;
      liveInsert([...feedHold.later]);
    }, 250);
  }
  function resumeFeed() {
    const ids = [...feedHold.ids];
    feedHold.ids.clear();
    if (ids.length) liveInsert(ids);
    flushLater();
  }
  /* A deal whose data changed (photo check landed, dismissed, busy): redraw just that element,
     in place. It does not move to a new sort position until the next full redraw. */
  function patchDeal(id) {
    const d = dealById(id);
    const el = dealEl(id);
    if (!el) {
      if (d && dealShownHere(d) && state.tab === 'deals' && !feedHold.later.has(id)) {
        const fresh = (state.deals || []).some((x) => x.id === id);
        if (fresh && $('#deals-list') && $('#deals-list').querySelector(DEAL_SEL)) liveInsert([id]);
      }
      return;
    }
    if (!d || !dealShownHere(d)) {
      el.remove();
      refreshDealCounts();
      return;
    }
    const hadFocus = el.contains(document.activeElement);
    const focusAct = hadFocus && document.activeElement !== el ? document.activeElement.dataset.act : '';
    const gal = el.querySelector('.gal');
    const galI = gal ? gal.dataset.i : '0';
    const next = htmlToEl(dealHtml(d, false));
    if (el.classList.contains('is-fresh')) next.classList.add('is-fresh');
    el.replaceWith(next);
    hydrateIcons(next);
    const ngal = next.querySelector('.gal[data-photos]');
    if (ngal && galI && galI !== '0') galleryStep(ngal, num(galI, 0));
    if (hadFocus) {
      const target = (focusAct && next.querySelector(`[data-act="${CSS.escape(focusAct)}"]`)) || next;
      try { target.focus({ preventScroll: true }); } catch (err) { /* gone */ }
    }
  }
  document.addEventListener('pointerout', (event) => {
    const list = $('#deals-list');
    if (!list || !feedHold.later.size) return;
    if (list.contains(event.target) && !(event.relatedTarget && list.contains(event.relatedTarget))) flushLater();
  });
  document.addEventListener('focusout', (event) => {
    const list = $('#deals-list');
    if (list && feedHold.later.size && list.contains(event.target) && !(event.relatedTarget && list.contains(event.relatedTarget))) flushLater();
  });
  document.addEventListener('scroll', () => {
    if (feedHold.later.size && state.tab === 'deals' && feedScroller().scrollTop <= 24) flushLater();
  }, true);

  /* ------------------------------------------------- click guard */
  /* If anything moved under the pointer in the last 700ms (a scroll, a reflow, the pane
     opening, held deals joining the grid), buttons that buy, dismiss or open the listing
     are settling: they dim and a press does nothing. Undo is never guarded. */
  const GUARD_MS = 700;
  const GUARDED = '[data-act="deal-autobuy"]:not([data-mode="undo"]), [data-act="deal-buy"], [data-act="deal-hold"], [data-act="deal-dismiss"], a[data-guard]';
  const guard = { until: 0, timer: 0, raf: 0 };
  const settling = () => performance.now() < guard.until;
  function settle() {
    guard.until = performance.now() + GUARD_MS;
    $$(GUARDED).forEach((el) => el.classList.add('is-settling'));
    clearTimeout(guard.timer);
    guard.timer = setTimeout(() => $$('.is-settling').forEach((el) => el.classList.remove('is-settling')), GUARD_MS + 20);
  }
  function settleSoon() {
    if (guard.raf) return;
    guard.raf = requestAnimationFrame(() => {
      guard.raf = 0;
      settle();
    });
  }
  document.addEventListener('click', (event) => {
    const hit = event.target.closest && event.target.closest(GUARDED);
    if (hit && settling()) {
      event.preventDefault();
      event.stopImmediatePropagation();
    }
  }, true);
  document.addEventListener('scroll', (event) => {
    const t = event.target;
    if (t && t.closest && t.closest('#view-deals, #ax-pane-body')) settleSoon();
  }, true);
  window.addEventListener('resize', settleSoon);
  /* Phone sheet + on-screen keyboard: keep the sheet above the keyboard and the focused field in view. */
  function syncKeyboardInset() {
    const vv = window.visualViewport;
    const pane = $('#ax-pane');
    if (!vv || !pane) return;
    const kb = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop));
    pane.style.setProperty('--kb', `${kb}px`);
    pane.style.setProperty('--vvh', `${Math.round(vv.height)}px`);
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', syncKeyboardInset);
    window.visualViewport.addEventListener('scroll', syncKeyboardInset);
  }
  document.addEventListener('focusin', (event) => {
    const el = event.target;
    if (window.innerWidth >= 768 || !el.matches || !el.matches('#ax-pane-body input, #ax-pane-body select, #ax-pane-body textarea')) return;
    setTimeout(() => {
      syncKeyboardInset();
      el.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }, 280);
  });
  function watchForMovement() {
    if (!('MutationObserver' in window)) return;
    // A reflow settles the buttons straight away (before the next press can land); scrolls are batched per frame.
    const mo = new MutationObserver(settle);
    const list = $('#deals-list');
    if (list) mo.observe(list, { childList: true });
    const body = $('#ax-pane-body');
    if (body) mo.observe(body, { childList: true });
    const pane = $('#ax-pane');
    if (pane) mo.observe(pane, { attributes: true, attributeFilter: ['hidden'] });
    if ('ResizeObserver' in window && list) new ResizeObserver(settle).observe(list);
  }

  /* Deals changed on the server (an automatic photo check, a buy): fetch and patch each one. */
  async function refreshChanged(ids) {
    for (const id of ids.slice(0, 10)) {
      try {
        const res = await api(`/api/deals/${encodeURIComponent(id)}`, { silent: true });
        if (res && res.deal) mergeDeal(res.deal);
      } catch (err) {
        /* next tick */
      }
    }
  }

  /* ------------------------------------------------------------------- SSE */
  function connectSSE() {
    if (!('EventSource' in window)) return;
    if (state.es) {
      state.es.close();
      state.es = null;
    }
    let es;
    try {
      es = new EventSource('/api/events');
    } catch (err) {
      return;
    }
    state.es = es;
    es.onmessage = (event) => {
      state.esRetry = 0;
      let payload;
      try {
        payload = JSON.parse(event.data);
      } catch (err) {
        return;
      }
      if (!payload || payload.type !== 'tick') return;
      const wasLive = Boolean(state.live);
      state.live = payload;
      if (!wasLive) renderFeedBar();
      if (state.me && typeof payload.active_now === 'boolean' && payload.active_now !== state.me.active_now) {
        state.me.active_now = payload.active_now;
        renderChrome();
      }
      if (!Array.isArray(payload.deals)) return;
      const fresh = payload.deals.filter((d) => !state.seenIds.has(d.id));
      const changed = payload.deals.filter((d) => {
        if (!state.seenIds.has(d.id) || !d.updated_at) return false;
        const known = dealById(d.id);
        return known && num(d.updated_at, 0) > num(known.updated_at, 0) + 0.001 && !state.busy.has(d.id);
      });
      if (changed.length) refreshChanged(changed.map((d) => d.id));
      if (!fresh.length) {
        if (!wasLive) renderDeals();
        return;
      }
      fresh.forEach((d) => state.seenIds.add(d.id));
      Promise.all([loadDeals(), loadAllDeals()]).then(() => {
        // New deals join the page by themselves (see "live feed" above); paused, they wait.
        const ids = fresh.map((d) => d.id);
        usualCache = null;
        if (state.feedPaused && state.tab === 'deals') {
          ids.forEach((id) => feedHold.ids.add(id));
          refreshDealCounts();
        } else {
          liveInsert(ids);
        }
        renderWatchlists();
        renderCounts();
        renderSub();
      }).catch(() => {});
    };
    es.onerror = () => {
      state.live = null;
      state.esRetry += 1;
      if (state.esRetry > 5) {
        es.close();
        if (state.es === es) state.es = null;
      }
    };
  }

  /* --------------------------------------------------------- event routing */
  document.addEventListener('click', async (event) => {
    const closer = event.target.closest('[data-close="1"]');
    if (closer) {
      closeModal();
      return;
    }
    const tabBtn = event.target.closest('#tabbar .tab');
    if (tabBtn) {
      if (tabBtn.dataset.tab === 'deals' && state.tab === 'deals' && state.feed) {
        state.feed = '';
        loadDeals().then(renderDeals).catch(() => {});
      }
      setTab(tabBtn.dataset.tab);
      return;
    }
    const chip = event.target.closest('#deal-filters .chip');
    if (chip) {
      state.filter = chip.dataset.filter || 'all';
      renderDealFilters();
      try {
        await loadDeals();
      } catch (err) {
        /* toasted */
      }
      renderDeals();
      return;
    }
    const siteTab = event.target.closest('#deal-site-filter [data-site-tab]');
    if (siteTab) {
      setSiteFilter(siteTab.dataset.siteTab);
      return;
    }
    const sortBtn = event.target.closest('#deal-sort [data-sort]');
    if (sortBtn) {
      setDealSort(sortBtn.dataset.sort);
      return;
    }
    const viewBtn = event.target.closest('#deal-view-toggle [data-view]');
    if (viewBtn) {
      setDealView(viewBtn.dataset.view);
      return;
    }
    if (event.target.closest('#deal-pause')) {
      state.feedPaused = !state.feedPaused;
      if (!state.feedPaused) resumeFeed();
      renderFeedBar();
      toast(state.feedPaused ? 'Feed paused. New deals wait until you resume.' : 'Feed resumed', 'good');
      return;
    }
    const undoSeg = event.target.closest('#set-autobuy-undo [data-ms]');
    if (undoSeg) {
      lsSet('atlas_autobuy_undo_ms', undoSeg.dataset.ms);
      $$('#set-autobuy-undo [data-ms]').forEach((b) => b.setAttribute('aria-selected', String(b === undoSeg)));
      toast(undoSeg.dataset.ms === '0' ? 'Autobuy undo window off' : `Autobuy undo window: ${undoSeg.textContent}`, 'good');
      return;
    }
    const railToggle = event.target.closest('#rail-snipes-toggle');
    if (railToggle) {
      const open = railToggle.getAttribute('aria-expanded') !== 'true';
      railToggle.setAttribute('aria-expanded', String(open));
      $('#rail-snipes').hidden = !open;
      lsSet('atlas_rail_snipes', open ? '1' : '0');
      return;
    }
    const secBtn = event.target.closest('#settings-nav .navrow[data-sec]');
    if (secBtn) {
      openSettings(secBtn.dataset.sec);
      return;
    }
    const clientBtn = event.target.closest('#set-mcp-client button');
    if (clientBtn) {
      state.mcpClient = clientBtn.dataset.client;
      renderConnector();
      return;
    }
    const formToggle = event.target.closest('[data-act="form-toggle"]');
    if (formToggle) {
      if (formToggle.disabled) return;
      formToggle.setAttribute('aria-checked', formToggle.getAttribute('aria-checked') === 'true' ? 'false' : 'true');
      const ef = formToggle.closest('#wl-form');
      if (ef) editor.snapshot = editorState(ef);
      return;
    }

    const el = event.target.closest('[data-act]');
    if (!el) return;
    const act = el.dataset.act;
    const id = el.dataset.id;
    const AUI = window.AtlasAgentUI || {};

    switch (act) {
      case 'deal-open':
        if (event.target.closest('button, a, input, select')) return;
        state.openDealId = id;
        $$('.dealrow').forEach((r) => r.classList.toggle('is-open', r.dataset.id === id));
        AUI.openArtifact && AUI.openArtifact({ kind: 'deal', id });
        break;
      case 'open-logs':
        /* The Logs page, filtered to what the button was about (a site, a snipe, photo checks). */
      {
        const filter = { site: el.dataset.site || '', source: el.dataset.source || '', snipe: el.dataset.snipe || '' };
        state.logsFilter = filter;
        setTab('logs', { force: true });
        emit('atlas:logs-filter', filter);
        break;
      }
      case 'autocheck-resume':
        try {
          const res = await api('/api/autocheck/resume', { method: 'POST', body: {} });
          state.ai = { ...(state.ai || {}), autocheck: res.autocheck || {} };
          renderAutoCheck();
          toast('Automatic photo checks resumed', 'good');
        } catch (err) {
          /* toasted */
        }
        break;
      case 'skips-toggle':
        state.showSkips = !state.showSkips;
        renderDeals();
        break;
      case 'deal-verify':
        AUI.runVerify && AUI.runVerify(id);
        break;
      case 'deal-autobuy':
        await autobuy(id);
        break;
      case 'deal-ask':
        AUI.askAboutDeal && AUI.askAboutDeal(id);
        break;
      case 'deal-dismiss':
      case 'deal-hold':
      case 'deal-buy':
      case 'ebay-comps':
        await dealAction(act, id);
        break;
      case 'confirm-deal':
        await confirmDeal(el.dataset.kind, id);
        break;
      case 'modal-confirm': {
        const r = modalResolve;
        modalResolve = null;
        $('#modal-root').hidden = true;
        if (r) r(true);
        break;
      }
      case 'feed':
        openFeed(id);
        break;
      case 'feed-clear':
        state.feed = '';
        await loadDeals().catch(() => {});
        renderDeals();
        renderRailSnipes();
        break;
      case 'filters-clear':
        state.filter = 'all';
        state.gradeFilter = '';
        state.siteFilter = '';
        lsSet('atlas_deals_site', '');
        await loadDeals().catch(() => {});
        renderDeals();
        break;
      case 'scan-all':
        await scanAll();
        break;
      case 'goto':
        setTab(el.dataset.tab);
        break;
      case 'prompt-example': {
        const form = el.closest('form');
        const ta = form && form.querySelector('textarea');
        if (ta) {
          ta.value = el.dataset.text || '';
          ta.focus();
        }
        break;
      }
      case 'wl-new':
        openWatchlistForm(null);
        break;
      case 'wl-open':
        if (event.target.closest('button, a, input')) return;
        /* While the editor is showing, a row press switches the editor to that snipe. */
        if (editorShown()) {
          const wl = state.watchlists.find((w) => w.id === id);
          if (wl) await openWatchlistForm(wl);
          break;
        }
        state.openSnipeId = id;
        $$('#watchlists-list .itemrow').forEach((r) => r.classList.toggle('is-open', r.dataset.id === id));
        AUI.openArtifact && AUI.openArtifact({ kind: 'snipe', id });
        break;
      case 'wl-fill':
        fillFromPrompt();
        break;
      case 'wl-scan':
        await scanWatchlist(id, el);
        break;
      case 'wl-toggle':
        el.setAttribute('aria-checked', el.dataset.enabled === '1' ? 'false' : 'true');
        await toggleWatchlist(id, el.dataset.enabled === '1');
        break;
      case 'wl-edit': {
        const wl = state.watchlists.find((w) => w.id === id);
        if (wl) openWatchlistForm(wl);
        break;
      }
      case 'wl-delete':
        await deleteWatchlist(id);
        break;
      case 'wl-save':
        await saveWatchlist(id);
        break;
      case 'wl-cancel':
        await closeEditor();
        break;
      case 'preset-add':
        el.disabled = true;
        await applyPresets([id]);
        el.disabled = false;
        break;
      case 'preset-pick':
        if (el.checked) state.presetPick.add(el.value);
        else state.presetPick.delete(el.value);
        if (!(plan().maxWatchlists && plan().maxWatchlists < 1000)) $('#starter-presets-note').textContent = `${state.presetPick.size} selected`;
        break;
      case 'acct-new':
        openAccountForm(null);
        break;
      case 'acct-health':
        await accountHealth(id, el);
        break;
      case 'acct-edit': {
        const acct = state.accounts.find((a) => a.id === id);
        if (acct) openAccountForm(acct);
        break;
      }
      case 'acct-delete':
        await deleteAccount(id);
        break;
      case 'acct-save':
        await saveAccount(id);
        break;
      case 'open-settings':
        openSettings(el.dataset.sec || 'ai');
        if (AUI.closeDrawerOnMobile) AUI.closeDrawerOnMobile();
        break;
      case 'upgrade':
        openUpgrade();
        break;
      case 'atlas-ai-try':
        await atlasTry(el);
        if (AUI.closeDrawerOnMobile && state.tab === 'settings') AUI.closeDrawerOnMobile();
        break;
      case 'atlas-ai-refill':
        await openAtlasPicker({ from: el.dataset.from || (el.closest('#ax-chat-drawer, #view-agent') ? 'chat' : 'picker') });
        break;
      case 'atlas-ai-buy':
        await atlasCheckout(el, atlasPacks().find((p) => p.id === el.dataset.pack) || null);
        break;
      case 'atlas-ai-paste-open':
        atlasPasteOpen(el);
        break;
      case 'atlas-ai-paste-add':
        await atlasPasteAdd(el);
        break;
      case 'atlas-ai-key-retry':
        await atlasSaveKey($('#set-atlas-key-save'));
        break;
      case 'atlas-ai-settings':
        openAtlasSettings();
        if (AUI.closeDrawerOnMobile) AUI.closeDrawerOnMobile();
        break;
      case 'atlas-ai-own-key':
        useOwnKey();
        if (AUI.closeDrawerOnMobile) AUI.closeDrawerOnMobile();
        break;
      case 'atlas-ai-reload':
        if (atlasState().watch) await atlasWatchTick();
        else await loadAtlasAi({ force: true });
        break;
      case 'atlas-ai-claim-retry': {
        const c = atlasState().claim;
        if (c && c.handoff) await atlasHandoff(c.handoff);
        else if (c && c.sessionId) await atlasClaim(c.sessionId);
        break;
      }
      case 'atlas-ai-handoff-replace': {
        const c = atlasState().claim;
        if (c && c.handoff) await atlasHandoff(c.handoff, true);
        break;
      }
      case 'atlas-ai-handoff-keep':
        atlasState().claim = null;
        renderAtlasAi();
        renderAtlasPitches();
        break;
      case 'save-ai': {
        const body = aiFormValues();
        if (body.ai_provider === 'atlas' && body.ai_api_key) {
          /* A key typed into the Atlas AI box goes through the same check as the Add button. */
          await atlasSaveKey($('#set-atlas-key-save'));
          break;
        }
        try {
          await saveSettings(body, 'AI model saved', el);
          if (body.ai_api_key && body.ai_provider === 'atlas') $('#set-atlas-key').value = '';
          fillSettings('ai');
          renderSub();
          if (body.ai_provider === 'atlas') loadAtlasAi({ force: true }).catch(() => {});
          else renderAtlasBadges();
        } catch (err) {
          /* toasted */
        }
        break;
      }
      case 'save-markets': {
        const sites = $$('#set-sites input:checked').map((i) => i.value);
        if (!sites.length) {
          toast('Tick at least one marketplace.', 'bad');
          break;
        }
        try {
          const shown = $('#set-currency').value;
          const patch = { enabled_sites: sites, display_currency: shown, currency: shown || country().cur };
          if (plan().comps) patch.ebay_marketplace = $('#set-ebay-site').value;
          if ($('#set-area')) lsSet(welcomeKey() + '_area', $('#set-area').value.trim().slice(0, 80));
          await saveSettings(patch, 'Marketplaces saved', el);
          renderAll();
        } catch (err) {
          /* toasted */
        }
        break;
      }
      case 'save-scanning': {
        const patch = {
          default_poll_sec: Number($('#set-default-poll').value),
          active_hours_enabled: $('#set-hours-on').getAttribute('aria-checked') === 'true',
          active_start_hour: Number($('#set-hours-start').value),
          active_end_hour: Number($('#set-hours-end').value),
          timezone: $('#set-tz').value.trim(),
        };
        const proxies = $('#set-proxies').value;
        if (!proxies.includes('•')) {
          const read = readProxyList(proxies);
          if (read.error) {
            toast(read.error, 'bad');
            $('#set-proxies').focus();
            break;
          }
          patch.proxy_list = read.list.join('\n');
        }
        try {
          await saveSettings(patch, 'Scanning saved', el);
          fillSettings('scanning');
        } catch (err) {
          /* toasted */
        }
        break;
      }
      case 'save-alerts': {
        const patch = { discord_webhook: $('#set-discord').value.trim(), telegram_chat_id: $('#set-tg-chat').value.trim() };
        const tok = $('#set-tg-token').value.trim();
        if (tok) patch.telegram_bot_token = tok;
        const url = patch.discord_webhook;
        if (url && !/^https:\/\/(?:(?:canary|ptb)\.)?discord(?:app)?\.com\/api\/webhooks\//.test(url)) {
          toast(errorText('invalid_discord_webhook'), 'bad');
          break;
        }
        try {
          await saveSettings(patch, 'Alerts saved', el);
          fillSettings('alerts');
        } catch (err) {
          /* toasted */
        }
        break;
      }
      case 'save-buying': {
        const patch = {
          resale_fee_pct: Number($('#set-fee').value),
          min_net_profit: Number($('#set-min-profit').value),
          dry_run_global: $('#set-dry-run').getAttribute('aria-checked') === 'true',
          cloud_agent_enabled: $('#set-cloud-agent').getAttribute('aria-checked') === 'true',
        };
        if (!patch.dry_run_global && state.me && state.me.dry_run_global !== false) {
          const ok = await confirmModal({ title: 'Turn off dry run?', body: 'Atlas will be able to spend real money within your account caps.', confirm: 'Turn off dry run', danger: true });
          if (!ok) break;
        }
        try {
          await saveSettings(patch, 'Profit and buying saved', el);
          renderDeals();
        } catch (err) {
          /* toasted */
        }
        break;
      }
      case 'detect-tz':
        $('#set-tz').value = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
        break;
      case 'copy-mcp-url':
        await copyText($('#set-mcp-url').value, 'Server address');
        break;
      case 'rotate-mcp': {
        const ok = await confirmModal({ title: 'Replace the connector token?', body: 'AI clients using the old token stop working until you paste the new config.', confirm: 'Replace token' });
        if (!ok) break;
        try {
          const res = await api('/api/me/mcp-token/rotate', { method: 'POST', body: {} });
          state.mcpToken = res.mcp_token || state.mcpToken;
          if (state.me) state.me.mcp_token = state.mcpToken;
          await loadConnector();
          toast('Token replaced. Copy the new config into your AI client.', 'good');
        } catch (err) {
          /* toasted */
        }
        break;
      }
      case 'logout':
        await logout();
        break;
      default:
        break;
    }
  });

  document.addEventListener('change', async (event) => {
    const t = event.target;
    markDirty(event);
    const snipeForm = t.closest && t.closest('#wl-form');
    if (snipeForm && t.name === 'currency') {
      t.dataset.auto = '0';
      syncSnipeCurTags(snipeForm);
    } else if (snipeForm && (t.name === 'sites' || t.name === 'domain')) {
      /* Until the user picks a currency, it follows the ticked marketplaces (and Vinted's country). */
      const sel = snipeForm.elements.currency;
      if (sel && sel.dataset.auto === '1') {
        sel.value = defaultSnipeCur($$('input[name="sites"]:checked', snipeForm).map((el) => el.value), formValue(snipeForm, 'domain'));
        syncSnipeCurTags(snipeForm);
      }
      syncEditorBits(snipeForm);
    }
    if (snipeForm) {
      clearFieldError(t);
      editor.snapshot = editorState(snipeForm);
    }
    if (t.id === 'deal-grade-filter') {
      state.gradeFilter = t.value;
      await loadDeals().catch(() => {});
      renderDeals();
    } else if (t.id === 'set-country') {
      setCountry(t.value);
      const c = country();
      const keep = $$('#set-sites input:checked').map((i) => i.value);
      renderSettingsSites(keep.filter((id) => c.sites.includes(id)).length ? keep : defaultSites());
      /* A specific "Show prices in" currency follows the new country; "own currency" stays. */
      if ($('#set-currency').value) $('#set-currency').value = c.cur;
      updateCurrencyNotes();
      toast(`Country set to ${c.label}`, 'good');
    } else if (t.id === 'set-currency' || t.id === 'set-ebay-site') {
      updateCurrencyNotes();
    } else if (t.id === 'set-ai-provider') {
      syncAiProviderRows(t.value);
      fillModelList(t.value);
      const prov = ((state.ai && state.ai.providers) || []).find((x) => x.id === t.value) || {};
      $('#set-ai-base').placeholder = prov.base_url || 'Provider default';
      const models = (state.ai && state.ai.models) || [];
      const first = models.find((m) => m.ids && m.ids[t.value]);
      const cur = $('#set-ai-model').value.trim();
      const known = (id) => models.some((m) => Object.values(m.ids || {}).includes(id));
      const fits = (id) => models.some((m) => m.ids && m.ids[t.value] === id);
      /* Keep a model that already fits this provider, and bring back the saved own model (switching away
         from Atlas AI and back must not replace it); otherwise suggest the provider's first model. */
      const saved = String((state.ai && state.ai.byok_model) || '').trim();
      if (fits(cur)) { /* keep */ } else if (saved && (fits(saved) || !known(saved))) $('#set-ai-model').value = saved;
      else if (first && (!cur || known(cur))) $('#set-ai-model').value = first.ids[t.value];
      updateModelNote();
    }
  });
  document.addEventListener('input', (event) => {
    markDirty(event);
    const snipeForm = event.target.closest && event.target.closest('#wl-form');
    if (snipeForm) {
      clearFieldError(event.target);
      editor.snapshot = editorState(snipeForm);
    }
    if (event.target.id === 'set-ai-model') updateModelNote();
  });
  document.addEventListener('keydown', (event) => {
    if (/^[1-9]$/.test(event.key) && state.tab === 'deals' && !event.metaKey && !event.ctrlKey && !event.altKey
      && !(event.target.closest && event.target.closest('input, textarea, select, [contenteditable="true"]'))
      && $('#modal-root').hidden && $('#ax-lightbox').hidden && !document.body.classList.contains('is-front')) {
      const tabs = $$('#deal-site-filter [data-site-tab]');
      const tab = tabs[Number(event.key) - 1];
      if (tab) {
        event.preventDefault();
        setSiteFilter(tab.dataset.siteTab);
      }
      return;
    }
    if (event.key === 'Escape' && !$('#modal-root').hidden) {
      // Only the dialog closes; the pane behind it (agent_ui.js listens too) stays.
      event.stopImmediatePropagation();
      closeModal();
      return;
    }
    /* The phone sheet is modal: Tab stays inside it. (On a computer the list beside it stays usable.) */
    if (event.key === 'Tab' && window.innerWidth < 768 && editorShown() && $('#modal-root').hidden) {
      const pane = $('#ax-pane');
      const items = $$('button, [href], input, select, textarea, summary, [tabindex]:not([tabindex="-1"])', pane).filter((el) => !el.disabled && el.offsetParent !== null);
      if (items.length) {
        const first = items[0];
        const last = items[items.length - 1];
        if (!pane.contains(document.activeElement)) {
          event.preventDefault();
          first.focus();
        } else if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
      return;
    }
    const row = event.target.closest && event.target.closest('.dealrow, .itemrow--click');
    if (row && (event.key === 'Enter' || event.key === ' ') && event.target === row) {
      event.preventDefault();
      row.click();
    }
    const ta = event.target;
    if (ta && ta.tagName === 'TEXTAREA' && event.key === 'Enter' && !event.shiftKey) {
      const form = ta.closest('#snipe-prompt-form, [data-form="snipe-prompt"]');
      if (form) {
        event.preventDefault();
        form.requestSubmit();
      }
    }
  });
  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (form.id === 'snipe-prompt-form' || form.dataset.form === 'snipe-prompt') {
      event.preventDefault();
      const ta = form.querySelector('textarea');
      const text = ta ? ta.value : '';
      if (!text.trim()) {
        ta && ta.focus();
        toast(`Describe what to snipe first, for example "PS5 Slim under ${exMoney(260)}".`, 'bad');
        return;
      }
      promptToForm(text);
      if (ta) ta.value = '';
    }
  });

  /* Links like #deals or #settings/connector switch tabs. */
  window.addEventListener('hashchange', () => {
    if (!state.me) return;
    const parts = String(location.hash || '').replace(/^#/, '').split('?')[0].split('/');
    const [tab, sec] = parts;
    if (!TABS.includes(tab)) return;
    if (tab === 'settings') openSettings(sec || state.settingsSec);
    else if (tab !== state.tab) setTab(tab);
    if (tab === 'watchlists' && sec) openEditorFromHash(parts);
  });

  /* ------------------------------------------------------------------ boot */
  function welcomeKey(me) {
    return 'atlas_setup_v1_' + (((me && me.user) || state.me || {}).id || state.mode);
  }
  /* Setup that was left part-way (a refresh, or a trip to checkout): where it was and what was typed.
     Proxies are never kept here: they go to the server and come back masked. */
  function welcomeProgress(me) {
    try {
      const p = JSON.parse(lsGet(welcomeKey(me) + '_progress', '') || 'null');
      if (p && typeof p === 'object' && Date.now() - num(p.ts, 0) < 7 * 86400 * 1000) return p;
    } catch (err) {
      /* start again */
    }
    return null;
  }
  /* Proxies as people paste them: a URL, host:port, or host:port:user:pass. Gives back the list as the
     URLs the server accepts, or the first line that is wrong and why (never the line itself: it can hold a password). */
  function readProxyList(raw) {
    const lines = String(raw || '').split(/\r?\n/).map((l) => l.trim());
    const list = [];
    for (let i = 0; i < lines.length; i += 1) {
      const line = lines[i];
      if (!line) continue;
      const n = i + 1;
      const eg = 'Use http://user:pass@host:port.';
      if (/\s/.test(line)) return { error: `Line ${n} has a space in it. Put one proxy on each line.` };
      let url = line;
      if (!/^[a-z][a-z0-9+.-]*:\/\//i.test(line)) {
        const parts = line.split(':');
        if (line.includes('@') || parts.length === 2) url = `http://${line}`;
        else if (parts.length === 4) url = `http://${encodeURIComponent(parts[2])}:${encodeURIComponent(parts[3])}@${parts[0]}:${parts[1]}`;
        else return { error: `Line ${n} is not a proxy address. ${eg}` };
      }
      if (!/^https?:\/\//i.test(url)) return { error: `Line ${n} must start with http:// or https://. Other proxy types are not supported.` };
      const m = url.match(/^https?:\/\/(?:[^@/]*@)?(\[[0-9a-f:.]+\]|[^:@/?#[\]]+)(?::(\d{1,5}))?\/?$/i);
      if (!m) return { error: `Line ${n} is not a proxy address. ${eg}` };
      if (!m[2] || Number(m[2]) < 1 || Number(m[2]) > 65535) return { error: `Line ${n} needs a port after the host, like :8000.` };
      list.push(url.replace(/\/$/, ''));
    }
    if (list.length > 500) return { error: 'That is more than 500 proxies. Paste 500 or fewer.' };
    return { list };
  }
  /* First-run setup: eight short steps that end with the first scan starting. Nothing typed is lost on
     a refresh, and a trip to checkout comes back to the same step. */
  const WELCOME_STEPS = ['where', 'sites', 'search', 'skips', 'score', 'proxies', 'meet', 'cost', 'ready'];
  /* First-run setup: the only thing on screen until it is finished or skipped. Each step shows what it
     is about (a live preview of the person's own answers) beside the one thing it asks for. */
  function welcome(opts = {}) {
    if ($('#atlas-welcome')) return;
    const dialog = document.createElement('dialog');
    dialog.id = 'atlas-welcome';
    dialog.setAttribute('aria-labelledby', 'welcome-title');
    document.body.append(dialog);
    document.documentElement.classList.add('wz-open');
    const key = welcomeKey();
    const saved = opts.resume && typeof opts.resume === 'object' ? opts.resume : null;
    const steps = WELCOME_STEPS;
    /* Where it was left: by name, else by the number an earlier, shorter setup saved. */
    let step = 0;
    if (saved) {
      const n = Math.round(num(saved.step, 0));
      step = steps.includes(saved.id) ? steps.indexOf(saved.id) : n >= 6 ? n + 1 : n;
      step = Math.max(0, Math.min(steps.length - 1, step));
    }
    let region = saved && countryById(saved.region) ? saved.region : state.country;
    const regionSites = () => (COUNTRIES.find((c) => c.id === region)?.sites || []).filter((id) => planSiteOptions().some((s) => s.id === id));
    let sites = saved && Array.isArray(saved.sites) ? saved.sites.filter((id) => regionSites().includes(id)) : defaultSites();
    const draft = { location: lsGet(key + '_area', ''), query: '', max_price: '' };
    if (saved && saved.draft && typeof saved.draft === 'object') {
      Object.keys(draft).forEach((k) => { if (typeof saved.draft[k] === 'string') draft[k] = saved.draft[k].slice(0, 150); });
    }
    let skips = saved ? String(saved.skips || '').slice(0, 300) : '';
    let ownOpen = false;
    let ownSaved = '';
    let busy = false;
    let focusStep = () => {};
    let watchers = [];
    let packsIo = null;
    const persist = () => lsSet(key + '_progress', JSON.stringify({ id: steps[step], step, region, sites, draft, skips, ts: Date.now() }));
    /* On a phone the keyboard covers the bottom of the screen: keep the buttons above it. */
    const vv = window.visualViewport;
    const onViewport = () => dialog.style.setProperty('--wz-kb', `${Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop))}px`);
    /* Finished or skipped in another tab (the one checkout came back to): close here too. */
    const onStorage = (e) => {
      if (e.key === key + '_progress' && !e.newValue && lsGet(key, '') === 'done') finish();
    };
    const unwatch = () => {
      watchers.forEach((w) => w.disconnect());
      watchers = [];
    };
    function finish() {
      lsSet(key, 'done');
      lsSet(key + '_progress', '');
      window.removeEventListener('storage', onStorage);
      if (vv) {
        vv.removeEventListener('resize', onViewport);
        vv.removeEventListener('scroll', onViewport);
      }
      unwatch();
      document.documentElement.classList.remove('wz-open');
      if (dialog.open) dialog.close();
      dialog.remove();
    }
    dialog.oncancel = (e) => { e.preventDefault(); finish(); };
    const unitNow = () => displayCur() || countryById(region).cur;
    const prefsNow = () => (state.ai && state.ai.prefs) || {};
    const fm = (v) => formatMoney(v, unitNow());
    const siteNames = () => sites.map((id) => siteLabel(id)).join(', ');
    const limitNow = () => Number(draft.max_price) || 0;
    const go = (to) => {
      step = Math.max(0, Math.min(steps.length - 1, to));
      persist();
      draw();
    };

    /* ---- what each step shows */
    /* The marketplaces around the person's place: lit when picked. */
    const radarHtml = (lit) => {
      const ids = regionSites().slice(0, 8);
      const place = draft.location || countryById(region).label;
      return `<div class="wz-radar" aria-hidden="true"><span class="wz-radar__ring"></span><span class="wz-radar__ring"></span><span class="wz-radar__ring"></span><span class="wz-radar__sweep"></span>
        ${ids.map((sid, n) => {
    const ang = (n / ids.length) * Math.PI * 2 - Math.PI / 2;
    const r = n % 2 ? 43 : 29;
    return `<span class="wz-radar__site${!lit || lit.includes(sid) ? ' is-lit' : ''}" style="--x:${(50 + Math.cos(ang) * r).toFixed(1)}%;--y:${(50 + Math.sin(ang) * r).toFixed(1)}%;--d:${(n * 0.4).toFixed(1)}s">${siteIcon(sid, 30)}</span>`;
  }).join('')}
        <span class="wz-radar__me">${icon('mappin', 15)}<b>${esc(place)}</b></span></div>`;
    };
    /* One listing, as the feed will show it, with their words and their price. */
    const cardHtml = () => {
      const max = limitNow() || 480;
      const price = Math.round(max * 0.84);
      const w = { level: 'good', v: 'good', word: 'Good deal', grade: 'B', pts: 78, big: fm(price), money: false, whyHtml: `Saves <b class="pq__save">${esc(fm(max - price))}</b> vs your max ${esc(fm(max))}` };
      const site = sites[0] || regionSites()[0] || '';
      return `<div class="wz-card" aria-hidden="true"><span class="wz-card__eg">Example of what you will see</span>${pqHtml(w)}<b class="wz-card__t">${esc(draft.query || 'iPhone 15 Pro')}</b><span class="wz-card__m">${site ? `${siteIcon(site, 16)}${esc(siteLabel(site))}, ` : ''}12 minutes ago</span><span class="wz-card__open">Open listing</span></div>`;
    };
    const filterHtml = () => {
      const typed = skips.split(',').map((w) => w.trim()).filter(Boolean).slice(0, 2);
      const eg = typed.length ? typed : ['cracked', 'parts only'];
      const q = draft.query || 'iPhone 15 Pro';
      return `<div class="wz-filter" aria-hidden="true">${eg.map((w) => `<div class="wz-filter__row wz-filter__row--out"><span>${esc(q)}, ${esc(w)}</span><b>Left out</b></div>`).join('')}<div class="wz-filter__row wz-filter__row--in"><span>${esc(q)}, clean</span><b>${icon('check', 14)}In your feed</b></div></div>`;
    };
    /* The real price-quality block, reacting to a price they drag. */
    const scoreOf = (price) => {
      const limit = limitNow();
      const save = limit - price;
      const pct = limit ? (save / limit) * 100 : 0;
      const v = save < 0 ? 'poor' : pct >= PQ_GREAT_PCT ? 'great' : pct >= PQ_GOOD_PCT ? 'good' : 'fair';
      const why = save > 0 ? { whyHtml: `Saves <b class="pq__save">${esc(fm(save))}</b> vs your max ${esc(fm(limit))}` }
        : save < 0 ? { why: `${fm(-save)} over your max ${fm(limit)}` } : { why: `Right at your max ${fm(limit)}` };
      return { level: LEVEL_OF[v], v, word: VERDICT_WORD[v], grade: 'B', pts: Math.max(30, Math.min(96, Math.round(62 + pct * 1.1))), big: fm(price), money: false, ...why };
    };
    const routeHtml = () => `<div class="wz-route" aria-hidden="true"><span class="wz-route__node">${icon('user', 16)}You</span><span class="wz-route__line"></span><span class="wz-route__node wz-route__node--mid">${icon('shield', 16)}Your proxy</span><span class="wz-route__line"></span><span class="wz-route__node">${icon('store', 16)}Marketplace</span></div>`;
    const visualFor = (id) => {
      if (id === 'where') return radarHtml(null);
      if (id === 'sites' || id === 'ready') return radarHtml(sites);
      if (id === 'search') return cardHtml();
      if (id === 'skips') return filterHtml();
      if (id === 'proxies') return routeHtml();
      if (id === 'cost') return atlasCompareHtml();
      return '';
    };
    const refreshVisual = () => {
      const host = dialog.querySelector('.wz__visual[data-live]');
      if (!host) return;
      const html = visualFor(steps[step]);
      if (host._html === html) return;
      host.innerHTML = html;
      host._html = html;
    };

    /* The Atlas AI offer: the packs, the key box, their own key. Buying never blocks setup. */
    function aiHtml() {
      const a = atlasState();
      const st = a.status;
      const eff = (state.ai && state.ai.effective) || {};
      const own = eff.configured && eff.provider !== 'atlas';
      const ready = Boolean(st && st.has_key && num(st.balance, 0) > 0);
      const msg = atlasMsg();
      const note = msg && !(ready && a.claim && a.claim.phase === 'done') ? `<div class="aiplan__msg${msg.tone ? ` aiplan__msg--${msg.tone}` : ''}" role="status">${msg.html}</div>` : '';
      if (ready && !own) {
        const added = a.claim && a.claim.phase === 'done' && a.claim.added ? `You're set: ${plural(a.claim.added, 'credit')} added` : `You're set: ${plural(st.balance, 'credit')}`;
        const gets = atlasPackGets({ credits: st.balance }, st.costs);
        return `<div class="wz-ai">
          <div class="wz-ai__state" role="status"><b>${esc(added)}</b><span>${esc(plural(st.balance, 'credit'))} on your balance${gets ? `: enough for ${esc(gets)}, in any mix` : ''}.</span><span>Chat and photo checks now use Atlas AI. Nothing to copy or paste.</span></div>
          <p>Open any ${esc(draft.query || 'listing')} Atlas finds and press Verify photo to see the grade and what it spotted.</p>
        </div>`;
      }
      const packs = atlasPacks();
      const paste = st && st.has_key ? '' : atlasPasteHtml('onboarding');
      let offer;
      if (packs.length) offer = `${atlasPacksHtml({ from: 'onboarding' })}${paste}<p class="aipitch__fine">${esc(atlasFine())}</p>`;
      else if (!a.loaded || (a.loading && !st)) offer = '<p role="status">Checking the packs</p>';
      else offer = `<p role="status">Credit packs are not on sale right now. Atlas works without AI, and you can add it later in Settings, AI model.</p>${paste}`;
      const providers = ((state.ai && state.ai.providers) || []).filter((p) => p.id !== 'atlas' && p.id !== 'custom');
      const ownForm = providers.length ? `<details class="wz-own"${ownOpen ? ' open' : ''}>
          <summary>Use my own key instead</summary>
          <div class="wz-own__form">
            <label class="field">Provider<select class="select" name="own_provider">${providers.map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`).join('')}</select></label>
            <label class="field">API key<span class="inputgroup"><input class="input mono" name="own_key" type="password" autocomplete="off" spellcheck="false" placeholder="Paste your key" /><button class="btn" type="button" data-own-save>Save key</button></span>
              <small>Free to use with your own account at that provider. Stored on your server, never sent back to the browser. For Ollama or another URL, add it later in Settings.</small></label>
          </div>
        </details>` : '';
      return `<div class="wz-ai">
        ${note}
        ${own ? `<div class="wz-ai__state" role="status"><b>Your own key is connected</b><span>${esc(ownSaved || `Chat and photo checks use ${aiName(eff)}.`)} You can add Atlas AI any time in Settings.</span></div>` : ''}
        ${offer}
        ${own ? '' : ownForm}
      </div>`;
    }
    function drawAi() {
      if (steps[step] !== 'cost' || busy) return;
      refreshVisual();
      const host = dialog.querySelector('[data-ai]');
      if (!host) return;
      const html = aiHtml();
      if (host._html !== html) {
        const typed = host.querySelector('[name=own_key]')?.value || '';
        const prov = host.querySelector('[name=own_provider]')?.value || '';
        const hadFocus = host.contains(document.activeElement) ? document.activeElement.getAttribute('name') || document.activeElement.dataset.pack || '' : '';
        atlasSwap(host, html);
        if (typed && host.querySelector('[name=own_key]')) host.querySelector('[name=own_key]').value = typed;
        if (prov && host.querySelector('[name=own_provider]')) host.querySelector('[name=own_provider]').value = prov;
        if (hadFocus) (host.querySelector(`[name="${CSS.escape(hadFocus)}"]`) || host.querySelector(`[data-pack="${CSS.escape(hadFocus)}"]`))?.focus();
        const det = host.querySelector('.wz-own');
        if (det) det.addEventListener('toggle', () => { ownOpen = det.open; if (det.open) host.querySelector('[name=own_key]')?.focus(); });
        const saveBtn = host.querySelector('[data-own-save]');
        if (saveBtn) saveBtn.onclick = () => saveOwnKey(saveBtn);
        watchPacks();
      }
      /* Credits or a key in place: Continue is the main button. Otherwise skipping is one quiet press. */
      const st = atlasState().status;
      const eff = (state.ai && state.ai.effective) || {};
      const done = Boolean(eff.configured || (st && st.has_key && num(st.balance, 0) > 0));
      const submit = dialog.querySelector('[type=submit]');
      if (submit) {
        submit.textContent = done ? 'Continue' : 'Skip for now';
        submit.classList.toggle('btn--primary', done);
      }
    }
    /* On a phone the packs can sit below the first screenful: keep them one tap away. */
    function watchPacks() {
      const see = dialog.querySelector('[data-seepacks]');
      const body = dialog.querySelector('.wz__body');
      const grid = dialog.querySelector('[data-ai] .packs--buy');
      if (!see || !body) return;
      if (!grid || !('IntersectionObserver' in window)) {
        if (packsIo) packsIo.disconnect();
        packsIo = null;
        see.hidden = true;
        return;
      }
      const cheapest = atlasPacks().slice().sort((x, y) => num(x.price_cents, 0) - num(y.price_cents, 0))[0];
      see.textContent = cheapest ? `Packs from ${packPrice(cheapest)}` : 'See packs';
      see.onclick = () => grid.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
      if (packsIo) packsIo.disconnect();
      const io = new IntersectionObserver((seen) => { see.hidden = !grid.isConnected || seen.some((x) => x.isIntersecting); }, { root: body, threshold: 0.15 });
      io.observe(grid);
      packsIo = io;
      watchers.push(io);
    }
    async function saveOwnKey(btn) {
      const warn = (msg) => { dialog.querySelector('[role=alert].wz__alert').textContent = msg; };
      const host = dialog.querySelector('[data-ai]');
      const input = host.querySelector('[name=own_key]');
      const prov = host.querySelector('[name=own_provider]').value;
      const value = input.value.trim();
      warn('');
      if (!value) {
        input.focus();
        return warn('Paste your key first.');
      }
      if (/^atl_ai_/.test(value)) return warn('That is an Atlas AI key. Paste it under “Bought on the website? Paste your key”.');
      const models = (state.ai && state.ai.models) || [];
      const first = models.find((m) => m.ids && m.ids[prov]);
      const patch = { ai_provider: prov, ai_api_key: value };
      if (first) patch.ai_model = first.ids[prov];
      btn.disabled = true;
      busy = true;
      try {
        const res = await api('/api/me/settings', { method: 'PATCH', body: patch, silent: true });
        applyMe({ user: res.user || state.me, mode: res.mode, ai: res.ai, tier_limits: (res.user && res.user.tier_limits) || state.limits });
        dirtySecs.delete('ai');
        await reloadAi();
        ownSaved = 'Key saved.';
        ownOpen = false;
      } catch (err) {
        warn(errorText(err.message));
      } finally {
        busy = false;
        if (btn.isConnected) btn.disabled = false;
        drawAi();
      }
    }
    dialog.addEventListener('catalog', drawAi);
    /* A pasted key was accepted: show it for a beat, then move on. */
    dialog.addEventListener('atlas-key', () => {
      drawAi();
      setTimeout(() => { if (dialog.isConnected && steps[step] === 'cost') go(step + 1); }, 1500);
    });
    /* The demo lights up what it is doing as it does it. */
    dialog.addEventListener('demo:phase', (e) => {
      const n = num(e.detail && e.detail.phase, 0);
      dialog.querySelectorAll('[data-cap]').forEach((c) => c.classList.toggle('is-on', Number(c.dataset.cap) <= n));
    });

    function draw() {
      unwatch();
      const id = steps[step];
      const ids = regionSites();
      const unit = unitNow();
      const limit = limitNow();
      const prefs = prefsNow();
      let title = '';
      let lede = '';
      let panel = '';
      let extra = '';
      let layout = 'split';
      let primary = 'Continue';
      if (id === 'where') {
        title = 'Where are you looking?';
        lede = 'One search across your marketplaces. Atlas checks them for you and puts every listing under your limit in one feed.';
        panel = `<label class="field">Country<select class="select" name="region">${COUNTRIES.map((c) => `<option value="${esc(c.id)}" ${region === c.id ? 'selected' : ''}>${esc(c.label)}</option>`).join('')}</select></label>
          <label class="field">City or ZIP code<input class="input" name="location" maxlength="80" autocomplete="off" placeholder="${region === 'NL' ? 'Utrecht or 3511AB' : 'Phoenix, AZ or 85004'}" value="${esc(draft.location)}" />
            <small>Local marketplaces search around here. You can change it for each snipe.</small></label>`;
      } else if (id === 'sites') {
        title = 'Which marketplaces?';
        lede = `Pick where Atlas should look${draft.location ? ` around ${esc(draft.location)}` : ''}. You can change this for each snipe.`;
        panel = `<div class="mtiles">${siteTilesHtml(ids, sites, { name: 'sites' })}</div>`;
      } else if (id === 'search') {
        title = 'What are you hunting for?';
        lede = 'One item you keep checking for. Atlas saves it as a search, called a snipe, and keeps watching.';
        panel = `<label class="field">Search words<input class="input" name="query" placeholder="iPhone 15 Pro" maxlength="150" autocomplete="off" value="${esc(draft.query)}" /></label>
          <label class="field">The most you would pay (${esc(unit)})<input class="input" type="number" inputmode="decimal" min="1" step="0.01" name="max_price" value="${esc(draft.max_price)}" placeholder="480" />
            <small>Every listing is scored against this price.</small></label>`;
      } else if (id === 'skips') {
        title = 'What should Atlas leave out?';
        lede = 'Listings with any of these words never reach your feed.';
        panel = `<label class="field">Words to skip (optional)<input class="input" name="skips" placeholder="cracked, locked, parts only" maxlength="300" autocomplete="off" value="${esc(skips)}" />
            <small>Separate them with commas. Start small so you do not miss a good ${esc(draft.query || 'match')}.</small></label>`;
      } else if (id === 'score') {
        title = 'How Atlas scores a deal';
        lede = `Drag the price. Every ${esc(draft.query || 'listing')} Atlas finds is scored against your max of <b>${esc(fm(limit))}</b>.`;
        const lo = Math.max(1, Math.round(limit * 0.5));
        const hi = Math.max(lo + 2, Math.round(limit * 1.3));
        const start = Math.round(limit * 0.78);
        panel = `<div class="wz-score" data-score><span class="wz-card__eg">Example with your numbers</span><div data-score-pq>${pqHtml(scoreOf(start))}</div><b class="wz-card__t">${esc(draft.query || 'Listing')}</b></div>
          <label class="field wz-slide">Listing price<input type="range" name="eg_price" min="${lo}" max="${hi}" step="${Math.max(1, Math.round(limit / 100))}" value="${start}" aria-valuetext="${esc(fm(start))}" /></label>
          <div class="wz-scale" aria-hidden="true"><i data-scale-at style="left:${(((start - lo) / (hi - lo)) * 100).toFixed(1)}%"></i><span>Great</span><span>Good</span><span>Fair</span><span>Over your max</span></div>
          <p class="wz__fine">Great is 20% or more under your max with a grade of A or B, good is 10% or more. Savings leave out shipping, fees and repairs.</p>`;
      } else if (id === 'proxies') {
        title = 'Have proxies?';
        lede = 'A proxy helps when a marketplace starts blocking your scans. Most people start without one, and you can add them later in Settings.';
        const count = num(prefs.proxy_count, 0);
        panel = `${count ? `<div class="wz-saved" role="status"><span><b>${count} prox${count === 1 ? 'y' : 'ies'} saved.</b> Passwords are hidden. Paste a new list to replace ${count === 1 ? 'it' : 'them'}.</span><pre>${esc(prefs.proxy_list || '')}</pre></div>` : ''}
          <label class="field">Have proxies? Paste them here, one per line<textarea class="textarea mono" name="proxies" rows="4" spellcheck="false" autocapitalize="off" autocomplete="off" placeholder="http://user:pass@host:port"></textarea>
            <small>Accepted: <span class="wz-proxy__eg">http://user:pass@host:port</span><span class="wz-proxy__eg">host:port:user:pass</span></small></label>
          <button class="btn wz-wide" type="button" data-noproxy>Skip, I don’t use proxies</button>`;
      } else if (id === 'meet') {
        title = 'Built for flipping';
        lede = 'Meet Atlas AI. It looks at a listing’s photos before you drive out.';
        layout = 'demo';
        const ask = limit ? Math.round(limit * 0.8) : 0;
        extra = `<ul class="wz-does"><li data-cap="4">${icon('search', 16)}<span>Spots fakes and hidden damage</span></li><li data-cap="5">${icon('camera', 16)}<span>Grades the photos A to F</span></li><li data-cap="7">${icon('chat', 16)}<span>Tells you what to offer and what to ask</span></li></ul>
          ${atlasStakesHtml({ query: draft.query, ask, cur: unit })}`;
        panel = atlasDemoHtml({ query: draft.query, ask, cur: unit });
        primary = 'See what it costs';
      } else if (id === 'cost') {
        title = 'What it costs';
        lede = 'Pay once. No subscription, no account, nothing to set up.';
        layout = 'cost';
        panel = '<div data-ai></div>';
        primary = 'Skip for now';
      } else {
        title = 'Ready to scan';
        lede = 'Atlas starts watching as soon as you press the button, and keeps going while this computer is on.';
        const st = atlasState().status;
        const eff = (state.ai && state.ai.effective) || {};
        const aiLine = eff.configured ? (eff.provider === 'atlas' ? `Atlas AI${st && st.balance != null ? `, ${plural(st.balance, 'credit')}` : ''}` : `Your own key (${aiName(eff)})`) : 'Off for now';
        const count = num(prefs.proxy_count, 0);
        panel = `<dl class="wz-sum">
            <div><dt>Search</dt><dd>${esc(draft.query)}</dd></div>
            <div><dt>Max price</dt><dd>${esc(fm(limit))}</dd></div>
            <div><dt>Marketplaces</dt><dd>${esc(siteNames())}</dd></div>
            ${draft.location ? `<div><dt>Area</dt><dd>${esc(draft.location)}</dd></div>` : ''}
            ${skips ? `<div><dt>Leaving out</dt><dd>${esc(skips)}</dd></div>` : ''}
            <div><dt>Proxies</dt><dd>${count ? `${count} saved` : 'None'}</dd></div>
            <div><dt>AI</dt><dd>${esc(aiLine)}</dd></div>
          </dl>
          <button class="btn wz-wide" type="button" data-review>Change the details first</button>
          ${discordLinkHtml('Join the Discord for step-by-step setup', 'btn wz-wide')}`;
        primary = 'Start my first scan';
      }
      const visual = visualFor(id);
      const bare = id === 'meet' || id === 'cost';
      dialog.innerHTML = `<form novalidate data-step="${id}">
        <div class="wz__bar">
          <span class="wz__brand"><span class="brand-mark" aria-hidden="true">${icon('radar', 16)}</span><b>Atlas</b></span>
          <div class="wz__prog"><span class="wz__count">Step ${step + 1} of ${steps.length}</span><progress value="${step + 1}" max="${steps.length}" aria-label="Setup progress"></progress></div>
          <button class="wz__skip" type="button" data-skip>Skip setup</button>
        </div>
        <div class="wz__body">
          <div class="wz__stage wz__stage--${layout}">
            <div class="wz__lead"><h2 id="welcome-title" tabindex="-1">${esc(title)}</h2>${lede ? `<p class="wz__lede">${lede}</p>` : ''}${visual || id === 'cost' ? `<div class="wz__visual" data-live>${visual}</div>` : ''}${extra}</div>
            <div class="wz__panel${bare ? ' wz__panel--bare' : ''}">${panel}</div>
          </div>
        </div>
        <div class="wz__alert" role="alert"></div>
        <div class="wz__foot"><div class="wz__footin"><button type="button" class="btn" data-back ${step ? '' : 'hidden'}>Back</button>
          <button type="button" class="btn wz__see" data-seepacks hidden></button>
          <button class="btn btn--primary" type="submit">${esc(primary)}</button></div></div>
      </form>`;
      const form = dialog.querySelector('form');
      const live = dialog.querySelector('.wz__visual[data-live]');
      if (live) live._html = visual;
      atlasDemoMount(dialog);
      const warn = (msg, field) => {
        form.querySelector('.wz__alert').textContent = msg;
        if (field && form.elements[field]) form.elements[field].focus();
      };
      function capture() {
        const data = new FormData(form);
        if (data.has('skips')) skips = String(data.get('skips')).split(',').map((w) => w.trim()).filter(Boolean).join(', ');
        Object.keys(draft).forEach((field) => { if (data.has(field)) draft[field] = String(data.get(field)).trim(); });
        if (id === 'where' && region !== data.get('region')) {
          region = data.get('region');
          sites = defaultSitesFor(regionSites());
        }
        if (id === 'sites') sites = data.getAll('sites');
        persist();
        refreshVisual();
      }
      const live5 = id === 'proxies' || id === 'cost' || id === 'meet';
      form.addEventListener('input', (e) => {
        warn('');
        if (e.target.name === 'eg_price') {
          const price = Number(e.target.value);
          form.querySelector('[data-score-pq]').innerHTML = pqHtml(scoreOf(price));
          form.querySelector('[data-scale-at]').style.left = `${(((price - Number(e.target.min)) / (Number(e.target.max) - Number(e.target.min))) * 100).toFixed(1)}%`;
          e.target.setAttribute('aria-valuetext', fm(price));
          return;
        }
        if (!live5 && !e.target.closest('[data-atlas-paste]')) capture();
      });
      form.addEventListener('change', (e) => { if (!live5 && e.target.name !== 'eg_price') capture(); });
      form.querySelector('[data-skip]').onclick = finish;
      form.querySelector('[data-back]').onclick = () => { if (busy) return; if (!live5) capture(); go(step - 1); };
      const noProxy = form.querySelector('[data-noproxy]');
      if (noProxy) noProxy.onclick = () => go(step + 1);
      const review = form.querySelector('[data-review]');
      if (review) review.onclick = () => {
        finish();
        lsSet(key + '_area', draft.location);
        if (state.country !== region) setCountry(region);
        setTab('watchlists');
        openWatchlistForm(null, { ...draft, sites, exclude_keywords: skips, currency: displayCur() || country().cur });
      };
      /* Enter moves on from anywhere in the step, except where it has its own job. */
      form.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' || e.isComposing) return;
        const t = e.target;
        if (t.name === 'own_key') {
          e.preventDefault();
          const b = form.querySelector('[data-own-save]');
          if (b) saveOwnKey(b);
          return;
        }
        if (t.matches('[data-atlas-paste-input]')) return; /* Enter adds the key (handled for every key box at once) */
        if (t.tagName === 'TEXTAREA') {
          if (e.metaKey || e.ctrlKey) { e.preventDefault(); form.requestSubmit(); }
          return;
        }
        if (t.closest('button, a, summary, select') || t.type === 'checkbox') return;
        e.preventDefault();
        form.requestSubmit();
      });
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (busy) return;
        if (!live5) capture();
        warn('');
        const submit = form.querySelector('[type=submit]');
        if (id === 'sites') {
          if (!sites.length) return warn('Pick at least one marketplace.');
          if (!draft.location && sites.some((s) => ['facebook', 'craigslist', 'offerup'].includes(s))) return warn('Local marketplaces need an area. Go back and add a city or ZIP code.');
        }
        if (id === 'search') {
          if (!draft.query) return warn('Type what you are looking for.', 'query');
          if (!(Number(draft.max_price) > 0)) return warn('Add the most you would pay, above 0.', 'max_price');
        }
        if (id === 'proxies') {
          const raw = String(new FormData(form).get('proxies') || '');
          if (raw.trim()) {
            const read = readProxyList(raw);
            if (read.error) return warn(read.error, 'proxies');
            busy = true;
            submit.disabled = true;
            try {
              const res = await api('/api/me/settings', { method: 'PATCH', body: { proxy_list: read.list.join('\n') }, silent: true });
              applyMe({ user: res.user || state.me, mode: res.mode, ai: res.ai, tier_limits: (res.user && res.user.tier_limits) || state.limits });
            } catch (err) {
              return warn(errorText(err.message), 'proxies');
            } finally {
              busy = false;
              if (submit.isConnected) submit.disabled = false;
            }
          }
        }
        if (step < steps.length - 1) return go(step + 1);
        /* Last step: save the snipe and start its first scan. */
        if (!draft.query || !(Number(draft.max_price) > 0)) { step = steps.indexOf('search'); return draw(); }
        if (!sites.length) { step = steps.indexOf('sites'); return draw(); }
        busy = true;
        submit.disabled = true;
        submit.textContent = 'Starting your first scan';
        dialog.querySelector('.wz-radar')?.classList.add('is-scanning');
        let wl = null;
        try {
          const res = await api('/api/watchlists', { method: 'POST', silent: true, body: {
            query: draft.query, name: draft.query.slice(0, 60), sites, location: draft.location.slice(0, 80),
            max_price: Number(draft.max_price), currency: displayCur() || countryById(region).cur, poll_interval_sec: defaultPoll(),
            exclude_keywords: skips.split(',').map((w) => w.trim().toLowerCase()).filter(Boolean).slice(0, 40),
          } });
          wl = res.watchlist;
        } catch (err) {
          busy = false;
          submit.disabled = false;
          submit.textContent = primary;
          dialog.querySelector('.wz-radar')?.classList.remove('is-scanning');
          return warn(errorText(err.message));
        }
        busy = false;
        finish();
        lsSet(key + '_area', draft.location);
        if (state.country !== region) setCountry(region);
        setTab('deals');
        try {
          await Promise.all([loadWatchlists(), loadAllDeals()]);
          renderAll();
        } catch (err) {
          /* the feed catches up */
        }
        emit('atlas:snipes');
        if (wl && wl.id) scanWatchlist(wl.id);
        else toast(`Atlas is watching for ${draft.query}.`, 'good');
      };
      drawAi();
      /* The scroll area ends cleanly: a fade says there is more below, and goes once it is all in view. */
      const body = dialog.querySelector('.wz__body');
      body.scrollTop = 0;
      const more = () => body.toggleAttribute('data-more', body.scrollHeight - body.scrollTop - body.clientHeight > 8);
      body.addEventListener('scroll', more, { passive: true });
      if ('ResizeObserver' in window) {
        const ro = new ResizeObserver(more);
        ro.observe(body);
        ro.observe(body.firstElementChild);
        watchers.push(ro);
      }
      more();
      /* Focus: the first empty field of the step, else the heading (read out by screen readers). */
      const fields = [...form.querySelectorAll('.wz__panel input:not([type=checkbox]):not([type=range]):not([type=password]), .wz__panel textarea')];
      const target = ['where', 'search', 'skips'].includes(id) ? fields.find((f) => !f.value) || fields[0] : null;
      focusStep = () => (target || dialog.querySelector('h2')).focus({ preventScroll: true });
      focusStep();
    }
    const defaultSitesFor = (ids) => ids.slice(0, 3);
    persist();
    draw();
    dialog.showModal();
    focusStep();
    window.addEventListener('storage', onStorage);
    if (vv) {
      vv.addEventListener('resize', onViewport);
      vv.addEventListener('scroll', onViewport);
      onViewport();
    }
    if (!atlasState().loaded && !atlasState().loading) loadAtlasAi().catch(() => {});
  }

  async function startApp() {
    const me = await api('/api/me', { silent: true });
    hideAuth();
    /* Back from checkout: setup left part-way resumes on its step; otherwise the person lands where they were. */
    const resume = welcomeProgress(me);
    const cameFrom = atlasIntent(false);
    const atlasCode = takeAtlasHandoff();
    const atlasSession = takeAtlasSession(resume ? '' : cameFrom && cameFrom.kind !== 'settings' && cameFrom.tab !== 'settings' && TABS.includes(cameFrom.tab) ? `#${cameFrom.tab}` : '#settings/ai');
    applyMe(me);
    const source = $('#set-account-source');
    source.removeAttribute('href');
    try {
      const url = new URL(me.source_url);
      if (['http:', 'https:'].includes(url.protocol) && !url.username && !url.password &&
          !url.pathname.includes('/OWNER/')) source.href = url.href;
    } catch { /* No public source configured for this installation. */ }
    $('#set-account-source-row').hidden = !source.hasAttribute('href');
    wireDiscord();
    const ver = $('#set-account-version');
    if (ver) {
      ver.textContent = me.version ? String(me.version) : '';
      ver.closest('.setrow').hidden = !me.version;
    }
    await refreshAll();
    const parts = String(location.hash || '').replace(/^#/, '').split('?')[0].split('/');
    const [tab, sec] = parts;
    setTab(TABS.includes(tab) ? tab : 'deals', { sec, force: true });
    if (tab === 'watchlists' && sec) setTimeout(() => openEditorFromHash(parts), 0);
    connectSSE();
    emit('atlas:ready');
    /* A first visit, including one that arrives from the website with a key to add, starts with setup. */
    const firstVisit = !state.watchlists.length && !state.allDeals.length && !lsGet(welcomeKey(), '');
    if (resume) welcome({ resume });
    else if (firstVisit && (atlasCode || (!atlasSession && (!tab || tab === 'deals') && !sec))) welcome();
    if (atlasCode) atlasHandoff(atlasCode).catch(() => {});
    else if (atlasSession) atlasClaim(atlasSession).catch(() => {});
    else loadAtlasAi().catch(() => {});
  }

  async function boot() {
    hydrateIcons(document);
    $('#setup-again').addEventListener('click', () => welcome());
    watchForMovement();
    if (lsGet('atlas_rail_snipes', '1') === '0') {
      $('#rail-snipes-toggle').setAttribute('aria-expanded', 'false');
      $('#rail-snipes').hidden = true;
    }
    $('#auth-form').addEventListener('submit', submitAuth);
    $('#auth-switch').addEventListener('click', () => setAuthMode(state.authMode === 'signup' ? 'login' : 'signup'));
    $('#btn-scan').addEventListener('click', scanAll);
    $('#pill-mode').addEventListener('click', () => openSettings('buying'));
    $('#pill-active').addEventListener('click', () => openSettings('scanning'));
    $('#btn-new-watchlist').addEventListener('click', () => openWatchlistForm(null));
    $('#btn-new-account').addEventListener('click', () => openAccountForm(null));
    $('#ax-upgrade-btn').addEventListener('click', openUpgrade);
    $('#set-ai-key-toggle').addEventListener('click', (e) => {
      const key = $('#set-ai-key');
      const show = key.type === 'password';
      key.type = show ? 'text' : 'password';
      e.currentTarget.textContent = show ? 'Hide' : 'Show';
      e.currentTarget.setAttribute('aria-pressed', String(show));
    });
    $('#set-ai-test').addEventListener('click', (e) => testAi(e.currentTarget));
    $('#set-atlas-trial').addEventListener('click', (e) => atlasTrial(e.currentTarget));
    $('#set-atlas-key-save').addEventListener('click', (e) => atlasSaveKey(e.currentTarget));
    /* Enter in any "paste your key" box adds the key. */
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter' || e.isComposing || !e.target.matches || !e.target.matches('[data-atlas-paste-input]')) return;
      e.preventDefault();
      atlasPasteAdd(e.target);
    });
    $('#set-atlas-key').addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        atlasSaveKey($('#set-atlas-key-save'));
      }
    });
    /* Back on this tab while a checkout is open: look for the credits straight away. */
    const atlasRecheck = () => {
      if (document.visibilityState === 'visible' && atlasState().watch) atlasWatchTick();
    };
    window.addEventListener('focus', atlasRecheck);
    document.addEventListener('visibilitychange', atlasRecheck);
    $('#set-discord-test').addEventListener('click', (e) => testDiscord(e.currentTarget));
    $('#set-mcp-copy').addEventListener('click', () => copyText(connectorText(false), 'Connector config'));
    $('#btn-load-starters').addEventListener('click', () => applyPresets([...state.presetPick]));
    $('#set-auto-check').addEventListener('click', (e) => {
      const on = e.currentTarget.getAttribute('aria-checked') !== 'true';
      setSwitch(e.currentTarget, on);
      saveAutoCheck({ auto_photo_check: on }, on ? 'Automatic photo checks on' : 'Automatic photo checks off');
    });
    $('#set-auto-all').addEventListener('click', (e) => {
      const on = e.currentTarget.getAttribute('aria-checked') !== 'true';
      setSwitch(e.currentTarget, on);
      saveAutoCheck({ auto_photo_check_all: on }, on ? 'Deals over your max are checked too' : 'Deals over your max are skipped');
    });
    $('#set-auto-cap').addEventListener('change', (e) => {
      const v = Math.max(1, Math.min(1000, Math.round(num(e.currentTarget.value, 50))));
      e.currentTarget.value = String(v);
      saveAutoCheck({ auto_photo_check_cap: v }, `Daily limit: ${v} checks`);
    });
    $('#set-hours-on').addEventListener('click', (e) => {
      markDirty(e);
      setSwitch(e.currentTarget, e.currentTarget.getAttribute('aria-checked') !== 'true');
      syncHoursState();
    });
    ['#set-dry-run', '#set-cloud-agent'].forEach((sel) => $(sel).addEventListener('click', (e) => markDirty(e) || setSwitch(e.currentTarget, e.currentTarget.getAttribute('aria-checked') !== 'true')));

    try {
      const health = await api('/api/health', { silent: true });
      state.mode = health.mode || state.mode;
      if (Array.isArray(health.domains)) state.domains = health.domains;
    } catch (err) {
      /* keep going */
    }
    try {
      await startApp();
    } catch (err) {
      $('#boot').hidden = true;
      if (err.status === 401) {
        setAuthMode('login');
        showAuth();
      } else {
        showBootError(err.message || 'unknown');
      }
    }
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
    }
  }

  /* Shared with agent_ui.js (the assistant and the artifact pane). */
  window.Atlas = {
    state, api, esc, money, formatMoney, exMoney, displayCur, num, icon, hydrateIcons, thumbHtml, glyphSvg, siteTag, siteLabel, timeAgo, toast,
    plan, aiReady, errorText, dealById, worthOf, worthHtml, pqHtml, openListingBtn, knownGrade, knownScore, snipeMax, flagWords, flagLabels, skipReason, isSkip, usualPrice, siteIcon, siteOptions, country, COUNTRIES, settling, dealArtifactHtml, glyphFor, GLYPHS, dealPhotos, galleryStep, canAutobuy, autobuyBtn, autobuy, mergeDeal, snipeFor, photoCheck, dealGrade, dealProfit, setTab, openSettings,
    openWatchlistForm, promptToForm, parseSnipe, renderSnipeEditor, editorDirty, confirmDiscard, editorClosed, siteTilesHtml, openFeed, scanWatchlist, dealAction, openModal, closeModal, openUpgrade,
    copyText, speedLabel, watchlistSites, effectivePoll, renderDeals, patchDeal, renderSub, loadDeals, loadAllDeals, loadWatchlists, refreshAll,
    atlasActive, atlasOffered, atlasCtaHtml, loadAtlasAi, refreshAtlasAi, openAtlasPicker, atlasPitchHtml, atlasRefillHtml, atlasTeaserHtml, atlasDemoMount, discordUrl, discordLinkHtml, atlasPackGets, atlasPacks, atlasState, aiName, plural, packPrice,
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
