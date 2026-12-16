/**
 * CGS Offline L2D Stage & Cut-in Runtime Orchestrator (N2).
 *
 * Pure ES module with injectable RAF, clock, fetch, document, window, and WebGL seams
 * so both Qt6 QWebEngineView (`cgs-stage://`) and Node `node --test` drive the exact
 * same runtime code headlessly with zero network access and zero ghosting.
 */

import { createSafeFetcher, resolveLocalUrl } from './url_guard.js';
import { Spine42Runtime, parseSpineAtlas } from './spine42.js';
import { StageWebGLRenderer } from './webgl_renderer.js';
import { CutinPlayer } from './cutin_player.js';

export class L2dStageRuntime {
  constructor(options = {}) {
    this.mode = options.mode === 'cutin' ? 'cutin' : 'stage';
    this.baseUrl = options.baseUrl || '';
    this.doc = options.document ?? (typeof document !== 'undefined' ? document : null);
    this.win = options.window ?? (typeof window !== 'undefined' ? window : null);

    this._raf =
      options.raf ||
      (this.win && typeof this.win.requestAnimationFrame === 'function'
        ? (cb) => this.win.requestAnimationFrame(cb)
        : null);
    this._cancelRaf =
      options.cancelRaf ||
      (this.win && typeof this.win.cancelAnimationFrame === 'function'
        ? (id) => this.win.cancelAnimationFrame(id)
        : null);
    this._now =
      options.now ||
      (typeof performance !== 'undefined' && typeof performance.now === 'function'
        ? () => performance.now()
        : () => Date.now());

    const rawFetch =
      options.fetch ?? (typeof globalThis.fetch === 'function' ? globalThis.fetch.bind(globalThis) : null);
    this.fetcher = createSafeFetcher(rawFetch, {
      baseUrl: this.baseUrl,
      onRequest: options.onRequest || null,
    });

    this.fpsCap = Math.max(1, Number(options.stageFpsCap) || 60);
    this.reducedMotion = Boolean(options.reducedMotion);
    this.degradedMode = Boolean(options.degradedMode);

    this.onSecretCombo = typeof options.onSecretCombo === 'function' ? options.onSecretCombo : null;
    this.onFreezeChange = typeof options.onFreezeChange === 'function' ? options.onFreezeChange : null;
    this._autoPlaySecretCutin = Boolean(options.autoPlaySecretCutin);
    this._handleSecretCombo = (payload) => {
      if (this.onSecretCombo) this.onSecretCombo(payload);
      if (this._autoPlaySecretCutin && this.cutin && this.cutin.manifest) {
        this.playCutin('SECRET_HEADPAT_COMBO').catch(() => {});
      }
    };

    this.spine = new Spine42Runtime(options.skeletonData || null, options.atlas || null, {
      reducedMotion: this.reducedMotion,
      onSecretCombo: this._handleSecretCombo,
    });

    this.renderer = new StageWebGLRenderer({
      ...(options.rendererOptions || {}),
      dustCount: options.dustCount ?? 20,
    });
    this.renderer.init(options.canvas || null, options.gl || null);

    this.cutin = new CutinPlayer({
      video: options.video || null,
      baseUrl: this.baseUrl,
      manifest: options.cutinManifest || null,
      onStart: options.onCutinStart || null,
      onComplete: options.onCutinComplete || null,
      onError: options.onCutinError || null,
    });

    // Freeze / lifecycle state (hard 0fps guarantee)
    this._started = false;
    this._destroyed = false;
    this._hostActive = true;
    this._docHidden = Boolean(this.doc && this.doc.visibilityState === 'hidden');
    this._windowFocused = true;
    this._manualFreeze = false;
    this._rafId = null;
    this._lastFrameTime = null;

    // Telemetry for verifiable assertions
    this.frameCount = 0;
    this.rafScheduledCount = 0;
    this.rafCancelledCount = 0;

    // Bound event handlers
    this._onVisibilityChange = () => {
      this._docHidden = Boolean(this.doc && this.doc.visibilityState === 'hidden');
      this._syncLoopState();
    };
    this._onWindowBlur = () => {
      this._windowFocused = false;
      this._syncLoopState();
    };
    this._onWindowFocus = () => {
      this._windowFocused = true;
      this._syncLoopState();
    };
    this._onPageHide = () => {
      this._docHidden = true;
      this._syncLoopState();
    };
    this._onPageShow = () => {
      this._docHidden = Boolean(this.doc && this.doc.visibilityState === 'hidden');
      this._syncLoopState();
    };
    this._tickBound = (ts) => this._tick(ts);

    this._bindLifecycleEvents();
  }

  get isFrozen() {
    return (
      this._destroyed ||
      !this._started ||
      !this._hostActive ||
      this._docHidden ||
      !this._windowFocused ||
      this._manualFreeze
    );
  }

  _bindLifecycleEvents() {
    if (this.doc && typeof this.doc.addEventListener === 'function') {
      this.doc.addEventListener('visibilitychange', this._onVisibilityChange);
    }
    if (this.win && typeof this.win.addEventListener === 'function') {
      this.win.addEventListener('blur', this._onWindowBlur);
      this.win.addEventListener('focus', this._onWindowFocus);
      this.win.addEventListener('pagehide', this._onPageHide);
      this.win.addEventListener('pageshow', this._onPageShow);
    }
  }

  _unbindLifecycleEvents() {
    if (this.doc && typeof this.doc.removeEventListener === 'function') {
      this.doc.removeEventListener('visibilitychange', this._onVisibilityChange);
    }
    if (this.win && typeof this.win.removeEventListener === 'function') {
      this.win.removeEventListener('blur', this._onWindowBlur);
      this.win.removeEventListener('focus', this._onWindowFocus);
      this.win.removeEventListener('pagehide', this._onPageHide);
      this.win.removeEventListener('pageshow', this._onPageShow);
    }
  }

  /**
   * Loads offline Spine skeleton, `.atlas`, and Track B `cutin_manifest.json`
   * strictly through the zero-external-URL safe fetcher.
   */
  async loadAssets({ skeletonUrl = null, atlasUrl = null, manifestUrl = null } = {}) {
    let atlas = this.spine.atlas;
    let skeletonData = null;

    if (atlasUrl) {
      const cleanAtlasUrl = resolveLocalUrl(atlasUrl, this.baseUrl);
      const resp = await this.fetcher.fetch(cleanAtlasUrl);
      if (!resp || (typeof resp.ok === 'boolean' && !resp.ok)) {
        throw new Error(`Failed to load Spine atlas "${cleanAtlasUrl}"`);
      }
      const atlasText = await resp.text();
      atlas = parseSpineAtlas(atlasText);
    }

    if (skeletonUrl) {
      const cleanSkelUrl = resolveLocalUrl(skeletonUrl, this.baseUrl);
      const resp = await this.fetcher.fetch(cleanSkelUrl);
      if (!resp || (typeof resp.ok === 'boolean' && !resp.ok)) {
        throw new Error(`Failed to load Spine skeleton "${cleanSkelUrl}"`);
      }
      skeletonData = await resp.json();
    }

    if (skeletonData || atlasUrl) {
      this.spine = new Spine42Runtime(skeletonData, atlas, {
        reducedMotion: this.reducedMotion,
        onSecretCombo: this._handleSecretCombo,
      });
    }

    if (manifestUrl) {
      await this.cutin.loadManifest(manifestUrl, this.fetcher);
    }

    return {
      atlasPages: atlas ? atlas.pages.map((p) => p.name) : [],
      slots: this.spine.getActiveSlots(),
      cutinEvents: this.cutin.manifest ? Object.keys(this.cutin.manifest.clips) : [],
    };
  }

  start() {
    if (this._destroyed) return this;
    this._started = true;
    this._docHidden = Boolean(this.doc && this.doc.visibilityState === 'hidden');
    this._syncLoopState();
    return this;
  }

  stop() {
    this._started = false;
    this._syncLoopState();
    return this;
  }

  freeze() {
    this._manualFreeze = true;
    this._syncLoopState();
  }

  resume() {
    this._manualFreeze = false;
    this._syncLoopState();
  }

  /**
   * Called by Qt host when the window is minimized, inactive, or occluded.
   */
  setActive(active) {
    this._hostActive = Boolean(active);
    this._syncLoopState();
  }

  setOptions({ stageFpsCap, reducedMotion, degradedMode } = {}) {
    if (stageFpsCap !== undefined) {
      this.fpsCap = Math.max(1, Number(stageFpsCap) || 60);
    }
    if (reducedMotion !== undefined) {
      this.reducedMotion = Boolean(reducedMotion);
      this.spine.reducedMotion = this.reducedMotion;
      if (this.reducedMotion) this.cutin.stop();
    }
    if (degradedMode !== undefined) {
      this.degradedMode = Boolean(degradedMode);
    }
  }

  setGaze(nx, ny) {
    this.spine.setGaze(nx, ny);
  }

  triggerHeadpat(nx = 0, ny = 0, nowMs = this._now()) {
    return this.spine.triggerHeadpat(nx, ny, nowMs);
  }

  setSlotAttachment(slotName, attachmentName) {
    return this.spine.setSlotAttachment(slotName, attachmentName);
  }

  setExpression(expr) {
    this.spine.setExpression(expr);
  }

  async playCutin(eventId) {
    return this.cutin.play(eventId, {
      reducedMotion: this.reducedMotion,
      frozen: this.isFrozen,
    });
  }

  stopCutin() {
    this.cutin.stop();
  }

  _syncLoopState() {
    const frozen = this.isFrozen;
    if (frozen) {
      this._cancelPendingRaf();
      this._lastFrameTime = null;
      this.cutin.freeze();
      if (this.onFreezeChange) this.onFreezeChange(true);
    } else {
      this.cutin.resume();
      if (this.onFreezeChange) this.onFreezeChange(false);
      if (this._rafId === null) {
        this._lastFrameTime = null;
        this._scheduleNextFrame();
      }
    }
  }

  _cancelPendingRaf() {
    if (this._rafId !== null) {
      const id = this._rafId;
      this._rafId = null;
      if (typeof this._cancelRaf === 'function') {
        this._cancelRaf(id);
        this.rafCancelledCount += 1;
      }
    }
  }

  _scheduleNextFrame() {
    if (this.isFrozen || this._rafId !== null || typeof this._raf !== 'function') {
      return;
    }
    this.rafScheduledCount += 1;
    this._rafId = this._raf(this._tickBound);
  }

  _tick(timestamp) {
    this._rafId = null;

    // Hard 0fps freeze guard: even if an already-queued callback fires on the same turn
    // after visibilitychange/blur/inactive, execute ZERO work and schedule ZERO RAFs.
    if (this.isFrozen) {
      return;
    }

    const now = Number.isFinite(timestamp) ? timestamp : this._now();
    const effectiveFps = this.degradedMode ? Math.min(this.fpsCap, 30) : this.fpsCap;
    const minIntervalMs = 1000 / effectiveFps;

    if (this._lastFrameTime !== null) {
      const elapsedMs = now - this._lastFrameTime;
      // Allow tiny jitter tolerance (0.5ms) while respecting FPS cap
      if (elapsedMs + 0.5 < minIntervalMs) {
        this._scheduleNextFrame();
        return;
      }
    }

    const dtSec = this._lastFrameTime === null ? 1 / effectiveFps : Math.max(0, (now - this._lastFrameTime) / 1000);
    this._lastFrameTime = now;
    this.frameCount += 1;

    if (this.mode === 'stage') {
      this.spine.update(dtSec);
      const drawList = this.spine.getDrawList();
      this.renderer.renderFrame({
        drawList,
        dt: dtSec,
        degradedMode: this.degradedMode,
        reducedMotion: this.reducedMotion,
      });
    } else {
      // Cut-in overlay clears WebGL surface to transparent 0 alpha each frame
      this.renderer.renderFrame({
        drawList: [],
        dt: dtSec,
        degradedMode: this.degradedMode,
        reducedMotion: this.reducedMotion,
      });
    }

    if (this.cutin.isPlaying) {
      this.cutin.update(dtSec);
    }

    this._scheduleNextFrame();
  }

  getStats() {
    return {
      mode: this.mode,
      isFrozen: this.isFrozen,
      frameCount: this.frameCount,
      rafScheduledCount: this.rafScheduledCount,
      rafCancelledCount: this.rafCancelledCount,
      activeSlots: this.spine.getActiveSlots(),
      activeAttachments: this.spine.getActiveAttachments(),
      rendererOptions: this.renderer.options,
      rendererStats: {
        ...this.renderer.stats,
        lastDrawAttachments: this.renderer.stats.lastDrawAttachments.slice(),
      },
      dustParticleCount: this.renderer.stats.lastParticleCount,
      cutinPlaying: this.cutin.isPlaying,
      cutinEventId: this.cutin.activeEventId,
      requestedUrls: this.fetcher.getRequestedUrls(),
    };
  }

  destroy() {
    if (this._destroyed) return;
    this._destroyed = true;
    this._started = false;
    this._cancelPendingRaf();
    this._unbindLifecycleEvents();
    this.cutin.destroy();
    this.renderer.destroy();
  }
}
