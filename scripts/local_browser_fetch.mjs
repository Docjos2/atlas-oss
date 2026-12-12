#!/usr/bin/env node
// SPDX-License-Identifier: AGPL-3.0-only
// SPDX-FileCopyrightText: 2026 Atlas contributors
/**
 * Local Node/Puppeteer session-bootstrap + direct HTTP replay bridge for
 * Facebook Marketplace and Mercari.
 *
 * Architecture (modeled on fbm-sniper-community/lib/fb-session.js, fb-scraper.js,
 * and mercari-client.js):
 *   1. Headless Puppeteer (`headless: "new"`) is used ONLY for a fast session
 *      bootstrap to capture live tokens, doc_ids, variables, and cookies.
 *   2. The browser is ALWAYS closed immediately in `finally` before executing
 *      direct HTTP search requests.
 *   3. Bootstrapped sessions are cached on disk in os.tmpdir() (25-min TTL) so
 *      repeated polls execute pure direct HTTP requests without launching Chromium.
 *
 * CLI usage:
 *   node scripts/local_browser_fetch.mjs --site facebook --query "iphone 15" [--headless new] [--location phoenix] [--lat 33.448] [--lng -112.074] [--radius-km 65] [--min-price 100] [--max-price 700] [--limit 24] [--proxy http://...]
 *   node scripts/local_browser_fetch.mjs --site mercari --query "nintendo switch" [--headless new] [--min-price 50] [--max-price 250] [--limit 24] [--proxy http://...]
 *   node scripts/local_browser_fetch.mjs --site facebook --bootstrap-only [--headless new]
 *
 * Always prints a single JSON object to stdout; diagnostic logs go to stderr.
 */

import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import https from "node:https";
import os from "node:os";
import path from "node:path";
import { pathToFileURL } from "node:url";
import zlib from "node:zlib";

export const DEFAULT_USER_AGENT =
  "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 " +
  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";

export const FB_GRAPHQL_URL = "https://www.facebook.com/api/graphql/";
export const MERCARI_BASE_URL = "https://www.mercari.com";
export const MERCARI_API_URL = "https://www.mercari.com/v1/api";
export const MERCARI_DEFAULT_SORT_BY = 2;
export const SESSION_CACHE_TTL_MS = 25 * 60 * 1000;

let _fbReqCounter = 1;
function nextFbReqId() {
  const id = _fbReqCounter.toString(36);
  _fbReqCounter = (_fbReqCounter % 10000) + 1;
  return id;
}

// ─── CLI Parsing ──────────────────────────────────────────────────────────────

export function parseArgs(argv) {
  const opts = {
    site: "",
    query: "",
    location: "",
    lat: null,
    lng: null,
    radiusKm: 65,
    minPrice: null,
    maxPrice: null,
    limit: 24,
    proxy: "",
    timeoutMs: 45000,
    sort: "creation_time_descend",
    headless: "new",
    fbLocationId: "",
    userAgent: DEFAULT_USER_AGENT,
    bootstrapOnly: false,
    noCache: false,
    cacheDir: os.tmpdir(),
  };

  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    const next = () => (i + 1 < argv.length ? argv[++i] : "");
    if (arg === "--site") opts.site = String(next()).trim().toLowerCase();
    else if (arg === "--query" || arg === "-q") opts.query = String(next());
    else if (arg === "--location") opts.location = String(next()).trim();
    else if (arg === "--lat") opts.lat = Number(next());
    else if (arg === "--lng") opts.lng = Number(next());
    else if (arg === "--radius-km") opts.radiusKm = Number(next()) || 65;
    else if (arg === "--min-price") {
      const v = Number(next());
      if (Number.isFinite(v)) opts.minPrice = v;
    } else if (arg === "--max-price") {
      const v = Number(next());
      if (Number.isFinite(v)) opts.maxPrice = v;
    } else if (arg === "--limit") opts.limit = Math.max(1, Math.min(96, Number(next()) || 24));
    else if (arg === "--proxy") opts.proxy = String(next()).trim();
    else if (arg === "--timeout-ms") opts.timeoutMs = Math.max(5000, Number(next()) || 45000);
    else if (arg === "--sort") opts.sort = String(next()).trim() || opts.sort;
    else if (arg === "--fb-location-id") opts.fbLocationId = String(next()).trim();
    else if (arg === "--user-agent") opts.userAgent = String(next()).trim() || DEFAULT_USER_AGENT;
    else if (arg === "--bootstrap-only") opts.bootstrapOnly = true;
    else if (arg === "--no-cache" || arg === "--force-refresh") opts.noCache = true;
    else if (arg === "--cache-dir") opts.cacheDir = String(next()).trim() || os.tmpdir();
    else if (arg === "--headless") {
      const v = String(next()).trim().toLowerCase();
      opts.headless = v === "false" || v === "0" ? false : v === "true" ? true : "new";
    }
  }

  if (!Number.isFinite(opts.lat)) opts.lat = null;
  if (!Number.isFinite(opts.lng)) opts.lng = null;
  return opts;
}

// ─── Proxy Parsing ────────────────────────────────────────────────────────────

export function parseProxyUrl(raw) {
  const text = String(raw || "").trim();
  if (!text) return null;
  try {
    const withScheme = /^[a-z]+:\/\//i.test(text) ? text : `http://${text}`;
    const u = new URL(withScheme);
    if (!u.hostname || !u.port) return null;
    return {
      protocol: u.protocol || "http:",
      host: u.hostname,
      port: Number(u.port),
      server: `${u.protocol}//${u.hostname}:${u.port}`,
      href: u.href,
      username: decodeURIComponent(u.username || ""),
      password: decodeURIComponent(u.password || ""),
    };
  } catch {
    const parts = text.split(":");
    if (parts.length === 4) {
      const [host, port, username, password] = parts;
      return {
        protocol: "http:",
        host,
        port: Number(port),
        server: `http://${host}:${port}`,
        href: `http://${encodeURIComponent(username)}:${encodeURIComponent(password)}@${host}:${port}`,
        username,
        password,
      };
    }
    if (parts.length === 2) {
      const [host, port] = parts;
      return {
        protocol: "http:",
        host,
        port: Number(port),
        server: `http://${host}:${port}`,
        href: `http://${host}:${port}`,
        username: "",
        password: "",
      };
    }
    return null;
  }
}

// ─── Disk Session Cache (25-min TTL) ──────────────────────────────────────────

export function buildSessionCacheKey(site, { proxy = "", lat = null, lng = null, fbLocationId = "" } = {}) {
  const parsedProxy = parseProxyUrl(proxy);
  const proxyTag = parsedProxy?.server || "__direct__";
  if (site === "facebook") {
    const locTag =
      Number.isFinite(Number(lat)) && Number.isFinite(Number(lng))
        ? `${Number(lat).toFixed(3)},${Number(lng).toFixed(3)}`
        : "nocoords";
    const fbLoc = String(fbLocationId || "").trim() || "nolocid";
    return `facebook::${proxyTag}::${locTag}::${fbLoc}`;
  }
  return `${String(site || "unknown").toLowerCase()}::${proxyTag}`;
}

export function getSessionCachePath(site, keyParts = {}, cacheDir = os.tmpdir()) {
  const key = buildSessionCacheKey(site, keyParts);
  const hash = crypto.createHash("sha256").update(key).digest("hex").slice(0, 16);
  const prefix = site === "facebook" ? "atlas_fb_session" : `atlas_${site}_session`;
  return path.join(cacheDir || os.tmpdir(), `${prefix}_${hash}.json`);
}

export function readCachedSession(cachePath, ttlMs = SESSION_CACHE_TTL_MS, now = Date.now()) {
  if (!cachePath) return null;
  try {
    if (!fs.existsSync(cachePath)) return null;
    const raw = fs.readFileSync(cachePath, "utf8");
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    const ts = Number(parsed.timestamp || 0);
    if (!Number.isFinite(ts) || ts <= 0 || now - ts >= ttlMs) return null;
    return parsed;
  } catch {
    return null;
  }
}

export function writeCachedSession(cachePath, session) {
  if (!cachePath || !session || typeof session !== "object") return false;
  try {
    const dir = path.dirname(cachePath);
    if (!fs.existsSync(dir)) fs.mkdirSync(dir, { recursive: true });
    const tmpPath = `${cachePath}.${process.pid}.${Date.now()}.tmp`;
    fs.writeFileSync(tmpPath, JSON.stringify(session), { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmpPath, cachePath);
    return true;
  } catch {
    return false;
  }
}

export function invalidateCachedSession(cachePath) {
  if (!cachePath) return false;
  try {
    if (fs.existsSync(cachePath)) fs.unlinkSync(cachePath);
    return true;
  } catch {
    return false;
  }
}

// ─── Direct HTTP Helper (native fetch + optional HTTP proxy CONNECT) ──────────

function decompressBuffer(buf, encoding) {
  const enc = String(encoding || "").toLowerCase();
  try {
    if (enc.includes("br")) return zlib.brotliDecompressSync(buf).toString("utf8");
    if (enc.includes("gzip")) return zlib.gunzipSync(buf).toString("utf8");
    if (enc.includes("deflate")) return zlib.inflateSync(buf).toString("utf8");
  } catch {
    // fall through to utf8
  }
  return buf.toString("utf8");
}

function requestViaHttpProxy(targetUrl, { method = "GET", headers = {}, body = null, timeoutMs = 30000, proxy }) {
  return new Promise((resolve, reject) => {
    const u = new URL(targetUrl);
    const port = Number(u.port) || (u.protocol === "https:" ? 443 : 80);
    const connectHeaders = { Host: `${u.hostname}:${port}` };
    if (proxy.username) {
      const auth = Buffer.from(`${proxy.username}:${proxy.password || ""}`).toString("base64");
      connectHeaders["Proxy-Authorization"] = `Basic ${auth}`;
    }
    const connectReq = http.request({
      host: proxy.host,
      port: proxy.port,
      method: "CONNECT",
      path: `${u.hostname}:${port}`,
      headers: connectHeaders,
      timeout: timeoutMs,
    });

    connectReq.on("connect", (res, socket) => {
      if (res.statusCode !== 200) {
        socket.destroy();
        reject(new Error(`proxy_connect_http_${res.statusCode}`));
        return;
      }
      const mod = u.protocol === "https:" ? https : http;
      const req = mod.request(
        {
          host: u.hostname,
          port,
          path: `${u.pathname}${u.search}`,
          method,
          headers,
          socket,
          agent: false,
          servername: u.hostname,
          timeout: timeoutMs,
        },
        (upstreamRes) => {
          const chunks = [];
          upstreamRes.on("data", (chunk) => chunks.push(chunk));
          upstreamRes.on("end", () => {
            const rawBuf = Buffer.concat(chunks);
            const text = decompressBuffer(rawBuf, upstreamRes.headers["content-encoding"]);
            resolve({
              status: upstreamRes.statusCode || 0,
              ok: (upstreamRes.statusCode || 0) >= 200 && (upstreamRes.statusCode || 0) < 300,
              headers: upstreamRes.headers || {},
              text: async () => text,
            });
          });
        }
      );
      req.on("error", reject);
      req.on("timeout", () => {
        req.destroy(new Error("proxy_request_timeout"));
      });
      if (body != null) req.write(body);
      req.end();
    });

    connectReq.on("error", reject);
    connectReq.on("timeout", () => {
      connectReq.destroy(new Error("proxy_connect_timeout"));
    });
    connectReq.end();
  });
}

export async function directHttpRequest(
  url,
  { method = "GET", headers = {}, body = null, timeoutMs = 30000, proxyUrl = "", fetchImpl = null } = {}
) {
  if (fetchImpl) {
    return fetchImpl(url, { method, headers, body });
  }
  const parsedProxy = parseProxyUrl(proxyUrl);
  if (parsedProxy) {
    try {
      const undici = await import("undici");
      if (undici?.ProxyAgent) {
        const dispatcher = new undici.ProxyAgent(parsedProxy.href);
        return await fetch(url, {
          method,
          headers,
          body: body ?? undefined,
          dispatcher,
          signal: AbortSignal.timeout(timeoutMs),
        });
      }
    } catch {
      // Fall back to built-in HTTP CONNECT tunnel.
    }
    return requestViaHttpProxy(url, { method, headers, body, timeoutMs, proxy: parsedProxy });
  }
  return fetch(url, {
    method,
    headers,
    body: body ?? undefined,
    signal: AbortSignal.timeout(timeoutMs),
  });
}

// ─── Puppeteer Loader ─────────────────────────────────────────────────────────

async function loadPuppeteer() {
  try {
    const puppeteerExtra = (await import("puppeteer-extra")).default;
    try {
      const StealthPlugin = (await import("puppeteer-extra-plugin-stealth")).default;
      puppeteerExtra.use(StealthPlugin());
    } catch {
      // Stealth plugin is optional.
    }
    return puppeteerExtra;
  } catch {
    // Fall back to standard puppeteer.
  }
  try {
    return (await import("puppeteer")).default;
  } catch (err) {
    throw new Error(`puppeteer_not_installed: ${err?.message || err}`);
  }
}

function formatCookiesHeader(cookiesArr) {
  if (!Array.isArray(cookiesArr)) return "";
  return cookiesArr
    .filter((c) => c && c.name)
    .map((c) => `${c.name}=${c.value ?? ""}`)
    .join("; ");
}

// ─── Facebook Marketplace Token & Preloader Extraction (modeled on fb-session.js) ─

const FB_TOKEN_PATTERNS = {
  lsd: [
    /"LSD",\[\],\{"token":"([^"]+)"\}/,
    /\["LSD",\[\],\{"token":"([^"]+)"\}/,
    /name="lsd"\s+value="([^"]+)"/,
    /"lsd":"([^"]+)"/,
    /"token":"([^"]+)".*?"LSD"/,
  ],
  fb_dtsg: [
    /"DTSGInitialData",\[\],\{"token":"([^"]+)"\}/,
    /"DTSGInitData",\[\],\{"token":"([^"]+)"\}/,
    /"dtsg":\{"token":"([^"]+)"\}/,
    /"fb_dtsg":"([^"]+)"/,
    /\{"name":"fb_dtsg","value":"([^"]+)"\}/,
    /"token":"([^"]+)"[^}]*"DTSGInitial/,
  ],
  jazoest: [
    /jazoest=(\d+)/,
    /name="jazoest"\s+value="(\d+)"/,
    /"jazoest":"(\d+)"/,
    /"jazoest":(\d+)/,
  ],
  __dyn: [/&__dyn=([^&"'\s]+)/, /"__dyn":"([^"]+)"/, /__dyn=([A-Za-z0-9_-]+)/],
  __csr: [/&__csr=([^&"'\s]+)/, /"__csr":"([^"]+)"/, /__csr=([A-Za-z0-9_-]+)/],
  __rev: [/"server_revision":(\d+)/, /"__rev":(\d+)/, /\\"__rev\\":(\d+)/, /__rev=(\d+)/],
  __hsi: [/"__hsi":"(\d+)"/, /&__hsi=(\d+)/, /__hsi=(\d+)/],
  __spin_r: [/"__spin_r":(\d+)/, /__spin_r=(\d+)/],
  __spin_b: [/"__spin_b":"([^"]+)"/, /__spin_b=([^&"'\s]+)/],
  __spin_t: [/"__spin_t":(\d+)/, /__spin_t=(\d+)/],
};

export function isMarketplaceSearchQueryName(name) {
  const text = String(name || "");
  return (
    /marketplace.*search|search.*marketplace/i.test(text) &&
    !/typeahead|suggestion|warmcall|warm_call|decorator|mutation|log\b|cixlog/i.test(text)
  );
}

export function extractFacebookTokens(source = "", networkTokens = {}) {
  const text = String(source || "");
  const tokens = {};
  for (const [key, patterns] of Object.entries(FB_TOKEN_PATTERNS)) {
    let found = null;
    for (const pattern of patterns) {
      const match = text.match(pattern);
      if (match && match[1]) {
        found = match[1];
        break;
      }
    }
    tokens[key] = found;
  }
  for (const [key, value] of Object.entries(networkTokens || {})) {
    if (value && !tokens[key]) tokens[key] = value;
  }
  return tokens;
}

function sanitizeDocId(value) {
  const text = String(value ?? "").trim();
  return /^\d{10,}$/.test(text) ? text : null;
}

function extractJsonValueAt(source, startIndex) {
  const opener = source[startIndex];
  const closer = opener === "[" ? "]" : opener === "{" ? "}" : null;
  if (!closer) return null;
  let depth = 0;
  let inString = false;
  let escaped = false;
  for (let i = startIndex; i < source.length; i++) {
    const ch = source[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (ch === "\\") escaped = true;
      else if (ch === '"') inString = false;
      continue;
    }
    if (ch === '"') {
      inString = true;
      continue;
    }
    if (ch === opener) depth++;
    if (ch === closer) depth--;
    if (depth === 0) {
      try {
        return JSON.parse(source.slice(startIndex, i + 1));
      } catch {
        return null;
      }
    }
  }
  return null;
}

export function parseGraphqlVariables(postData) {
  const varsMatch = String(postData || "").match(/(?:^|&)variables=([^&]+)/);
  if (!varsMatch) return null;
  try {
    const parsed = JSON.parse(decodeURIComponent(varsMatch[1]));
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch {
    return null;
  }
}

function rememberMarketplacePreloader(result, preloader) {
  const queryID = preloader?.queryID || preloader?.queryId || preloader?.doc_id;
  const queryName = preloader?.queryName || preloader?.name || "";
  const docId = sanitizeDocId(queryID);
  if (!docId || !queryName) return;
  if (/CometMarketplaceSearchContentContainer/i.test(queryName)) {
    if (!result.searchContent) result.searchContent = docId;
    result.search = docId;
    if (preloader.variables && typeof preloader.variables === "object") {
      result._capturedVariables = preloader.variables;
    }
    return;
  }
  if (/CometMarketplaceSearchRoot/i.test(queryName)) {
    if (!result.searchRoot) result.searchRoot = docId;
    if (!result.searchContent) result.search = result.search || docId;
    if (!result._capturedVariables && preloader.variables && typeof preloader.variables === "object") {
      result._capturedVariables = preloader.variables;
    }
  }
}

export function extractMarketplacePreloaderDocIds(source) {
  const result = {};
  if (!source) return result;
  const text = String(source);
  const preloaderKeyPattern = /["'](?:expectedPreloaders|preloaders)["']\s*:/g;
  for (const match of text.matchAll(preloaderKeyPattern)) {
    const arrayStart = text.indexOf("[", match.index + match[0].length);
    if (arrayStart === -1) continue;
    const preloaders = extractJsonValueAt(text, arrayStart);
    if (!Array.isArray(preloaders)) continue;
    for (const preloader of preloaders) {
      rememberMarketplacePreloader(result, preloader);
    }
  }
  if (!result.searchRoot || !result.searchContent) {
    const pairPatterns = [
      /["']?queryID["']?\s*:\s*["'](\d{10,})["'][\s\S]{0,30000}?["']?queryName["']?\s*:\s*["']([^"']+)["']/g,
      /["']?queryName["']?\s*:\s*["']([^"']+)["'][\s\S]{0,30000}?["']?queryID["']?\s*:\s*["'](\d{10,})["']/g,
    ];
    for (const pattern of pairPatterns) {
      for (const match of text.matchAll(pattern)) {
        const firstIsId = /^\d+$/.test(match[1]);
        rememberMarketplacePreloader(result, {
          queryID: firstIsId ? match[1] : match[2],
          queryName: firstIsId ? match[2] : match[1],
        });
      }
    }
  }
  result.search = result.searchContent || result.search || result.searchRoot || null;
  if (!result.search) delete result.search;
  return result;
}

// ─── Facebook Marketplace Parsing & GraphQL Replay (modeled on fb-scraper.js) ─

export function parseFBPrice(priceObj) {
  if (priceObj == null) return { amount: null, currency: "USD" };
  if (typeof priceObj === "number") {
    return { amount: Number.isFinite(priceObj) ? priceObj : null, currency: "USD" };
  }
  const currency =
    priceObj?.currency ||
    priceObj?.amount_with_offset_in_currency?.currency ||
    "USD";
  const raw = priceObj?.amount ?? priceObj?.formatted_amount ?? String(priceObj);
  if (/\b(free|gratis)\b/i.test(String(raw))) {
    return { amount: 0, currency: String(currency || "USD").toUpperCase() };
  }
  const numeric = String(raw).replace(/[^0-9.]/g, "");
  if (!numeric) return { amount: null, currency: String(currency || "USD").toUpperCase() };
  const parsed = Number.parseFloat(numeric);
  return {
    amount: Number.isFinite(parsed) ? Math.round(parsed * 100) / 100 : null,
    currency: String(currency || "USD").toUpperCase(),
  };
}

export function parseFBResponse(raw) {
  const text = typeof raw === "string" ? raw : JSON.stringify(raw);
  try {
    return JSON.parse(text);
  } catch {
    // NDJSON streaming response
  }
  const lines = text.split("\n").filter((l) => l.trim().startsWith("{"));
  let first = null;
  for (const line of lines) {
    try {
      const parsed = JSON.parse(line);
      if (!first) first = parsed;
      if (parsed?.data?.marketplace_search) return parsed;
    } catch {
      // skip non-JSON line
    }
  }
  return first;
}

function deepFindFeedUnits(obj, depth = 0) {
  if (!obj || typeof obj !== "object" || depth > 6) return null;
  let best = null;
  if (Array.isArray(obj.edges) && obj.edges.length > 0) {
    const sample = obj.edges[0]?.node;
    if (sample && (sample.listing || sample.marketplace_listing_title || sample.listing_price)) {
      best = obj;
    }
  }
  for (const value of Object.values(obj)) {
    if (value && typeof value === "object") {
      const found = deepFindFeedUnits(value, depth + 1);
      if (found && (!best || found.edges.length > best.edges.length)) best = found;
    }
  }
  return best;
}

export function extractFeedUnits(parsed) {
  if (!parsed) return null;
  const direct = parsed?.data?.marketplace_search?.feed_units;
  if (direct?.edges) return direct;
  const viewer = parsed?.data?.viewer;
  if (viewer?.marketplace_search_feed_units?.edges) return viewer.marketplace_search_feed_units;
  const node = parsed?.data?.node;
  if (node?.marketplace_search?.feed_units?.edges) return node.marketplace_search.feed_units;
  const searchResults = parsed?.data?.marketplace_search_results;
  if (searchResults?.edges) return searchResults;
  return deepFindFeedUnits(parsed?.data || parsed);
}

function listingFromFeedEdge(edge) {
  const node = edge?.node;
  if (!node || typeof node !== "object") return null;
  if (/NoResults/i.test(String(node.__typename || ""))) return null;
  if (/NO_RESULTS/i.test(String(node.story_type || ""))) return null;
  return node.listing || node;
}

export function normalizeFBListing(fbListing) {
  if (!fbListing || typeof fbListing !== "object") return null;
  const id = String(fbListing.id || fbListing.listing_id || fbListing.target?.id || "").trim();
  const title = String(
    fbListing.marketplace_listing_title ||
      fbListing.listing_title ||
      fbListing.name ||
      fbListing.title ||
      ""
  ).trim();
  if (!id || !title) return null;

  const { amount: price, currency } = parseFBPrice(fbListing.listing_price || fbListing.price);
  const locationData =
    fbListing.location?.reverse_geocode ||
    fbListing.listing_location?.reverse_geocode ||
    fbListing.location ||
    {};
  const city = locationData.city || locationData.city_page?.name || locationData.neighborhood || "";
  const state = locationData.state || locationData.state_abbreviation || locationData.region || "";

  const sellerRaw =
    fbListing.marketplace_listing_seller ||
    fbListing.seller ||
    fbListing.author ||
    {};
  const sellerName = String(sellerRaw.name || sellerRaw.display_name || "").trim();
  const sellerId = String(sellerRaw.id || sellerRaw.marketplace_seller_id || "").trim() || null;

  const photos = [];
  const primaryUri =
    fbListing.primary_listing_photo?.image?.uri ||
    fbListing.primary_listing_photo?.image?.url ||
    fbListing.cover_photo?.image?.uri;
  if (primaryUri) photos.push(primaryUri);
  for (const p of fbListing.listing_photos || fbListing.photos || fbListing.media_photos || []) {
    const uri = p?.image?.uri || p?.image?.url || p?.uri || (typeof p === "string" ? p : "");
    if (uri && !photos.includes(uri)) photos.push(uri);
  }

  let condition = fbListing.condition || fbListing.listing_condition?.display_name || "";
  for (const sub of fbListing.custom_sub_titles_with_rendering_flags || []) {
    const text = sub?.subtitle || sub?.text || "";
    if (!condition && /good|fair|excellent|new|used|like new|bueno|nuevo|usado/i.test(text)) {
      condition = text.trim();
    }
  }

  const description =
    fbListing.redacted_description?.text ||
    fbListing.description?.text ||
    (typeof fbListing.description === "string" ? fbListing.description : "") ||
    "";

  return {
    id,
    title,
    price,
    currency,
    description,
    photoUrl: photos[0] || "",
    photos,
    seller: {
      id: sellerId,
      name: sellerName,
      location: [city, state].filter(Boolean).join(", "),
    },
    condition: String(condition || "").trim(),
    url: `https://www.facebook.com/marketplace/item/${id}/`,
    source: "facebook",
  };
}

function parseRenderedPrice(text) {
  const match = String(text || "").match(/(?:[$€£]\s*[\d.,]+|[\d.,]+\s*(?:[$€£]|USD|EUR|GBP))/i);
  if (!match) return null;
  const raw = match[0].trim();
  const currency = /€|EUR/i.test(raw) ? "EUR" : /£|GBP/i.test(raw) ? "GBP" : "USD";
  let numeric = raw.replace(/[^\d.,]/g, "");
  const lastDot = numeric.lastIndexOf(".");
  const lastComma = numeric.lastIndexOf(",");
  if (lastDot !== -1 && lastComma !== -1 && lastComma > lastDot) {
    numeric = numeric.replace(/\./g, "").replace(",", ".");
  } else if (lastDot !== -1 && lastComma !== -1) {
    numeric = numeric.replace(/,/g, "");
  } else if (lastComma !== -1) {
    const tail = numeric.slice(lastComma + 1);
    numeric = tail.length === 3 ? numeric.replace(/,/g, "") : numeric.replace(",", ".");
  } else if (lastDot !== -1) {
    const tail = numeric.slice(lastDot + 1);
    if (tail.length === 3) numeric = numeric.replace(/\./g, "");
  }
  const amount = Number.parseFloat(numeric);
  if (!Number.isFinite(amount)) return null;
  return { amount: String(amount), currency, text: raw };
}

export function buildMarketplaceListingFromDomRecord(record = {}) {
  const href = String(record.href || "");
  const id =
    href.match(/\/marketplace\/item\/(\d{5,})/)?.[1] ||
    href.match(/[?&](?:item_id|listing_id)=(\d{5,})/)?.[1] ||
    "";
  if (!id) return null;
  const text = String(record.text || record.ariaLabel || "").replace(/\s+\n/g, "\n").trim();
  const price = parseRenderedPrice(text);
  if (!price) return null;
  const lines = text
    .split(/\n+/)
    .map((line) => line.trim())
    .filter(Boolean)
    .filter((line) => !/^sponsored$/i.test(line));
  const priceIndex = lines.findIndex((line) => line.includes(price.text));
  const isLoc = (line) => /,\s*[A-Z]{2}$|,\s*[^,]+$|\b(mi|km|miles|kilometers?)\b/i.test(line);
  const title =
    lines
      .slice(priceIndex >= 0 ? priceIndex + 1 : 0)
      .find((line) => !line.includes(price.text) && !isLoc(line)) ||
    lines.find((line) => !line.includes(price.text)) ||
    "";
  if (!title) return null;
  const locationLine = lines.find((line) => line !== title && !line.includes(price.text) && isLoc(line)) || "";
  const images = Array.isArray(record.images) ? record.images.filter((u) => /^https?:\/\//i.test(u)) : [];
  return normalizeFBListing({
    id,
    marketplace_listing_title: title,
    listing_price: { amount: price.amount, currency: price.currency, formatted_amount: price.text },
    primary_listing_photo: images[0] ? { image: { uri: images[0] } } : null,
    listing_photos: images.map((uri) => ({ image: { uri } })),
    location: locationLine ? { reverse_geocode: { city: locationLine } } : null,
  });
}

export function buildFacebookSearchUrl({ query, lat, lng, radiusKm, minPrice, maxPrice, fbLocationId, sort }) {
  const params = new URLSearchParams({
    query: String(query || ""),
    sortBy: sort || "creation_time_descend",
  });
  if (Number.isFinite(lat) && Number.isFinite(lng)) {
    params.set("latitude", String(lat));
    params.set("longitude", String(lng));
  }
  if (Number.isFinite(radiusKm) && radiusKm > 0) params.set("radius", String(radiusKm));
  if (Number.isFinite(minPrice)) params.set("minPrice", String(Math.round(minPrice)));
  if (Number.isFinite(maxPrice)) params.set("maxPrice", String(Math.round(maxPrice)));
  const id = String(fbLocationId || "").trim();
  if (/^\d{6,}$/.test(id)) {
    return `https://www.facebook.com/marketplace/${id}/search/?${params.toString()}`;
  }
  return `https://www.facebook.com/marketplace/search/?${params.toString()}`;
}

export function buildFacebookSearchDocIdCandidates(docIds = {}) {
  const candidates = [];
  const add = (id, name) => {
    if (!id || candidates.some((c) => c.id === id)) return;
    candidates.push({ id: String(id), name });
  };
  add(docIds.searchContent, "CometMarketplaceSearchContentContainerQuery");
  if (docIds.search) {
    const isKnownRoot = docIds.searchRoot && docIds.search === docIds.searchRoot;
    add(
      docIds.search,
      isKnownRoot ? "CometMarketplaceSearchRootQuery" : "CometMarketplaceSearchContentContainerQuery"
    );
  }
  add(docIds.searchGeneric, "CometMarketplaceSearchContentContainerQuery");
  add(docIds.searchRoot, "CometMarketplaceSearchRootQuery");
  return candidates;
}

export function describeGraphQLErrors(errors = []) {
  const list = Array.isArray(errors) ? errors : [];
  const messages = list
    .map((e) => e?.summary || e?.message || e?.description || JSON.stringify(e))
    .join(" | ");
  const codes = list
    .map((e) => e?.code ?? e?.error_code ?? e?.extensions?.code)
    .filter((c) => c !== undefined && c !== null)
    .map(String)
    .join(",");
  const text = `${codes} ${messages}`.toLowerCase();
  return {
    messages,
    codes,
    rateLimited: text.includes("1675004") || text.includes("rate limit exceeded"),
    staleDocId: text.includes("was not found") || text.includes("doc_id"),
  };
}

function cloneJson(value) {
  if (!value || typeof value !== "object") return value;
  return JSON.parse(JSON.stringify(value));
}

function clearCapturedLocationScope(value) {
  if (!value || typeof value !== "object") return value;
  if (Array.isArray(value)) {
    for (const entry of value) clearCapturedLocationScope(entry);
    return value;
  }
  for (const key of Object.keys(value)) {
    const lower = key.toLowerCase();
    if (
      lower.includes("location_id") ||
      lower.includes("location_page") ||
      lower.includes("marketplace_seo") ||
      lower.includes("seo_page") ||
      lower === "marketplace_id"
    ) {
      value[key] = null;
      continue;
    }
    clearCapturedLocationScope(value[key]);
  }
  return value;
}

function rewriteContextualDataQuery(contextualData, query) {
  if (!Array.isArray(contextualData)) return contextualData;
  return contextualData.map((entry) => {
    if (!entry || typeof entry !== "object") return entry;
    if (entry.name === "search_query") {
      return { ...entry, value: JSON.stringify(query) };
    }
    return entry;
  });
}

export function buildFacebookSearchVariables({
  capturedVars = null,
  query = "",
  lat = null,
  lng = null,
  radiusKm = 65,
  minPrice = null,
  maxPrice = null,
  sort = "creation_time_descend",
  limit = 24,
  cursor = null,
} = {}) {
  const minCents = Number.isFinite(minPrice) ? Math.round(minPrice * 100) : 0;
  const maxCents = Number.isFinite(maxPrice) ? Math.round(maxPrice * 100) : 100000000;
  const hasCoords = Number.isFinite(lat) && Number.isFinite(lng);

  if (!capturedVars || typeof capturedVars !== "object") {
    return {
      buyLocation: hasCoords ? { latitude: lat, longitude: lng } : undefined,
      categoryIDArray: [],
      count: limit,
      cursor,
      filters: [],
      hideItemsSoldByPage: false,
      priceRange: [minCents, maxCents],
      query,
      radiusKM: radiusKm,
      savedSearchID: null,
      sortOrder: sort,
      topicPageParams: { topicPageID: null, url: null },
      vehicleParams: null,
    };
  }

  const variables = clearCapturedLocationScope(cloneJson(capturedVars));
  if (hasCoords) variables.buyLocation = { latitude: lat, longitude: lng };
  variables.count = limit;
  variables.cursor = cursor;
  variables.savedSearchID = null;
  variables.savedSearchQuery = query;
  if ("contextual_data" in variables) {
    variables.contextual_data = rewriteContextualDataQuery(variables.contextual_data, query);
  }
  if (variables.searchPopularSearchesParams && typeof variables.searchPopularSearchesParams === "object") {
    variables.searchPopularSearchesParams = {
      ...variables.searchPopularSearchesParams,
      location_id: null,
      query,
    };
  }
  if (variables.topicPageParams && typeof variables.topicPageParams === "object") {
    variables.topicPageParams = { ...variables.topicPageParams };
    delete variables.topicPageParams.location_id;
  }
  if (variables.params && typeof variables.params === "object") {
    if (variables.params.bqf) variables.params.bqf.query = query;
    if (variables.params.browse_request_params) {
      const brp = variables.params.browse_request_params;
      if (hasCoords) {
        brp.filter_location_latitude = lat;
        brp.filter_location_longitude = lng;
      }
      if (Number.isFinite(radiusKm) && radiusKm > 0) brp.filter_radius_km = radiusKm;
      brp.filter_price_lower_bound = minCents;
      brp.filter_price_upper_bound = maxCents;
      brp.filter_sort_by = sort;
      brp.commerce_search_sort_by = sort;
    }
    if (variables.params.custom_request_params) {
      const custom = variables.params.custom_request_params;
      custom.saved_search_strid = null;
      custom.seo_url = null;
      custom.surface = custom.surface || "SEARCH";
    }
  }
  return variables;
}

export function buildFacebookGraphQLPayload(session, variables, docId, friendlyName, reqId = nextFbReqId()) {
  const tokens = session?.tokens || {};
  const params = new URLSearchParams({
    av: "0",
    __user: "0",
    __a: "1",
    __dyn: tokens.__dyn || "",
    __csr: tokens.__csr || "",
    __req: reqId,
    __pc: "PHASED:DEFAULT",
    dpr: "1",
    __rev: tokens.__rev || "",
    __s: "",
    __hsi: tokens.__hsi || "",
    lsd: tokens.lsd || "",
    jazoest: tokens.jazoest || "",
    __spin_r: tokens.__spin_r || "",
    __spin_b: tokens.__spin_b || "",
    __spin_t: tokens.__spin_t || "",
    fb_api_caller_class: "RelayModern",
    fb_api_req_friendly_name: friendlyName,
    variables: JSON.stringify(variables),
    doc_id: String(docId),
  });
  if (tokens.fb_dtsg) params.set("fb_dtsg", tokens.fb_dtsg);

  const headers = {
    "content-type": "application/x-www-form-urlencoded",
    accept: "*/*",
    "accept-language": "en-US,en;q=0.9",
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "user-agent": session?.userAgent || DEFAULT_USER_AGENT,
    cookie: session?.cookies || "",
    referer: "https://www.facebook.com/marketplace/search/?query=iphone",
    origin: "https://www.facebook.com",
    "x-fb-friendly-name": friendlyName,
  };
  if (tokens.lsd) headers["x-fb-lsd"] = tokens.lsd;

  return { url: FB_GRAPHQL_URL, body: params.toString(), headers };
}

async function acceptFacebookCookieBanner(page) {
  for (const selector of [
    '[data-testid="cookie-policy-manage-dialog-accept-button"]',
    '[data-cookiebanner="accept_button"]',
    'button[title="Allow all cookies"]',
    'button[title="Permitir todas las cookies"]',
  ]) {
    try {
      const btn = await page.$(selector);
      if (btn) {
        await btn.click();
        return true;
      }
    } catch {
      // ignore
    }
  }
  return false;
}

async function extractFacebookDomListings(page, limit) {
  const records = await page
    .evaluate((maxItems) => {
      const anchors = [...document.querySelectorAll('a[href*="/marketplace/item/"]')];
      const seen = new Set();
      const out = [];
      for (const anchor of anchors) {
        const href = anchor.href || "";
        const id = href.match(/\/marketplace\/item\/(\d{5,})/)?.[1];
        if (!id || seen.has(id)) continue;
        seen.add(id);
        let el = anchor;
        let bestText = anchor.innerText || anchor.getAttribute("aria-label") || "";
        for (let depth = 0; depth < 8 && el; depth++) {
          const t = (el.innerText || "").trim();
          if (t && t.length > bestText.length && t.length < 1000) bestText = t;
          if (/[$€£]\s*[\d.,]+|[\d.,]+\s*(?:[$€£]|USD|EUR|GBP)/i.test(t) && t.split("\n").length >= 2) {
            bestText = t;
            break;
          }
          el = el.parentElement;
        }
        const images = [];
        const container = anchor.closest('[role="article"]') || anchor.parentElement || anchor;
        for (const img of container.querySelectorAll("img")) {
          const src = img.currentSrc || img.src || img.getAttribute("data-src") || "";
          if (src && /^https?:\/\//i.test(src) && !images.includes(src)) images.push(src);
        }
        out.push({ href, text: bestText, ariaLabel: anchor.getAttribute("aria-label") || "", images });
        if (out.length >= maxItems) break;
      }
      return out;
    }, limit)
    .catch(() => []);
  return (Array.isArray(records) ? records : [])
    .map(buildMarketplaceListingFromDomRecord)
    .filter(Boolean);
}

/**
 * Launch headless Puppeteer solely to bootstrap a live Facebook Marketplace
 * session (doc_id, variables template, tokens, cookies, user-agent), then
 * IMMEDIATELY close the browser in `finally`.
 */
export async function bootstrapFacebookSession(opts, deps = {}) {
  const puppeteer = deps.puppeteer || (await loadPuppeteer());
  const parsedProxy = parseProxyUrl(opts.proxy);
  const args = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-blink-features=AutomationControlled",
    "--disable-infobars",
    "--window-size=1366,768",
  ];
  if (parsedProxy?.server) args.push(`--proxy-server=${parsedProxy.server}`);

  const headless = opts.headless ?? "new";
  const browser = await puppeteer.launch({ headless, args });
  try {
    const hasGeo = opts.lat !== null && opts.lng !== null;
    if (hasGeo) {
      try {
        const ctx = browser.defaultBrowserContext();
        await ctx.overridePermissions("https://www.facebook.com", ["geolocation"]);
      } catch {
        // optional
      }
    }
    const page = await browser.newPage();
    if (parsedProxy?.username) {
      await page.authenticate({
        username: parsedProxy.username,
        password: parsedProxy.password || "",
      });
    }
    if (hasGeo) {
      try {
        await page.setGeolocation({ latitude: opts.lat, longitude: opts.lng });
      } catch {
        // optional
      }
    }
    const userAgent = opts.userAgent || DEFAULT_USER_AGENT;
    await page.setViewport({ width: 1365, height: 900 });
    await page.setUserAgent(userAgent);
    await page.evaluateOnNewDocument(() => {
      Object.defineProperty(navigator, "webdriver", { get: () => false });
    });

    const discoveredDocIds = {};
    const capturedTokensFromNetwork = {};
    const capturedPageSources = [];
    const bootstrapListings = [];
    const seenBootstrapIds = new Set();

    const cdp = await page.createCDPSession();
    await cdp.send("Network.enable");
    cdp.on("Network.requestWillBeSent", (event) => {
      const req = event?.request || {};
      const url = String(req.url || "");
      const postData = String(req.postData || "");
      if (!url.includes("/api/graphql/") || !postData) return;

      const docMatch = postData.match(/(?:^|&)doc_id=(\d+)/);
      const nameMatch = postData.match(/(?:^|&)fb_api_req_friendly_name=([^&]+)/);
      if (docMatch) {
        const docId = docMatch[1];
        const name = nameMatch ? decodeURIComponent(nameMatch[1]) : "";
        const isSearch = isMarketplaceSearchQueryName(name);

        if (/CometMarketplaceSearchContentContainer/i.test(name)) {
          discoveredDocIds.searchContent = docId;
          const variables = parseGraphqlVariables(postData);
          if (variables) {
            discoveredDocIds._capturedVariables = variables;
            discoveredDocIds.searchPaginationFromNetwork = true;
          }
        }
        if (/CometMarketplaceSearchRoot/i.test(name)) {
          discoveredDocIds.searchRoot = docId;
        }
        if (isSearch && !discoveredDocIds._capturedVariables) {
          const variables = parseGraphqlVariables(postData);
          if (variables) discoveredDocIds._capturedVariables = variables;
        }
        if (isSearch && !discoveredDocIds.searchRoot && !discoveredDocIds.searchContent) {
          discoveredDocIds.searchGeneric = docId;
        }
        discoveredDocIds.search =
          discoveredDocIds.searchContent ||
          discoveredDocIds.searchGeneric ||
          discoveredDocIds.searchRoot ||
          null;
      }

      for (const key of [
        "lsd",
        "fb_dtsg",
        "jazoest",
        "__rev",
        "__dyn",
        "__csr",
        "__hsi",
        "__spin_r",
        "__spin_b",
        "__spin_t",
      ]) {
        const m = postData.match(new RegExp(`(?:^|&)${key}=([^&]+)`));
        if (m && m[1]) capturedTokensFromNetwork[key] = decodeURIComponent(m[1]);
      }
    });

    page.on("response", async (response) => {
      if (!response.url().includes("/api/graphql/")) return;
      try {
        const text = await response.text();
        const parsed = parseFBResponse(text);
        const feedUnits = extractFeedUnits(parsed);
        if (!feedUnits?.edges?.length) return;
        for (const edge of feedUnits.edges) {
          const raw = listingFromFeedEdge(edge);
          const item = normalizeFBListing(raw);
          if (item && !seenBootstrapIds.has(item.id)) {
            seenBootstrapIds.add(item.id);
            bootstrapListings.push(item);
          }
        }
      } catch {
        // ignore non-listing GraphQL responses
      }
    });

    const capturePageSource = async () => {
      try {
        const html = await page.content();
        const scriptText = await page.evaluate(() =>
          [...document.querySelectorAll("script")].map((s) => s.textContent || "").join("\n")
        );
        capturedPageSources.push(html, scriptText);
      } catch {
        // ignore race
      }
    };

    await page.goto("https://www.facebook.com/marketplace/", {
      waitUntil: "domcontentloaded",
      timeout: opts.timeoutMs,
    });
    const accepted = await acceptFacebookCookieBanner(page);
    if (accepted) await new Promise((r) => setTimeout(r, 1200));

    // Navigate to generic /marketplace/search/ (avoiding city slugs unless explicitly specified)
    const bootstrapQuery = String(opts.query || "").trim() || "iphone";
    const searchUrl = buildFacebookSearchUrl({
      ...opts,
      query: bootstrapQuery,
    });
    await page.goto(searchUrl, { waitUntil: "domcontentloaded", timeout: opts.timeoutMs });

    for (let i = 0; i < 6; i++) {
      if (discoveredDocIds.searchPaginationFromNetwork) break;
      await page.evaluate(() => window.scrollBy(0, window.innerHeight * 1.8)).catch(() => {});
      await new Promise((r) => setTimeout(r, 900));
      if (discoveredDocIds.searchPaginationFromNetwork) break;
    }

    await capturePageSource();

    const fullSource = capturedPageSources.join("\n");
    const tokens = extractFacebookTokens(fullSource, capturedTokensFromNetwork);
    const preloaderDocIds = extractMarketplacePreloaderDocIds(fullSource);
    if (preloaderDocIds.searchRoot && !discoveredDocIds.searchRoot) {
      discoveredDocIds.searchRoot = preloaderDocIds.searchRoot;
    }
    if (preloaderDocIds.searchContent && !discoveredDocIds.searchContent) {
      discoveredDocIds.searchContent = preloaderDocIds.searchContent;
    }
    if (preloaderDocIds._capturedVariables && !discoveredDocIds._capturedVariables) {
      discoveredDocIds._capturedVariables = preloaderDocIds._capturedVariables;
    }
    discoveredDocIds.search =
      discoveredDocIds.searchContent ||
      discoveredDocIds.searchGeneric ||
      discoveredDocIds.search ||
      discoveredDocIds.searchRoot ||
      null;

    if (!discoveredDocIds.search) {
      const docIdPatterns = [
        /id:"(\d{10,})",metadata:\{[^}]*\},name:"CometMarketplace[^"]*Search[^"]*"/g,
        /doc_id:"(\d{10,})"[^}]*Marketplace[^}]*Search/gi,
        /"(\d{10,})"[^}]*CometMarketplaceSearch/g,
        /queryID:"(\d{10,})".*?marketplace.*?search/gi,
      ];
      for (const pattern of docIdPatterns) {
        const match = pattern.exec(fullSource);
        if (match && match[1]) {
          discoveredDocIds.search = match[1];
          break;
        }
      }
    }

    if (!bootstrapListings.length && !opts.bootstrapOnly) {
      const domItems = await extractFacebookDomListings(page, opts.limit || 24);
      for (const item of domItems) {
        if (!seenBootstrapIds.has(item.id)) {
          seenBootstrapIds.add(item.id);
          bootstrapListings.push(item);
        }
      }
    }

    const cookiesArr = await page.cookies();
    const cookies = formatCookiesHeader(cookiesArr);

    const session = {
      version: 1,
      site: "facebook",
      timestamp: Date.now(),
      userAgent,
      cookies,
      cookieCount: cookiesArr.length,
      tokens,
      docIds: discoveredDocIds,
    };

    return { session, bootstrapListings };
  } finally {
    await browser.close().catch(() => {});
  }
}

/**
 * Execute a full direct HTTP POST to Facebook's /api/graphql/ endpoint using a
 * bootstrapped (or cached) session, with Chromium already closed.
 */
export async function executeFacebookGraphQLSearch(session, opts, deps = {}) {
  const candidates = buildFacebookSearchDocIdCandidates(session?.docIds || {});
  if (!candidates.length) {
    return {
      ok: false,
      listings: [],
      rateLimited: false,
      staleDocId: true,
      error: "no_search_doc_id",
      diagnostics: [],
    };
  }

  const variables = buildFacebookSearchVariables({
    capturedVars: session?.docIds?._capturedVariables || null,
    query: opts.query,
    lat: opts.lat,
    lng: opts.lng,
    radiusKm: opts.radiusKm,
    minPrice: opts.minPrice,
    maxPrice: opts.maxPrice,
    sort: opts.sort,
    limit: opts.limit,
  });

  const diagnostics = [];
  let rateLimited = false;
  let staleDocId = false;
  let lastError = "";

  for (const candidate of candidates) {
    const payload = buildFacebookGraphQLPayload(session, variables, candidate.id, candidate.name);
    try {
      const response = await directHttpRequest(payload.url, {
        method: "POST",
        headers: payload.headers,
        body: payload.body,
        timeoutMs: Math.min(opts.timeoutMs || 30000, 30000),
        proxyUrl: opts.proxy,
        fetchImpl: deps.fetchImpl || null,
      });
      const text = await response.text();
      if (response.status === 429 || text.includes("1675004")) {
        rateLimited = true;
        lastError = `facebook_rate_limited_http_${response.status}`;
        diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "rate_limit" });
        break;
      }
      if (response.status >= 400) {
        lastError = `facebook_http_${response.status}`;
        diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "http_error", status: response.status });
        continue;
      }
      const parsed = parseFBResponse(text);
      const errors = parsed?.errors || (parsed?.error ? [parsed.error] : []);
      if (errors.length) {
        const desc = describeGraphQLErrors(errors);
        if (desc.rateLimited) {
          rateLimited = true;
          lastError = desc.messages || "facebook_rate_limited";
          diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "rate_limit" });
          break;
        }
        if (desc.staleDocId) {
          staleDocId = true;
          lastError = desc.messages || "stale_doc_id";
          diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "stale_doc_id" });
          continue;
        }
        lastError = desc.messages || "graphql_error";
        diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "graphql_error" });
        continue;
      }

      const feedUnits = extractFeedUnits(parsed);
      if (!feedUnits?.edges) {
        diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "no_feed_units" });
        continue;
      }
      const listings = [];
      const seen = new Set();
      for (const edge of feedUnits.edges) {
        const raw = listingFromFeedEdge(edge);
        const item = normalizeFBListing(raw);
        if (item && !seen.has(item.id)) {
          seen.add(item.id);
          listings.push(item);
        }
      }
      if (listings.length > 0) {
        diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "ok", count: listings.length });
        return {
          ok: true,
          listings,
          rateLimited: false,
          staleDocId: false,
          error: null,
          diagnostics,
        };
      }
      diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "empty_feed" });
    } catch (err) {
      lastError = String(err?.message || err);
      diagnostics.push({ id: candidate.id, name: candidate.name, outcome: "network_error", error: lastError });
    }
  }

  return {
    ok: false,
    listings: [],
    rateLimited,
    staleDocId,
    error: lastError || "facebook_graphql_empty",
    diagnostics,
  };
}

function filterListingsByPrice(listings, minPrice, maxPrice) {
  return (Array.isArray(listings) ? listings : []).filter((item) => {
    if (item?.price == null) return true;
    if (minPrice !== null && item.price < minPrice) return false;
    if (maxPrice !== null && item.price > maxPrice) return false;
    return true;
  });
}

function sanitizeFacebookSessionMeta(session, { cached, cachePath }) {
  const tokenKeys = Object.entries(session?.tokens || {})
    .filter(([, value]) => Boolean(value))
    .map(([key]) => key);
  return {
    ok: true,
    site: "facebook",
    mode: "puppeteer_bootstrap_only",
    cached,
    cachePath,
    timestamp: session?.timestamp || Date.now(),
    userAgent: session?.userAgent || DEFAULT_USER_AGENT,
    cookieCount: Number(session?.cookieCount || 0),
    tokenKeys,
    docIds: {
      search: session?.docIds?.search || null,
      searchContent: session?.docIds?.searchContent || null,
      searchRoot: session?.docIds?.searchRoot || null,
      hasCapturedVariables: Boolean(session?.docIds?._capturedVariables),
    },
    listings: [],
    error: null,
  };
}

export async function fetchFacebook(opts, deps = {}) {
  const cacheDir = deps.cacheDir || opts.cacheDir || os.tmpdir();
  const ttlMs = deps.ttlMs ?? SESSION_CACHE_TTL_MS;
  const nowFn = deps.nowFn || Date.now;
  const bootstrapFn = deps.bootstrapFn || bootstrapFacebookSession;
  const graphqlFn = deps.graphqlFn || executeFacebookGraphQLSearch;
  const cachePath = getSessionCachePath(
    "facebook",
    { proxy: opts.proxy, lat: opts.lat, lng: opts.lng, fbLocationId: opts.fbLocationId },
    cacheDir
  );

  const cachedSession = opts.noCache ? null : readCachedSession(cachePath, ttlMs, nowFn());

  if (opts.bootstrapOnly) {
    if (cachedSession) {
      return sanitizeFacebookSessionMeta(cachedSession, { cached: true, cachePath });
    }
    const { session } = await bootstrapFn(opts, deps);
    if (!opts.noCache) writeCachedSession(cachePath, session);
    return sanitizeFacebookSessionMeta(session, { cached: false, cachePath });
  }

  // Fast path: reuse cached session via pure direct HTTP GraphQL (no Puppeteer launch).
  if (cachedSession) {
    const replay = await graphqlFn(cachedSession, opts, deps);
    if (replay.ok && replay.listings.length > 0) {
      const filtered = filterListingsByPrice(replay.listings, opts.minPrice, opts.maxPrice);
      return {
        ok: true,
        site: "facebook",
        mode: "puppeteer_bootstrap_http",
        listings: filtered.slice(0, opts.limit),
        error: null,
      };
    }
    // Cached session returned empty / stale doc_id / rate limit -> invalidate and re-bootstrap.
    invalidateCachedSession(cachePath);
  }

  // Bootstrap headless Puppeteer -> capture session & immediately close browser -> direct HTTP replay.
  const { session, bootstrapListings = [] } = await bootstrapFn(opts, deps);
  if (!opts.noCache) writeCachedSession(cachePath, session);

  const replay = await graphqlFn(session, opts, deps);
  if (replay.ok && replay.listings.length > 0) {
    const filtered = filterListingsByPrice(replay.listings, opts.minPrice, opts.maxPrice);
    return {
      ok: true,
      site: "facebook",
      mode: "puppeteer_bootstrap_http",
      listings: filtered.slice(0, opts.limit),
      error: null,
    };
  }

  if (replay.rateLimited || replay.staleDocId) {
    invalidateCachedSession(cachePath);
  }

  if (bootstrapListings.length > 0) {
    const filtered = filterListingsByPrice(bootstrapListings, opts.minPrice, opts.maxPrice);
    return {
      ok: true,
      site: "facebook",
      mode: "puppeteer_bootstrap_fallback",
      listings: filtered.slice(0, opts.limit),
      error: null,
    };
  }

  if (!replay.rateLimited && !replay.staleDocId && replay.error === "facebook_graphql_empty") {
    return {
      ok: true,
      site: "facebook",
      mode: "puppeteer_bootstrap_http",
      listings: [],
      error: null,
    };
  }

  throw new Error(replay.error || "facebook_graphql_failed");
}

// ─── Mercari Helpers (modeled on mercari-client.js) ───────────────────────────

export function buildMercariSearchUrl(
  keyword,
  { sortBy = MERCARI_DEFAULT_SORT_BY, minPrice = null, maxPrice = null } = {}
) {
  const url = new URL("/search/", MERCARI_BASE_URL);
  url.searchParams.set("keyword", String(keyword || "").trim());
  url.searchParams.set("sortBy", String(sortBy || MERCARI_DEFAULT_SORT_BY));
  if (Number.isFinite(minPrice)) url.searchParams.set("minPrice", String(Math.round(minPrice * 100)));
  if (Number.isFinite(maxPrice)) url.searchParams.set("maxPrice", String(Math.round(maxPrice * 100)));
  return url.toString();
}

export function buildMercariApiUrl(
  keyword,
  { sortBy = MERCARI_DEFAULT_SORT_BY, minPrice = null, maxPrice = null, limit = 24, templateUrl = "" } = {}
) {
  const q = String(keyword || "").trim();
  let url;
  try {
    url = templateUrl ? new URL(templateUrl) : new URL("/v1/api", MERCARI_BASE_URL);
  } catch {
    url = new URL("/v1/api", MERCARI_BASE_URL);
  }
  url.pathname = "/v1/api";
  const criteria = {
    keyword: q,
    sortBy: Number(sortBy || MERCARI_DEFAULT_SORT_BY),
    length: Math.max(1, Math.min(96, Number(limit) || 24)),
    itemStatuses: [1],
  };
  if (Number.isFinite(minPrice)) criteria.minPrice = Math.round(minPrice * 100);
  if (Number.isFinite(maxPrice)) criteria.maxPrice = Math.round(maxPrice * 100);
  url.searchParams.set("operationName", "searchFacetQuery");
  url.searchParams.set("keyword", q);
  url.searchParams.set("variables", JSON.stringify({ criteria }));
  return url.toString();
}

export function isMercariSearchApiUrl(value) {
  try {
    const url = new URL(value);
    return (
      url.hostname === "www.mercari.com" &&
      url.pathname === "/v1/api" &&
      url.searchParams.get("operationName") === "searchFacetQuery"
    );
  } catch {
    return false;
  }
}

export function isMercariBlockedResponse(status, text = "") {
  return Number(status) === 403 || /Just a moment|cf-mitigated|Cloudflare/i.test(String(text || ""));
}

function centsToDollars(value) {
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return null;
  return Math.round((parsed / 100) * 100) / 100;
}

export function normalizeMercariItems(payload) {
  const source = Array.isArray(payload)
    ? payload
    : payload?.data?.search?.itemsList || payload?.itemsList || [];
  return (Array.isArray(source) ? source : [])
    .map((item) => {
      const id = String(item?.id || "").trim();
      const title = String(item?.name || item?.title || "").trim();
      if (!id || !title) return null;
      const photoUrls = (Array.isArray(item?.photos) ? item.photos : [])
        .map((photo) => photo?.imageUrl || photo?.fullSizeUrl || photo?.thumbnail)
        .filter(Boolean);
      const sellerRaw = item?.seller && typeof item.seller === "object" ? item.seller : null;
      let seller = null;
      if (sellerRaw) {
        const sid = sellerRaw.sellerId ?? sellerRaw.id ?? null;
        const scoreRaw = Number(sellerRaw.score ?? sellerRaw.starRatingScore ?? sellerRaw.sellerScore);
        const rating =
          Number.isFinite(scoreRaw) && scoreRaw > 0
            ? scoreRaw <= 1
              ? Math.round(scoreRaw * 50) / 10
              : scoreRaw
            : null;
        const reviewsRaw = Number(sellerRaw.numRatings ?? sellerRaw.numReviews ?? sellerRaw.ratingsCount);
        seller = {
          id: sid != null ? String(sid) : null,
          name: String(sellerRaw.name ?? sellerRaw.sellerName ?? "").trim() || null,
          rating,
          ratings_count: Number.isFinite(reviewsRaw) && reviewsRaw >= 0 ? Math.round(reviewsRaw) : 0,
        };
      }
      return {
        id,
        title,
        status: item?.status || "",
        price: centsToDollars(item?.price),
        originalPrice: centsToDollars(item?.originalPrice),
        currency: "USD",
        url: `${MERCARI_BASE_URL}/us/item/${id}/`,
        photoUrl: photoUrls[0] || "",
        photoUrls,
        seller,
        brand: item?.brand?.name || "",
        condition: item?.itemCondition?.name || "",
        category: item?.categoryTitle || item?.itemCategory?.name || "",
      };
    })
    .filter(Boolean);
}

async function extractMercariDomListings(page) {
  const rows = await page
    .evaluate(() => {
      const priceRe = /\$[\d,]+(?:\.\d{2})?/g;
      return [...document.links]
        .filter((a) => a.href.includes("/us/item/") || a.href.includes("/item/"))
        .map((a) => {
          const text = a.textContent.trim().replace(/\s+/g, " ");
          const prices = text.match(priceRe) || [];
          const id = (a.href.match(/\/(?:us\/)?item\/([^/?#]+)/) || [])[1] || "";
          const priceText = prices[0] || "";
          const title = priceText ? text.slice(0, text.indexOf(priceText)).trim() : text;
          return { id, href: a.href, title, priceText };
        })
        .filter((r) => r.id && r.title && r.priceText);
    })
    .catch(() => []);
  const seen = new Set();
  return (Array.isArray(rows) ? rows : [])
    .filter((r) => {
      if (seen.has(r.id)) return false;
      seen.add(r.id);
      return true;
    })
    .map((r) => ({
      id: r.id,
      title: r.title,
      status: "on_sale",
      price: Number(r.priceText.replace(/[$,]/g, "")),
      currency: "USD",
      url: r.href.split("?")[0],
      photoUrl: "",
      photoUrls: [],
      seller: null,
      brand: "",
      condition: "",
    }));
}

/**
 * Launch headless Puppeteer solely to solve any Cloudflare challenge and capture
 * cf_clearance + Mercari session cookies (and optional initial searchFacetQuery
 * template/response), then IMMEDIATELY close the browser in `finally`.
 */
export async function bootstrapMercariSession(opts, deps = {}) {
  const puppeteer = deps.puppeteer || (await loadPuppeteer());
  const parsedProxy = parseProxyUrl(opts.proxy);
  const args = [
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--disable-blink-features=AutomationControlled",
  ];
  if (parsedProxy?.server) args.push(`--proxy-server=${parsedProxy.server}`);

  const headless = opts.headless ?? "new";
  const browser = await puppeteer.launch({ headless, args });
  try {
    const page = await browser.newPage();
    const userAgent = opts.userAgent || DEFAULT_USER_AGENT;
    await page.setViewport({ width: 1365, height: 900 });
    await page.setUserAgent(userAgent);
    if (parsedProxy?.username) {
      await page.authenticate({
        username: parsedProxy.username,
        password: parsedProxy.password || "",
      });
    }

    let apiTemplateUrl = "";
    let bootstrapListings = [];
    let settled = false;
    let timer = null;

    const apiPromise = new Promise((resolve) => {
      timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        resolve(null);
      }, deps.apiWaitMs ?? Math.min(opts.timeoutMs || 45000, 15000));

      page.on("response", async (response) => {
        if (settled || !isMercariSearchApiUrl(response.url())) return;
        apiTemplateUrl = response.url();
        const status = response.status();
        try {
          const text = await response.text();
          if (isMercariBlockedResponse(status, text) || status >= 400) return;
          const parsed = JSON.parse(text);
          settled = true;
          clearTimeout(timer);
          resolve(parsed);
        } catch {
          // keep waiting until timeout
        }
      });
    });

    const bootstrapQuery = String(opts.query || "").trim() || "nintendo switch";
    try {
      await page.goto(
        buildMercariSearchUrl(bootstrapQuery, { minPrice: opts.minPrice, maxPrice: opts.maxPrice }),
        { waitUntil: "domcontentloaded", timeout: opts.timeoutMs }
      );
      const apiPayload = await apiPromise;
      if (apiPayload) {
        bootstrapListings = normalizeMercariItems(apiPayload);
      } else if (!opts.bootstrapOnly) {
        bootstrapListings = await extractMercariDomListings(page);
      }
    } finally {
      clearTimeout(timer);
    }

    const cookiesArr = await page.cookies();
    const cookies = formatCookiesHeader(cookiesArr);
    const hasCfClearance = cookiesArr.some((c) => c?.name === "cf_clearance" && c?.value);

    const session = {
      version: 1,
      site: "mercari",
      timestamp: Date.now(),
      userAgent,
      cookies,
      cookieCount: cookiesArr.length,
      hasCfClearance,
      apiTemplateUrl,
    };

    return { session, bootstrapListings };
  } finally {
    await browser.close().catch(() => {});
  }
}

/**
 * Execute a full direct HTTP GET request to Mercari's /v1/api searchFacetQuery
 * endpoint using cached/bootstrapped cookies, with Chromium already closed.
 */
export async function executeMercariHttpSearch(session, opts, deps = {}) {
  const apiUrl = buildMercariApiUrl(opts.query, {
    minPrice: opts.minPrice,
    maxPrice: opts.maxPrice,
    limit: opts.limit,
    templateUrl: session?.apiTemplateUrl || "",
  });
  const headers = {
    accept: "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": session?.userAgent || opts.userAgent || DEFAULT_USER_AGENT,
    origin: MERCARI_BASE_URL,
    referer: buildMercariSearchUrl(opts.query, { minPrice: opts.minPrice, maxPrice: opts.maxPrice }),
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
  };
  if (session?.cookies) headers.cookie = session.cookies;

  try {
    const response = await directHttpRequest(apiUrl, {
      method: "GET",
      headers,
      timeoutMs: Math.min(opts.timeoutMs || 30000, 30000),
      proxyUrl: opts.proxy,
      fetchImpl: deps.fetchImpl || null,
    });
    const text = await response.text();
    if (isMercariBlockedResponse(response.status, text)) {
      return {
        ok: false,
        listings: [],
        blocked: true,
        status: response.status,
        error: "mercari_blocked",
      };
    }
    if (response.status >= 400) {
      return {
        ok: false,
        listings: [],
        blocked: false,
        status: response.status,
        error: `mercari_http_${response.status}`,
      };
    }
    const payload = JSON.parse(text);
    const listings = normalizeMercariItems(payload);
    return {
      ok: true,
      listings,
      blocked: false,
      status: response.status,
      error: null,
    };
  } catch (err) {
    return {
      ok: false,
      listings: [],
      blocked: false,
      status: 0,
      error: String(err?.message || err),
    };
  }
}

function sanitizeMercariSessionMeta(session, { cached, cachePath }) {
  return {
    ok: true,
    site: "mercari",
    mode: "puppeteer_bootstrap_only",
    cached,
    cachePath,
    timestamp: session?.timestamp || Date.now(),
    userAgent: session?.userAgent || DEFAULT_USER_AGENT,
    cookieCount: Number(session?.cookieCount || 0),
    hasCfClearance: Boolean(session?.hasCfClearance),
    hasApiTemplate: Boolean(session?.apiTemplateUrl),
    listings: [],
    error: null,
  };
}

export async function fetchMercari(opts, deps = {}) {
  const cacheDir = deps.cacheDir || opts.cacheDir || os.tmpdir();
  const ttlMs = deps.ttlMs ?? SESSION_CACHE_TTL_MS;
  const nowFn = deps.nowFn || Date.now;
  const bootstrapFn = deps.bootstrapFn || bootstrapMercariSession;
  const httpSearchFn = deps.httpSearchFn || executeMercariHttpSearch;
  const cachePath = getSessionCachePath("mercari", { proxy: opts.proxy }, cacheDir);

  const cachedSession = opts.noCache ? null : readCachedSession(cachePath, ttlMs, nowFn());

  if (opts.bootstrapOnly) {
    if (cachedSession) {
      return sanitizeMercariSessionMeta(cachedSession, { cached: true, cachePath });
    }
    const { session } = await bootstrapFn(opts, deps);
    if (!opts.noCache) writeCachedSession(cachePath, session);
    return sanitizeMercariSessionMeta(session, { cached: false, cachePath });
  }

  // Fast path: reuse cached cookies via direct HTTP GET (no Puppeteer launch).
  if (cachedSession) {
    const replay = await httpSearchFn(cachedSession, opts, deps);
    if (replay.ok && replay.listings.length > 0) {
      const filtered = filterListingsByPrice(replay.listings, opts.minPrice, opts.maxPrice);
      return {
        ok: true,
        site: "mercari",
        mode: "puppeteer_bootstrap_http",
        listings: filtered.slice(0, opts.limit),
        error: null,
      };
    }
    invalidateCachedSession(cachePath);
  }

  // Bootstrap headless Puppeteer -> solve Cloudflare/capture cookies & close browser -> direct HTTP GET.
  const { session, bootstrapListings = [] } = await bootstrapFn(opts, deps);
  if (!opts.noCache) writeCachedSession(cachePath, session);

  const replay = await httpSearchFn(session, opts, deps);
  if (replay.ok && replay.listings.length > 0) {
    const filtered = filterListingsByPrice(replay.listings, opts.minPrice, opts.maxPrice);
    return {
      ok: true,
      site: "mercari",
      mode: "puppeteer_bootstrap_http",
      listings: filtered.slice(0, opts.limit),
      error: null,
    };
  }

  if (replay.blocked) {
    invalidateCachedSession(cachePath);
  }

  if (bootstrapListings.length > 0) {
    const filtered = filterListingsByPrice(bootstrapListings, opts.minPrice, opts.maxPrice);
    return {
      ok: true,
      site: "mercari",
      mode: "puppeteer_bootstrap_fallback",
      listings: filtered.slice(0, opts.limit),
      error: null,
    };
  }

  if (replay.ok) {
    return {
      ok: true,
      site: "mercari",
      mode: "puppeteer_bootstrap_http",
      listings: [],
      error: null,
    };
  }

  throw new Error(replay.error || "mercari_http_failed");
}

// ─── Entrypoint ───────────────────────────────────────────────────────────────

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (!opts.site || !["facebook", "mercari"].includes(opts.site)) {
    process.stdout.write(
      JSON.stringify({
        ok: false,
        site: opts.site || "unknown",
        mode: "puppeteer_bootstrap_http",
        listings: [],
        error: "unsupported_site",
      }) + "\n"
    );
    process.exit(1);
  }
  if (!opts.bootstrapOnly && !opts.query.trim()) {
    process.stdout.write(
      JSON.stringify({
        ok: true,
        site: opts.site,
        mode: "puppeteer_bootstrap_http",
        listings: [],
        error: null,
      }) + "\n"
    );
    return;
  }
  try {
    const result = opts.site === "facebook" ? await fetchFacebook(opts) : await fetchMercari(opts);
    process.stdout.write(JSON.stringify(result) + "\n");
  } catch (err) {
    process.stdout.write(
      JSON.stringify({
        ok: false,
        site: opts.site,
        mode: "puppeteer_bootstrap_http",
        listings: [],
        error: String(err?.message || err),
      }) + "\n"
    );
    process.exit(1);
  }
}

const isDirectRun =
  Boolean(process.argv[1]) && pathToFileURL(path.resolve(process.argv[1])).href === import.meta.url;
if (isDirectRun) {
  main();
}
