/**
 * Spine 4.2 offline runtime core for CGS L2D stage:
 * - Spine 4.2 `.atlas` and skeleton JSON loader
 * - Zero-residue BA slot swapping (`eye_slot`, `mouth_slot`, `blush_slot`, etc.)
 * - Normalized `(nx, ny)` gaze-follow IK
 * - Second-order spring-damper physics (`zeta = 0.65`) for hair/tail/headpat rebound
 * - 1.8s / >=5-pat secret combo detector (`SECRET_HEADPAT_COMBO`)
 */

import { assertLocalUrl } from './url_guard.js';

export const SPRING_DEFAULT_ZETA = 0.65;
export const HEADPAT_COMBO_WINDOW_MS = 1800;
export const HEADPAT_COMBO_THRESHOLD = 5;
export const HEADPAT_EXPRESSION_HOLD_SEC = 1.4;

const MAX_DT_SEC = 0.1;
const MAX_PHYSICS_SUBSTEP = 1 / 120;
const DEG_TO_RAD = Math.PI / 180;

/**
 * Exact second-order spring-damper oscillator:
 *   x'' + 2 * zeta * omega * x' + omega^2 * (x - target) = 0
 * Default damping ratio zeta = 0.65 (underdamped anime spring rebound).
 */
export class SpringDamper1D {
  constructor({ zeta = SPRING_DEFAULT_ZETA, omega = 14, initial = 0, limit = Infinity } = {}) {
    this.zeta = zeta;
    this.omega = omega;
    this.position = initial;
    this.velocity = 0;
    this.target = initial;
    this.limit = limit;
  }

  impulse(deltaVelocity) {
    if (!Number.isFinite(deltaVelocity)) return;
    this.velocity += deltaVelocity;
  }

  step(dt) {
    if (!Number.isFinite(dt) || dt <= 0) return this.position;
    let remaining = Math.min(dt, MAX_DT_SEC);
    const w2 = this.omega * this.omega;
    const c = 2 * this.zeta * this.omega;

    while (remaining > 0) {
      const h = Math.min(remaining, MAX_PHYSICS_SUBSTEP);
      const disp = this.position - this.target;
      const accel = -w2 * disp - c * this.velocity;
      this.velocity += accel * h;
      this.position += this.velocity * h;
      if (Number.isFinite(this.limit)) {
        if (this.position > this.limit) {
          this.position = this.limit;
          if (this.velocity > 0) this.velocity *= -0.25;
        } else if (this.position < -this.limit) {
          this.position = -this.limit;
          if (this.velocity < 0) this.velocity *= -0.25;
        }
      }
      remaining -= h;
    }
    return this.position;
  }

  reset(value = 0) {
    this.position = value;
    this.velocity = 0;
    this.target = value;
  }

  isSettled(eps = 1e-3) {
    return Math.abs(this.position - this.target) < eps && Math.abs(this.velocity) < eps;
  }
}

/**
 * Parses a Spine 4.2 `.atlas` text file into pages and UV regions.
 * Enforces zero external URLs on page filenames.
 *
 * @param {string} atlasText
 */
export function parseSpineAtlas(atlasText) {
  if (typeof atlasText !== 'string') {
    throw new TypeError('Spine atlas text must be a string');
  }
  const lines = atlasText.split(/\r?\n/);
  const pages = [];
  const regions = new Map();

  let currentPage = null;
  let currentRegion = null;

  for (const rawLine of lines) {
    const trimmed = rawLine.trim();
    if (!trimmed) {
      currentPage = null;
      currentRegion = null;
      continue;
    }

    const colonIdx = trimmed.indexOf(':');
    if (currentPage === null) {
      assertLocalUrl(trimmed, 'spine atlas page');
      currentPage = {
        name: trimmed,
        width: 1024,
        height: 1024,
        format: 'RGBA8888',
        filter: ['Linear', 'Linear'],
        pma: true,
      };
      pages.push(currentPage);
      currentRegion = null;
      continue;
    }

    if (colonIdx === -1) {
      // New region name
      currentRegion = {
        name: trimmed,
        page: currentPage.name,
        x: 0,
        y: 0,
        width: 0,
        height: 0,
        offsetX: 0,
        offsetY: 0,
        origWidth: 0,
        origHeight: 0,
        rotate: false,
        u0: 0,
        v0: 0,
        u1: 1,
        v1: 1,
      };
      regions.set(trimmed, currentRegion);
      continue;
    }

    const key = trimmed.slice(0, colonIdx).trim();
    const val = trimmed.slice(colonIdx + 1).trim();

    if (currentRegion === null) {
      if (key === 'size') {
        const [w, h] = val.split(',').map((n) => Number(n.trim()));
        if (w > 0 && h > 0) {
          currentPage.width = w;
          currentPage.height = h;
        }
      } else if (key === 'format') {
        currentPage.format = val;
      } else if (key === 'filter') {
        currentPage.filter = val.split(',').map((s) => s.trim());
      } else if (key === 'pma') {
        currentPage.pma = val.toLowerCase() === 'true';
      }
    } else {
      if (key === 'bounds') {
        const [x, y, w, h] = val.split(',').map((n) => Number(n.trim()));
        currentRegion.x = x;
        currentRegion.y = y;
        currentRegion.width = w;
        currentRegion.height = h;
        currentRegion.origWidth = currentRegion.origWidth || w;
        currentRegion.origHeight = currentRegion.origHeight || h;
        currentRegion.u0 = x / currentPage.width;
        currentRegion.v0 = y / currentPage.height;
        currentRegion.u1 = (x + w) / currentPage.width;
        currentRegion.v1 = (y + h) / currentPage.height;
      } else if (key === 'offsets') {
        const [ox, oy, ow, oh] = val.split(',').map((n) => Number(n.trim()));
        currentRegion.offsetX = ox;
        currentRegion.offsetY = oy;
        currentRegion.origWidth = ow;
        currentRegion.origHeight = oh;
      } else if (key === 'rotate') {
        currentRegion.rotate = val === 'true' || val === '90';
      }
    }
  }

  return { pages, regions };
}

/**
 * Default Spine 4.2 skeleton matching CGS `@cgs` mascot contract (Spec §2 & §3).
 */
export function createDefaultMascotSkeleton() {
  return {
    skeleton: {
      spine: '4.2.00',
      width: 1024,
      height: 1024,
      x: -512,
      y: 0,
    },
    bones: [
      { name: 'root', x: 0, y: 0, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'torso', parent: 'root', x: 0, y: 260, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'hem', parent: 'torso', x: 0, y: -120, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'cat_tail', parent: 'torso', x: 95, y: -70, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'head', parent: 'torso', x: 0, y: 240, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'eye_l', parent: 'head', x: -54, y: 18, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'eye_r', parent: 'head', x: 54, y: 18, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'hair_back', parent: 'head', x: 0, y: 40, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'hair_front', parent: 'head', x: 0, y: 88, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'side_ponytail', parent: 'head', x: -110, y: 20, rotation: 0, scaleX: 1, scaleY: 1 },
      { name: 'ahoge', parent: 'head', x: 10, y: 145, rotation: 0, scaleX: 1, scaleY: 1 },
    ],
    slots: [
      { name: 'hair_back_slot', bone: 'hair_back', attachment: 'hair_back' },
      { name: 'cat_tail_slot', bone: 'cat_tail', attachment: 'cat_tail' },
      { name: 'torso_slot', bone: 'torso', attachment: 'torso' },
      { name: 'hem_slot', bone: 'hem', attachment: 'hem' },
      { name: 'head_slot', bone: 'head', attachment: 'head_base' },
      { name: 'blush_slot', bone: 'head', attachment: null },
      { name: 'eye_slot', bone: 'head', attachment: 'eye_default' },
      { name: 'mouth_slot', bone: 'head', attachment: 'mouth_default' },
      { name: 'hair_front_slot', bone: 'hair_front', attachment: 'hair_front' },
      { name: 'side_ponytail_slot', bone: 'side_ponytail', attachment: 'side_ponytail' },
      { name: 'ahoge_slot', bone: 'ahoge', attachment: 'ahoge' },
    ],
    ik: [
      { name: 'gaze_head_ik', bones: ['head'], target: 'gaze', mix: 1 },
      { name: 'gaze_eye_l_ik', bones: ['eye_l'], target: 'gaze', mix: 1 },
      { name: 'gaze_eye_r_ik', bones: ['eye_r'], target: 'gaze', mix: 1 },
    ],
    physics: [
      { name: 'hair_front_phys', bone: 'hair_front', zeta: SPRING_DEFAULT_ZETA, omega: 15, limit: 22 },
      { name: 'side_ponytail_phys', bone: 'side_ponytail', zeta: SPRING_DEFAULT_ZETA, omega: 11, limit: 28 },
      { name: 'ahoge_phys', bone: 'ahoge', zeta: SPRING_DEFAULT_ZETA, omega: 18, limit: 35 },
      { name: 'cat_tail_phys', bone: 'cat_tail', zeta: SPRING_DEFAULT_ZETA, omega: 9, limit: 30 },
      { name: 'hem_phys', bone: 'hem', zeta: SPRING_DEFAULT_ZETA, omega: 13, limit: 16 },
    ],
    skins: [
      {
        name: 'default',
        attachments: {
          hair_back_slot: { hair_back: { width: 360, height: 420, x: 0, y: -40 } },
          cat_tail_slot: { cat_tail: { width: 140, height: 220, x: 40, y: 10 } },
          torso_slot: { torso: { width: 320, height: 340, x: 0, y: 0 } },
          hem_slot: { hem: { width: 340, height: 120, x: 0, y: -10 } },
          head_slot: { head_base: { width: 280, height: 280, x: 0, y: 10 } },
          blush_slot: {
            blush_soft: { width: 170, height: 48, x: 0, y: -12, alpha: 0.72 },
            blush_full: { width: 190, height: 56, x: 0, y: -12, alpha: 0.95 },
          },
          eye_slot: {
            eye_default: { width: 180, height: 64, x: 0, y: 18 },
            eye_happy: { width: 180, height: 64, x: 0, y: 18 },
            eye_sharp: { width: 180, height: 64, x: 0, y: 18 },
            eye_wink: { width: 180, height: 64, x: 0, y: 18 },
            eye_blink: { width: 180, height: 64, x: 0, y: 18 },
            eye_soft: { width: 180, height: 64, x: 0, y: 18 },
          },
          mouth_slot: {
            mouth_default: { width: 72, height: 36, x: 0, y: -46 },
            mouth_smile: { width: 78, height: 40, x: 0, y: -46 },
            mouth_open: { width: 76, height: 48, x: 0, y: -46 },
            mouth_smirk: { width: 74, height: 36, x: 0, y: -46 },
            mouth_cat: { width: 80, height: 38, x: 0, y: -46 },
          },
          hair_front_slot: { hair_front: { width: 300, height: 210, x: 0, y: 20 } },
          side_ponytail_slot: { side_ponytail: { width: 150, height: 290, x: -20, y: -80 } },
          ahoge_slot: { ahoge: { width: 96, height: 110, x: 8, y: 40 } },
        },
      },
    ],
  };
}

function clamp(v, min, max) {
  return v < min ? min : v > max ? max : v;
}

/**
 * Spine 4.2 skeleton simulation runtime with zero-residue slot swapping,
 * gaze-follow IK, and spring-damper headpat physics (zeta = 0.65).
 */
export class Spine42Runtime {
  constructor(skeletonData = null, atlas = null, options = {}) {
    const data = skeletonData || createDefaultMascotSkeleton();
    this.skeletonMeta = Object.freeze({
      spine: (data.skeleton && data.skeleton.spine) || '4.2.00',
      width: (data.skeleton && data.skeleton.width) || 1024,
      height: (data.skeleton && data.skeleton.height) || 1024,
    });
    this.atlas = atlas;
    this.onSecretCombo = typeof options.onSecretCombo === 'function' ? options.onSecretCombo : null;
    this.reducedMotion = Boolean(options.reducedMotion);

    // Build bones in topological order
    this.bones = [];
    this.boneMap = new Map();
    for (const def of data.bones || []) {
      const parent = def.parent ? this.boneMap.get(def.parent) || null : null;
      const bone = {
        name: def.name,
        parent,
        setupX: def.x || 0,
        setupY: def.y || 0,
        setupRotation: def.rotation || 0,
        setupScaleX: def.scaleX ?? 1,
        setupScaleY: def.scaleY ?? 1,
        x: def.x || 0,
        y: def.y || 0,
        rotation: def.rotation || 0,
        scaleX: def.scaleX ?? 1,
        scaleY: def.scaleY ?? 1,
        // World affine transform (a, b, c, d, worldX, worldY)
        a: 1,
        b: 0,
        c: 0,
        d: 1,
        worldX: 0,
        worldY: 0,
      };
      this.bones.push(bone);
      this.boneMap.set(bone.name, bone);
    }

    // Build skins lookup (slotName -> Map<attachmentName, attachmentSpec>)
    this.skinAttachments = new Map();
    const skins = Array.isArray(data.skins)
      ? data.skins
      : Object.entries(data.skins || {}).map(([name, attachments]) => ({ name, attachments }));

    for (const skin of skins) {
      const slotMap = skin.attachments || {};
      for (const [slotName, attObj] of Object.entries(slotMap)) {
        if (!this.skinAttachments.has(slotName)) {
          this.skinAttachments.set(slotName, new Map());
        }
        const attMap = this.skinAttachments.get(slotName);
        for (const [attName, attSpec] of Object.entries(attObj || {})) {
          const region = this.atlas && this.atlas.regions ? this.atlas.regions.get(attName) : null;
          attMap.set(
            attName,
            Object.freeze({
              name: attName,
              slot: slotName,
              x: attSpec.x || 0,
              y: attSpec.y || 0,
              width: (region && region.width) || attSpec.width || 64,
              height: (region && region.height) || attSpec.height || 64,
              alpha: attSpec.alpha ?? 1,
              u0: region ? region.u0 : 0,
              v0: region ? region.v0 : 0,
              u1: region ? region.u1 : 1,
              v1: region ? region.v1 : 1,
              page: region ? region.page : null,
            })
          );
        }
      }
    }

    // Build slots (each slot owns strictly 0 or 1 active attachment)
    this.slots = [];
    this.slotMap = new Map();
    for (const def of data.slots || []) {
      const bone = this.boneMap.get(def.bone) || this.bones[0] || null;
      const slot = {
        name: def.name,
        bone,
        defaultAttachment: def.attachment ?? null,
        attachment: null,
        revision: 0,
      };
      this.slots.push(slot);
      this.slotMap.set(slot.name, slot);
      if (def.attachment) {
        this.setSlotAttachment(slot.name, def.attachment);
      }
    }

    // Gaze IK state
    this.gazeTarget = { nx: 0, ny: 0 };
    this.gazeCurrent = { nx: 0, ny: 0 };

    // Spring-damper physics (zeta = 0.65)
    this.springs = new Map();
    this.springs.set(
      'head_squash',
      new SpringDamper1D({ zeta: SPRING_DEFAULT_ZETA, omega: 16, limit: 0.18 })
    );
    this.springs.set(
      'head_sway',
      new SpringDamper1D({ zeta: SPRING_DEFAULT_ZETA, omega: 14, limit: 15 })
    );
    for (const phys of data.physics || []) {
      this.springs.set(
        phys.bone,
        new SpringDamper1D({
          zeta: phys.zeta ?? SPRING_DEFAULT_ZETA,
          omega: phys.omega ?? 14,
          limit: phys.limit ?? 25,
        })
      );
    }

    // Headpat combo & expression restore state
    this._patTimestamps = [];
    this._headpatTimer = 0;
    this._savedBaselineExpression = null;
    this._breathPhase = 0;
    this._drawListCache = null;

    this.updateWorldTransform();
  }

  /**
   * Atomically replaces or clears a slot's active attachment.
   * Guarantees ZERO residue: old attachment reference, UV, alpha, and draw cache
   * are completely discarded before the new attachment is bound.
   *
   * @param {string} slotName
   * @param {string|null} attachmentName
   */
  setSlotAttachment(slotName, attachmentName) {
    const slot = this.slotMap.get(slotName);
    if (!slot) {
      throw new RangeError(`Unknown Spine slot: "${slotName}"`);
    }

    if (attachmentName === null || attachmentName === undefined) {
      slot.attachment = null;
      slot.revision += 1;
      this._drawListCache = null;
      return null;
    }

    const slotSkin = this.skinAttachments.get(slotName);
    const nextAttachment = slotSkin ? slotSkin.get(attachmentName) : null;
    if (!nextAttachment) {
      throw new RangeError(
        `Unknown attachment "${attachmentName}" for Spine slot "${slotName}"`
      );
    }

    // Bind immutable attachment descriptor; previous reference is completely dropped
    slot.attachment = nextAttachment;
    slot.revision += 1;
    this._drawListCache = null;
    return nextAttachment;
  }

  /**
   * Convenience helper for BA slot swapping across eye/mouth/blush slots.
   * Passing `undefined` leaves a slot untouched; passing `null` clears it.
   */
  setExpression({ eye, mouth, blush } = {}) {
    if (eye !== undefined) this.setSlotAttachment('eye_slot', eye);
    if (mouth !== undefined) this.setSlotAttachment('mouth_slot', mouth);
    if (blush !== undefined) this.setSlotAttachment('blush_slot', blush);
  }

  getSlotState(slotName) {
    const slot = this.slotMap.get(slotName);
    if (!slot) {
      throw new RangeError(`Unknown Spine slot: "${slotName}"`);
    }
    return {
      slot: slot.name,
      attachment: slot.attachment ? slot.attachment.name : null,
      revision: slot.revision,
    };
  }

  /**
   * Returns a plain map of `{ [slotName]: attachmentName | null }` for every slot.
   */
  getActiveSlots() {
    const out = {};
    for (const slot of this.slots) {
      out[slot.name] = slot.attachment ? slot.attachment.name : null;
    }
    return out;
  }

  /**
   * Returns strictly active attachment names in draw order (at most one per slot).
   */
  getActiveAttachments() {
    const active = [];
    for (const slot of this.slots) {
      if (slot.attachment !== null) {
        active.push({
          slot: slot.name,
          attachment: slot.attachment.name,
        });
      }
    }
    return active;
  }

  /**
   * Sets normalized gaze target `(nx, ny)` in `[-1, 1]`.
   */
  setGaze(nx, ny) {
    const safeX = Number.isFinite(nx) ? clamp(nx, -1, 1) : 0;
    const safeY = Number.isFinite(ny) ? clamp(ny, -1, 1) : 0;
    this.gazeTarget.nx = safeX;
    this.gazeTarget.ny = safeY;
  }

  /**
   * Triggers headpat interaction:
   * - Applies spring-damper impulses (zeta = 0.65)
   * - Swaps slots to happy smile + full blush (auto-restored after cooldown)
   * - Tracks 1.8s rolling window; >=5 pats fires `SECRET_HEADPAT_COMBO`
   */
  triggerHeadpat(nx = 0, ny = 0, nowMs = Date.now()) {
    const safeX = Number.isFinite(nx) ? clamp(nx, -1, 1) : 0;
    const safeY = Number.isFinite(ny) ? clamp(ny, -1, 1) : 0;
    const lateral = Math.abs(safeX) < 0.05 ? 0.65 : safeX;

    // Inject spring-damper impulses
    if (!this.reducedMotion) {
      this.springs.get('head_squash')?.impulse(1.65 + Math.abs(safeY) * 0.25);
      this.springs.get('head_sway')?.impulse(lateral * 95);
      this.springs.get('hair_front')?.impulse(lateral * 135);
      this.springs.get('side_ponytail')?.impulse(lateral * 170);
      this.springs.get('ahoge')?.impulse(lateral * 240);
      this.springs.get('cat_tail')?.impulse(-lateral * 145);
      this.springs.get('hem')?.impulse(lateral * 70);
    }

    // Save baseline expression before first override so rapid pats restore cleanly
    if (this._savedBaselineExpression === null) {
      this._savedBaselineExpression = {
        eye: this.slotMap.get('eye_slot')?.attachment?.name ?? null,
        mouth: this.slotMap.get('mouth_slot')?.attachment?.name ?? null,
        blush: this.slotMap.get('blush_slot')?.attachment?.name ?? null,
      };
    }

    if (this.slotMap.has('eye_slot')) this.setSlotAttachment('eye_slot', 'eye_happy');
    if (this.slotMap.has('mouth_slot')) this.setSlotAttachment('mouth_slot', 'mouth_smile');
    if (this.slotMap.has('blush_slot')) this.setSlotAttachment('blush_slot', 'blush_full');
    this._headpatTimer = HEADPAT_EXPRESSION_HOLD_SEC;

    // 1.8s rolling window for SECRET_HEADPAT_COMBO
    const cutoff = nowMs - HEADPAT_COMBO_WINDOW_MS;
    this._patTimestamps = this._patTimestamps.filter((t) => t >= cutoff);
    this._patTimestamps.push(nowMs);

    let comboTriggered = false;
    if (this._patTimestamps.length >= HEADPAT_COMBO_THRESHOLD) {
      comboTriggered = true;
      this._patTimestamps = [];
      if (this.onSecretCombo) {
        this.onSecretCombo({ eventId: 'SECRET_HEADPAT_COMBO', timestamp: nowMs });
      }
    }

    return {
      comboTriggered,
      patCountInWindow: comboTriggered ? HEADPAT_COMBO_THRESHOLD : this._patTimestamps.length,
    };
  }

  /**
   * Advances breathing, gaze-follow IK, spring-damper physics, and timed expression restore.
   *
   * @param {number} dt seconds since previous frame
   */
  update(dt) {
    if (!Number.isFinite(dt) || dt <= 0) return;
    const clampedDt = Math.min(dt, MAX_DT_SEC);

    // Timed headpat expression auto-restore (zero residue)
    if (this._headpatTimer > 0) {
      this._headpatTimer -= clampedDt;
      if (this._headpatTimer <= 0 && this._savedBaselineExpression !== null) {
        const baseline = this._savedBaselineExpression;
        this._savedBaselineExpression = null;
        this._headpatTimer = 0;
        if (this.slotMap.has('eye_slot')) this.setSlotAttachment('eye_slot', baseline.eye);
        if (this.slotMap.has('mouth_slot')) this.setSlotAttachment('mouth_slot', baseline.mouth);
        if (this.slotMap.has('blush_slot')) this.setSlotAttachment('blush_slot', baseline.blush);
      }
    }

    // Gaze-follow exponential smoothing (dt-independent)
    const gazeSmooth = this.reducedMotion ? 1 : 1 - Math.exp(-12 * clampedDt);
    this.gazeCurrent.nx += (this.gazeTarget.nx - this.gazeCurrent.nx) * gazeSmooth;
    this.gazeCurrent.ny += (this.gazeTarget.ny - this.gazeCurrent.ny) * gazeSmooth;

    // 2.5D breathing
    const breathAmp = this.reducedMotion ? 0 : 1;
    this._breathPhase += clampedDt * 1.9;
    const breathSin = Math.sin(this._breathPhase) * breathAmp;

    // Step all zeta=0.65 spring-damper chains
    for (const spring of this.springs.values()) {
      spring.step(clampedDt);
    }

    // Reset local poses to setup before applying IK + physics
    for (const bone of this.bones) {
      bone.x = bone.setupX;
      bone.y = bone.setupY;
      bone.rotation = bone.setupRotation;
      bone.scaleX = bone.setupScaleX;
      bone.scaleY = bone.setupScaleY;
    }

    // Apply breathing to torso
    const torso = this.boneMap.get('torso');
    if (torso) {
      torso.y += breathSin * 4.5;
      torso.scaleY *= 1 + breathSin * 0.012;
    }

    // Apply gaze IK + headpat squash/sway to head & pupils
    const head = this.boneMap.get('head');
    const squash = this.springs.get('head_squash')?.position || 0;
    const sway = this.springs.get('head_sway')?.position || 0;
    if (head) {
      head.x += this.gazeCurrent.nx * 14;
      head.y += this.gazeCurrent.ny * 8 - squash * 38;
      head.rotation += this.gazeCurrent.nx * 8 + sway;
      head.scaleX *= 1 + squash * 0.35;
      head.scaleY *= 1 - squash * 0.45;
    }

    const eyeL = this.boneMap.get('eye_l');
    const eyeR = this.boneMap.get('eye_r');
    if (eyeL) {
      eyeL.x += this.gazeCurrent.nx * 10;
      eyeL.y += this.gazeCurrent.ny * 6;
    }
    if (eyeR) {
      eyeR.x += this.gazeCurrent.nx * 10;
      eyeR.y += this.gazeCurrent.ny * 6;
    }

    // Apply spring-damper secondary motion to hair / tail / hem
    const secondary = [
      ['hair_front', 1.0, 0.35],
      ['side_ponytail', 1.0, 0.5],
      ['ahoge', 1.0, 0.8],
      ['cat_tail', 1.0, 0.6],
      ['hem', 0.6, 0.2],
    ];
    for (const [boneName, rotGain, gazeGain] of secondary) {
      const bone = this.boneMap.get(boneName);
      const spring = this.springs.get(boneName);
      if (bone && spring) {
        bone.rotation += spring.position * rotGain + this.gazeCurrent.nx * 3.5 * gazeGain;
      }
    }

    this.updateWorldTransform();
    this._drawListCache = null;
  }

  /**
   * Computes hierarchical 2D affine world transforms for all Spine bones.
   */
  updateWorldTransform() {
    for (const bone of this.bones) {
      const rad = bone.rotation * DEG_TO_RAD;
      const cos = Math.cos(rad);
      const sin = Math.sin(rad);
      const la = cos * bone.scaleX;
      const lb = -sin * bone.scaleY;
      const lc = sin * bone.scaleX;
      const ld = cos * bone.scaleY;

      if (!bone.parent) {
        bone.a = la;
        bone.b = lb;
        bone.c = lc;
        bone.d = ld;
        bone.worldX = bone.x;
        bone.worldY = bone.y;
      } else {
        const p = bone.parent;
        bone.worldX = p.a * bone.x + p.b * bone.y + p.worldX;
        bone.worldY = p.c * bone.x + p.d * bone.y + p.worldY;
        bone.a = p.a * la + p.b * lc;
        bone.b = p.a * lb + p.b * ld;
        bone.c = p.c * la + p.d * lc;
        bone.d = p.c * lb + p.d * ld;
      }
    }
  }

  /**
   * Builds the current renderable draw list strictly from active slot attachments.
   * Each slot contributes 0 or 1 quad; detached slots are excluded completely.
   */
  getDrawList() {
    if (this._drawListCache) return this._drawListCache;
    const list = [];
    for (const slot of this.slots) {
      const att = slot.attachment;
      if (!att) continue;
      const bone = slot.bone;
      const wx = bone ? bone.worldX + bone.a * att.x + bone.b * att.y : att.x;
      const wy = bone ? bone.worldY + bone.c * att.x + bone.d * att.y : att.y;
      list.push({
        slot: slot.name,
        attachment: att.name,
        worldX: wx,
        worldY: wy,
        width: att.width,
        height: att.height,
        alpha: att.alpha,
        u0: att.u0,
        v0: att.v0,
        u1: att.u1,
        v1: att.v1,
        page: att.page,
        matrix: bone ? [bone.a, bone.b, bone.c, bone.d] : [1, 0, 0, 1],
      });
    }
    this._drawListCache = list;
    return list;
  }

  getBoneWorldTransform(boneName) {
    const bone = this.boneMap.get(boneName);
    if (!bone) throw new RangeError(`Unknown Spine bone: "${boneName}"`);
    return {
      name: bone.name,
      worldX: bone.worldX,
      worldY: bone.worldY,
      rotation: bone.rotation,
      scaleX: bone.scaleX,
      scaleY: bone.scaleY,
    };
  }
}
