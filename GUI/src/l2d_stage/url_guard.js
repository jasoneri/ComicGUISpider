/**
 * Zero-external-URL guard for CGS offline L2D stage (`cgs-stage://` + relative paths only).
 * Spec red line 3: zero runtime network access, zero external URLs.
 */

export class ExternalUrlBlockedError extends Error {
  constructor(url, reason) {
    super(`Blocked external or disallowed URL "${url}": ${reason}`);
    this.name = 'ExternalUrlBlockedError';
    this.url = url;
    this.reason = reason;
  }
}

const SCHEME_RE = /^([a-zA-Z][a-zA-Z0-9+.-]*):/;
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;
const ALLOWED_LOCAL_SCHEMES = new Set(['cgs-stage']);

/**
 * Validates that `rawUrl` is strictly local (relative path or `cgs-stage://`).
 * Rejects `http:`, `https:`, `//` protocol-relative, `ws:`, `wss:`, `ftp:`, `file:`, etc.
 *
 * @param {string} rawUrl
 * @param {string} [context]
 * @returns {string} normalized local URL
 */
export function assertLocalUrl(rawUrl, context = 'resource') {
  if (typeof rawUrl !== 'string') {
    throw new ExternalUrlBlockedError(String(rawUrl), `${context} URL must be a string`);
  }
  const trimmed = rawUrl.trim();
  if (!trimmed) {
    throw new ExternalUrlBlockedError(rawUrl, `${context} URL cannot be empty`);
  }
  if (CONTROL_CHAR_RE.test(trimmed)) {
    throw new ExternalUrlBlockedError(rawUrl, `${context} URL contains control characters`);
  }
  if (trimmed.startsWith('//') || trimmed.startsWith('\\\\')) {
    throw new ExternalUrlBlockedError(trimmed, `protocol-relative URL forbidden in ${context}`);
  }

  const schemeMatch = SCHEME_RE.exec(trimmed);
  if (schemeMatch) {
    const scheme = schemeMatch[1].toLowerCase();
    if (!ALLOWED_LOCAL_SCHEMES.has(scheme)) {
      throw new ExternalUrlBlockedError(
        trimmed,
        `scheme "${scheme}:" forbidden in offline ${context}`
      );
    }
    return trimmed;
  }

  // Relative path (e.g. "./cutin_manifest.json", "assets/x.webp", "/stage/a.json")
  return trimmed;
}

/**
 * Resolves a local relative URL against an optional local base URL while enforcing
 * the zero-external-URL invariant on both inputs and the resolved output.
 *
 * @param {string} rawUrl
 * @param {string} [baseUrl]
 * @returns {string}
 */
export function resolveLocalUrl(rawUrl, baseUrl = '') {
  const clean = assertLocalUrl(rawUrl, 'asset');
  if (SCHEME_RE.test(clean) || !baseUrl) {
    return clean;
  }

  const cleanBase = assertLocalUrl(baseUrl, 'baseUrl');
  if (clean.startsWith('/')) {
    const baseScheme = SCHEME_RE.exec(cleanBase);
    if (baseScheme) {
      // Extract cgs-stage://authority
      const hostMatch = /^([a-zA-Z][a-zA-Z0-9+.-]*:\/\/[^/?#]*)/.exec(cleanBase);
      if (hostMatch) {
        return assertLocalUrl(`${hostMatch[1]}${clean}`, 'resolved');
      }
    }
    return clean;
  }

  const normalizedBase = cleanBase.endsWith('/')
    ? cleanBase
    : cleanBase.slice(0, cleanBase.lastIndexOf('/') + 1);

  const rel = clean.startsWith('./') ? clean.slice(2) : clean;
  return assertLocalUrl(`${normalizedBase}${rel}`, 'resolved');
}

/**
 * Creates a guarded fetch wrapper that strictly blocks any external URL before
 * invoking the underlying fetch implementation.
 *
 * @param {Function} rawFetch
 * @param {{ baseUrl?: string, onRequest?: (url: string) => void }} [options]
 */
export function createSafeFetcher(rawFetch, options = {}) {
  const { baseUrl = '', onRequest = null } = options;
  const requestedUrls = [];

  async function safeFetch(input, init) {
    const rawUrl = typeof input === 'string' ? input : input && input.url;
    const resolved = resolveLocalUrl(rawUrl, baseUrl);
    if (typeof rawFetch !== 'function') {
      throw new Error(`No fetch implementation available to load "${resolved}"`);
    }
    requestedUrls.push(resolved);
    if (typeof onRequest === 'function') {
      onRequest(resolved);
    }
    return rawFetch(resolved, init);
  }

  return {
    fetch: safeFetch,
    getRequestedUrls: () => requestedUrls.slice(),
  };
}
