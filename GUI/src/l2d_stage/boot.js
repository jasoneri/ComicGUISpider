/**
 * Browser entrypoint for `GUI/src/l2d_stage/index.html` (`cgs-stage://` offline host).
 * Never mutates `html` or `body` background styles (Spec red line 4).
 */

import { L2dStageRuntime } from './stage_runtime.js';
import { assertLocalUrl } from './url_guard.js';

function readLocalQueryParam(params, key) {
  const val = params.get(key);
  if (!val) return null;
  return assertLocalUrl(val, `query:${key}`);
}

export async function bootStage({ doc = document, win = window } = {}) {
  const params = new URLSearchParams((win.location && win.location.search) || '');
  const mode = params.get('mode') === 'cutin' ? 'cutin' : 'stage';
  const stageRoot = doc.getElementById('l2d-stage-root');
  const canvas = doc.getElementById('l2d-stage-canvas');
  const video = doc.getElementById('cutin-video');

  if (stageRoot && stageRoot.dataset) {
    stageRoot.dataset.mode = mode;
  }

  const syncCanvasSize = () => {
    if (!canvas) return;
    const dpr = Math.min(win.devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.floor((win.innerWidth || 640) * dpr));
    const h = Math.max(1, Math.floor((win.innerHeight || 640) * dpr));
    if (canvas.width !== w) canvas.width = w;
    if (canvas.height !== h) canvas.height = h;
  };
  syncCanvasSize();
  win.addEventListener('resize', syncCanvasSize);

  const runtime = new L2dStageRuntime({
    mode,
    canvas,
    video,
    document: doc,
    window: win,
    autoPlaySecretCutin: mode === 'stage',
  });

  const skeletonUrl = readLocalQueryParam(params, 'skeleton');
  const atlasUrl = readLocalQueryParam(params, 'atlas');
  const manifestUrl = readLocalQueryParam(params, 'manifest');

  if (skeletonUrl || atlasUrl || manifestUrl) {
    await runtime.loadAssets({ skeletonUrl, atlasUrl, manifestUrl });
  }

  if (mode === 'stage' && canvas) {
    canvas.addEventListener('pointerdown', (ev) => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const nx = ((ev.clientX - rect.left) / rect.width) * 2 - 1;
      const ny = 1 - ((ev.clientY - rect.top) / rect.height) * 2;
      // Head region roughly upper half of mascot canvas
      if (ny >= -0.05) {
        runtime.triggerHeadpat(nx, ny);
      }
    });
  }

  runtime.start();

  // Expose Qt QWebEngineView bridge (`page().runJavaScript("window.CgsL2dStage...")`)
  win.CgsL2dStage = runtime;
  win.CgsL2dStageReady = true;
  if (typeof win.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
    win.dispatchEvent(new CustomEvent('cgs-stage-ready', { detail: { mode } }));
  }
  return runtime;
}

if (typeof document !== 'undefined' && typeof window !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      bootStage().catch((err) => console.error('[CgsL2dStage] boot failed:', err));
    });
  } else {
    bootStage().catch((err) => console.error('[CgsL2dStage] boot failed:', err));
  }
}
