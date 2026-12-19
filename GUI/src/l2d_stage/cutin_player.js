/**
 * Track B: Manifest-driven VP9-alpha WebM Cut-in player with slash/panel spark state.
 * Strictly validates all manifest URLs through `url_guard.js` (zero external URLs).
 */

import { assertLocalUrl, resolveLocalUrl } from './url_guard.js';

export const VP9_ALPHA_MIME = 'video/webm; codecs="vp9"';

export const DEFAULT_CUTIN_MANIFEST = Object.freeze({
  version: 1,
  codec: 'vp9-alpha',
  pixelFormat: 'yuva420p',
  clips: {
    BURST_CRAWL_START: {
      src: './assets/cutin_burst_crawl.webm',
      durationMs: 1800,
      fx: { kind: 'slash-banner', accent: '#f5b841', sparkCount: 18 },
    },
    ALL_TASKS_COMPLETE: {
      src: './assets/cutin_all_complete.webm',
      durationMs: 2400,
      fx: { kind: 'manga-panels', accent: '#ffd56b', sparkCount: 24 },
    },
    SECRET_HEADPAT_COMBO: {
      src: './assets/cutin_headpat_secret.webm',
      durationMs: 2600,
      fx: { kind: 'warm-halo', accent: '#ff9ec4', sparkCount: 20 },
    },
  },
});

/**
 * Validates a cut-in manifest object, rejecting any clip or FX texture that points
 * to an external URL before it can ever touch `<video>` or `fetch()`.
 */
export function validateCutinManifest(manifest, baseUrl = '') {
  if (!manifest || typeof manifest !== 'object' || !manifest.clips || typeof manifest.clips !== 'object') {
    throw new TypeError('Invalid cutin_manifest.json: missing "clips" map');
  }

  const normalizedClips = {};
  for (const [eventId, rawClip] of Object.entries(manifest.clips)) {
    if (!rawClip || typeof rawClip !== 'object') {
      throw new TypeError(`Invalid cutin clip entry for "${eventId}"`);
    }
    const rawSrc = rawClip.src || rawClip.file || rawClip.webm || rawClip.video;
    const safeSrc = resolveLocalUrl(rawSrc, baseUrl);
    const durationMs =
      Number(rawClip.durationMs) > 0
        ? Number(rawClip.durationMs)
        : Number(rawClip.duration_s) > 0
          ? Number(rawClip.duration_s) * 1000
          : 2000;

    let fx = null;
    if (rawClip.fx && typeof rawClip.fx === 'object') {
      fx = {
        kind: String(rawClip.fx.kind || 'slash-banner'),
        accent: String(rawClip.fx.accent || '#f5b841'),
        sparkCount: Math.max(0, Math.min(32, Math.floor(Number(rawClip.fx.sparkCount) || 16))),
        texture: rawClip.fx.texture ? resolveLocalUrl(rawClip.fx.texture, baseUrl) : null,
      };
    }

    normalizedClips[eventId] = Object.freeze({
      eventId,
      src: safeSrc,
      durationMs,
      fx,
    });
  }

  return Object.freeze({
    version: manifest.version || 1,
    codec: manifest.codec || 'vp9-alpha',
    pixelFormat: manifest.pixelFormat || 'yuva420p',
    clips: Object.freeze(normalizedClips),
  });
}

export class CutinPlayer {
  constructor({ video = null, baseUrl = '', manifest = null, onStart = null, onComplete = null, onError = null } = {}) {
    this.video = video;
    this.baseUrl = baseUrl;
    this.manifest = manifest ? validateCutinManifest(manifest, baseUrl) : null;
    this.onStart = typeof onStart === 'function' ? onStart : null;
    this.onComplete = typeof onComplete === 'function' ? onComplete : null;
    this.onError = typeof onError === 'function' ? onError : null;

    this._activeClip = null;
    this._elapsedMs = 0;
    this._pausedByFreeze = false;
    this._onEndedBound = () => this._finishActive('ended');
    this._onErrorBound = (err) => {
      if (this.onError) this.onError(err);
      this.stop();
    };

    if (this.video && typeof this.video.addEventListener === 'function') {
      this.video.addEventListener('ended', this._onEndedBound);
      this.video.addEventListener('error', this._onErrorBound);
    }
  }

  get isPlaying() {
    return this._activeClip !== null && !this._pausedByFreeze;
  }

  get activeEventId() {
    return this._activeClip ? this._activeClip.eventId : null;
  }

  supportsVp9Alpha() {
    if (!this.video || typeof this.video.canPlayType !== 'function') {
      return true;
    }
    const support = this.video.canPlayType(VP9_ALPHA_MIME);
    return support === 'probably' || support === 'maybe';
  }

  async loadManifest(manifestUrl, safeFetcher) {
    const cleanUrl = resolveLocalUrl(manifestUrl, this.baseUrl);
    const resp = await safeFetcher.fetch(cleanUrl);
    if (!resp || (typeof resp.ok === 'boolean' && !resp.ok)) {
      throw new Error(`Failed to load cut-in manifest "${cleanUrl}"`);
    }
    const raw = await resp.json();
    const manifestBase = cleanUrl.includes('/') ? cleanUrl.slice(0, cleanUrl.lastIndexOf('/') + 1) : this.baseUrl;
    this.manifest = validateCutinManifest(raw, manifestBase);
    return this.manifest;
  }

  setManifest(manifest) {
    this.manifest = validateCutinManifest(manifest, this.baseUrl);
    return this.manifest;
  }

  /**
   * Starts playing a manifest-defined VP9-alpha WebM cut-in.
   */
  async play(eventId, { reducedMotion = false, frozen = false } = {}) {
    if (reducedMotion || frozen) {
      return { started: false, reason: reducedMotion ? 'reduced_motion' : 'frozen' };
    }
    if (!this.manifest) {
      this.manifest = validateCutinManifest(DEFAULT_CUTIN_MANIFEST, this.baseUrl);
    }
    const clip = this.manifest.clips[eventId];
    if (!clip) {
      throw new RangeError(`Unknown cut-in eventId: "${eventId}"`);
    }

    // Defense-in-depth local URL check before binding to <video>
    const safeSrc = assertLocalUrl(clip.src, `cutin:${eventId}`);

    if (this._activeClip) {
      this.stop();
    }

    this._activeClip = clip;
    this._elapsedMs = 0;
    this._pausedByFreeze = false;

    if (this.video) {
      this.video.muted = true;
      this.video.playsInline = true;
      this.video.loop = false;
      this.video.src = safeSrc;
      try {
        this.video.currentTime = 0;
      } catch {
        // Ignore if metadata is not yet loaded
      }
      if (this.video.dataset) {
        this.video.dataset.active = 'true';
        this.video.dataset.event = eventId;
      }
      if (typeof this.video.play === 'function') {
        await this.video.play();
      }
    }

    if (this.onStart) {
      this.onStart({ eventId, clip });
    }

    return { started: true, eventId, src: safeSrc, durationMs: clip.durationMs };
  }

  /**
   * Advances cut-in elapsed clock during active RAF frames.
   */
  update(dtSec) {
    if (!this._activeClip || this._pausedByFreeze) return null;
    if (!Number.isFinite(dtSec) || dtSec <= 0) return null;
    this._elapsedMs += dtSec * 1000;
    const progress = Math.min(1, this._elapsedMs / this._activeClip.durationMs);

    if (this._elapsedMs >= this._activeClip.durationMs) {
      const finishedEvent = this._activeClip.eventId;
      this._finishActive('duration');
      return { eventId: finishedEvent, progress: 1, completed: true };
    }

    return {
      eventId: this._activeClip.eventId,
      progress,
      completed: false,
      fx: this._activeClip.fx,
    };
  }

  freeze() {
    if (!this._activeClip || this._pausedByFreeze) return;
    this._pausedByFreeze = true;
    if (this.video && typeof this.video.pause === 'function') {
      this.video.pause();
    }
  }

  resume() {
    if (!this._activeClip || !this._pausedByFreeze) return;
    this._pausedByFreeze = false;
    if (this.video && typeof this.video.play === 'function') {
      Promise.resolve(this.video.play()).catch((err) => {
        if (this.onError) this.onError(err);
      });
    }
  }

  stop() {
    this._activeClip = null;
    this._elapsedMs = 0;
    this._pausedByFreeze = false;
    if (this.video) {
      if (typeof this.video.pause === 'function') this.video.pause();
      if (typeof this.video.removeAttribute === 'function') {
        this.video.removeAttribute('src');
      } else {
        this.video.src = '';
      }
      if (typeof this.video.load === 'function') {
        this.video.load();
      }
      if (this.video.dataset) {
        this.video.dataset.active = 'false';
        delete this.video.dataset.event;
      }
    }
  }

  _finishActive(reason) {
    const finished = this._activeClip;
    if (!finished) return;
    this.stop();
    if (this.onComplete) {
      this.onComplete({ eventId: finished.eventId, reason });
    }
  }

  destroy() {
    this.stop();
    if (this.video && typeof this.video.removeEventListener === 'function') {
      this.video.removeEventListener('ended', this._onEndedBound);
      this.video.removeEventListener('error', this._onErrorBound);
    }
    this.video = null;
  }
}
