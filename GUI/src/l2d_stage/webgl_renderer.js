/**
 * PixiJS v8-compatible offline WebGL2 renderer for CGS L2D stage:
 * - Strict transparent pipeline invariants (Spec red line 4):
 *     premultipliedAlpha: true, backgroundAlpha: 0, clearBeforeRender: true
 * - Single-pass GLSL Rim Bloom shader (zero extra FBO passes)
 * - <= 25 warm floating dust particles (auto-paused in degraded/reducedMotion mode)
 */

export const MAX_DUST_PARTICLES = 25;

export const DEFAULT_RENDERER_OPTIONS = Object.freeze({
  preference: 'webgl',
  backgroundAlpha: 0,
  premultipliedAlpha: true,
  clearBeforeRender: true,
  alpha: true,
  antialias: true,
  preserveDrawingBuffer: false,
  rimBloomIntensity: 0.38,
  rimColor: [1.0, 0.86, 0.56],
  dustCount: 20,
});

/**
 * Validates and builds PixiJS v8-shaped renderer options while enforcing
 * Spec red line 4 transparent pipeline invariants.
 */
export function createRendererOptions(overrides = {}) {
  const opts = { ...DEFAULT_RENDERER_OPTIONS, ...overrides };
  if (opts.premultipliedAlpha !== true) {
    throw new Error('Transparent pipeline violation: premultipliedAlpha must be true');
  }
  if (opts.backgroundAlpha !== 0) {
    throw new Error('Transparent pipeline violation: backgroundAlpha must be 0');
  }
  if (opts.clearBeforeRender !== true) {
    throw new Error('Transparent pipeline violation: clearBeforeRender must be true');
  }
  opts.dustCount = Math.max(0, Math.min(MAX_DUST_PARTICLES, Math.floor(opts.dustCount)));
  return Object.freeze(opts);
}

// Single-pass Spine quad + hair/silhouette Rim Bloom (premultiplied alpha)
export const SPINE_RIM_BLOOM_VERT = `#version 300 es
precision highp float;
layout(location = 0) in vec2 aPos;
layout(location = 1) in vec2 aUv;
uniform vec2 uResolution;
out vec2 vUv;
void main() {
  vec2 clip = (aPos / max(uResolution, vec2(1.0))) * 2.0 - 1.0;
  gl_Position = vec4(clip.x, clip.y, 0.0, 1.0);
  vUv = aUv;
}`;

export const SPINE_RIM_BLOOM_FRAG = `#version 300 es
precision highp float;
in vec2 vUv;
uniform sampler2D uTexture;
uniform vec2 uTexelSize;
uniform float uBloomRadius;
uniform float uRimIntensity;
uniform vec3 uRimColor;
uniform float uAlpha;
out vec4 outColor;
void main() {
  vec4 base = texture(uTexture, vUv) * uAlpha;
  float rim = 0.0;
  if (uRimIntensity > 0.001) {
    vec2 r = uTexelSize * uBloomRadius;
    float aUp = texture(uTexture, vUv + vec2(0.0, r.y)).a;
    float aDn = texture(uTexture, vUv - vec2(0.0, r.y)).a;
    float aLt = texture(uTexture, vUv - vec2(r.x, 0.0)).a;
    float aRt = texture(uTexture, vUv + vec2(r.x, 0.0)).a;
    float neighborMin = min(min(aUp, aDn), min(aLt, aRt));
    rim = clamp(base.a - neighborMin, 0.0, 1.0) * uRimIntensity;
  }
  vec3 premulRgb = base.rgb + uRimColor * rim * base.a;
  outColor = vec4(premulRgb, base.a);
}`;

// Warm floating dust motes shader (<= 25 point sprites, premultiplied alpha)
export const DUST_PARTICLE_VERT = `#version 300 es
precision highp float;
layout(location = 0) in vec4 aParticle; // x, y, size, alpha
uniform vec2 uResolution;
out float vAlpha;
void main() {
  vec2 clip = (aParticle.xy / max(uResolution, vec2(1.0))) * 2.0 - 1.0;
  gl_Position = vec4(clip, 0.0, 1.0);
  gl_PointSize = aParticle.z;
  vAlpha = aParticle.w;
}`;

export const DUST_PARTICLE_FRAG = `#version 300 es
precision highp float;
in float vAlpha;
uniform vec3 uDustColor;
out vec4 outColor;
void main() {
  vec2 d = gl_PointCoord - vec2(0.5);
  float dist = length(d);
  float glow = smoothstep(0.5, 0.05, dist);
  float a = glow * glow * vAlpha;
  outColor = vec4(uDustColor * a, a);
}`;

function createSeededRng(seed = 0xc95a2026) {
  let s = seed >>> 0;
  return () => {
    s = (s + 0x6d2b79f5) >>> 0;
    let t = Math.imul(s ^ (s >>> 15), 1 | s);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/**
 * Deterministic warm dust mote system hard-capped at MAX_DUST_PARTICLES (25).
 */
export class DustParticleSystem {
  constructor(count = 20, seed = 0xc95a2026) {
    const clamped = Math.max(0, Math.min(MAX_DUST_PARTICLES, Math.floor(count)));
    const rand = createSeededRng(seed);
    this.particles = [];
    for (let i = 0; i < clamped; i++) {
      this.particles.push({
        x: rand(),
        y: rand(),
        vx: (rand() - 0.5) * 0.014,
        vy: 0.008 + rand() * 0.016,
        size: 3.0 + rand() * 5.0,
        phase: rand() * Math.PI * 2,
        twinkleSpeed: 0.8 + rand() * 1.4,
        baseAlpha: 0.18 + rand() * 0.34,
        alpha: 0.25,
      });
    }
  }

  get count() {
    return this.particles.length;
  }

  update(dt) {
    if (!Number.isFinite(dt) || dt <= 0) return;
    const h = Math.min(dt, 0.1);
    for (const p of this.particles) {
      p.phase += h * p.twinkleSpeed;
      p.x += (p.vx + Math.sin(p.phase) * 0.006) * h;
      p.y += p.vy * h;
      if (p.y > 1.05) p.y = -0.05;
      if (p.x > 1.05) p.x = -0.05;
      if (p.x < -0.05) p.x = 1.05;
      p.alpha = p.baseAlpha * (0.6 + 0.4 * Math.sin(p.phase));
    }
  }

  packVertexData(width, height, outBuffer = null) {
    const buf = outBuffer || new Float32Array(this.particles.length * 4);
    for (let i = 0; i < this.particles.length; i++) {
      const p = this.particles[i];
      const o = i * 4;
      buf[o] = p.x * width;
      buf[o + 1] = p.y * height;
      buf[o + 2] = p.size;
      buf[o + 3] = p.alpha;
    }
    return buf;
  }
}

function compileShader(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (typeof gl.getShaderParameter === 'function' && !gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const log = typeof gl.getShaderInfoLog === 'function' ? gl.getShaderInfoLog(shader) : 'unknown';
    gl.deleteShader(shader);
    throw new Error(`WebGL shader compile failed: ${log}`);
  }
  return shader;
}

function createProgram(gl, vertSrc, fragSrc) {
  const vs = compileShader(gl, gl.VERTEX_SHADER, vertSrc);
  const fs = compileShader(gl, gl.FRAGMENT_SHADER, fragSrc);
  const prog = gl.createProgram();
  gl.attachShader(prog, vs);
  gl.attachShader(prog, fs);
  gl.linkProgram(prog);
  if (typeof gl.getProgramParameter === 'function' && !gl.getProgramParameter(prog, gl.LINK_STATUS)) {
    const log = typeof gl.getProgramInfoLog === 'function' ? gl.getProgramInfoLog(prog) : 'unknown';
    gl.deleteProgram(prog);
    throw new Error(`WebGL program link failed: ${log}`);
  }
  gl.deleteShader(vs);
  gl.deleteShader(fs);
  return prog;
}

/**
 * Lightweight PixiJS v8-compatible WebGL2 stage renderer.
 * Works with real browser WebGL2 contexts and injectable mock/headless GL sinks.
 */
export class StageWebGLRenderer {
  constructor(options = {}) {
    this.options = createRendererOptions(options);
    this.dust = new DustParticleSystem(this.options.dustCount);
    this.canvas = null;
    this.gl = null;
    this.contextAttributes = null;
    this._spineProgram = null;
    this._dustProgram = null;
    this._quadBuffer = null;
    this._dustBuffer = null;
    this._fallbackTexture = null;
    this._pageTextures = new Map();
    this._destroyed = false;

    this.stats = {
      framesRendered: 0,
      lastClearCalled: false,
      lastBloomActive: false,
      lastParticleCount: 0,
      lastDrawAttachments: [],
      fboCount: 0, // Single-pass rim bloom => zero extra render targets
    };
  }

  /**
   * Initializes WebGL2 context with strict transparent premultiplied-alpha settings.
   */
  init(canvas, injectedGl = null) {
    this.canvas = canvas || null;
    const contextAttrs = Object.freeze({
      alpha: true,
      premultipliedAlpha: this.options.premultipliedAlpha,
      antialias: this.options.antialias,
      preserveDrawingBuffer: this.options.preserveDrawingBuffer,
      depth: false,
      stencil: false,
    });
    this.contextAttributes = contextAttrs;

    let gl = injectedGl;
    if (!gl && canvas && typeof canvas.getContext === 'function') {
      gl = canvas.getContext('webgl2', contextAttrs) || canvas.getContext('webgl', contextAttrs);
    }
    this.gl = gl || null;

    if (this.gl && typeof this.gl.enable === 'function') {
      this.gl.enable(this.gl.BLEND);
      // Premultiplied alpha blending (Spec red line 4)
      this.gl.blendFunc(this.gl.ONE, this.gl.ONE_MINUS_SRC_ALPHA);
      this._initGpuResources(this.gl);
    }
    return this;
  }

  _initGpuResources(gl) {
    if (typeof gl.createShader !== 'function' || typeof gl.createProgram !== 'function') {
      return;
    }
    this._spineProgram = createProgram(gl, SPINE_RIM_BLOOM_VERT, SPINE_RIM_BLOOM_FRAG);
    this._dustProgram = createProgram(gl, DUST_PARTICLE_VERT, DUST_PARTICLE_FRAG);
    if (typeof gl.createBuffer === 'function') {
      this._quadBuffer = gl.createBuffer();
      this._dustBuffer = gl.createBuffer();
    }
    if (typeof gl.createTexture === 'function') {
      const tex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      if (typeof gl.texImage2D === 'function') {
        gl.texImage2D(
          gl.TEXTURE_2D,
          0,
          gl.RGBA,
          1,
          1,
          0,
          gl.RGBA,
          gl.UNSIGNED_BYTE,
          new Uint8Array([0, 0, 0, 0])
        );
      }
      if (typeof gl.texParameteri === 'function') {
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      }
      this._fallbackTexture = tex;
    }
  }

  /**
   * Uploads an offline atlas texture page to WebGL2 with premultiplied alpha.
   */
  uploadTexture(pageName, imageSource, { alreadyPremultiplied = true } = {}) {
    const gl = this.gl;
    if (!gl || typeof gl.createTexture !== 'function') return null;
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    if (typeof gl.pixelStorei === 'function' && gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL !== undefined) {
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, !alreadyPremultiplied);
    }
    if (typeof gl.texParameteri === 'function') {
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    }
    if (typeof gl.texImage2D === 'function' && imageSource) {
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, imageSource);
    }
    this._pageTextures.set(pageName, tex);
    return tex;
  }

  /**
   * Renders one frame of Spine quads (with single-pass rim bloom) + <=25 dust particles.
   */
  renderFrame({ drawList = [], dt = 0, degradedMode = false, reducedMotion = false, width = 640, height = 640 } = {}) {
    if (this._destroyed) return;

    const w = (this.canvas && this.canvas.width) || width;
    const h = (this.canvas && this.canvas.height) || height;
    const fxEnabled = !degradedMode && !reducedMotion;

    if (fxEnabled) {
      this.dust.update(dt);
    }

    let cleared = false;
    if (this.options.clearBeforeRender) {
      if (this.gl && typeof this.gl.clearColor === 'function' && typeof this.gl.clear === 'function') {
        if (typeof this.gl.viewport === 'function') {
          this.gl.viewport(0, 0, w, h);
        }
        this.gl.clearColor(0, 0, 0, this.options.backgroundAlpha);
        this.gl.clear(this.gl.COLOR_BUFFER_BIT);
      }
      cleared = true;
    }

    // Submit Spine slot quads with single-pass Rim Bloom shader
    const gl = this.gl;
    if (gl && this._spineProgram && typeof gl.useProgram === 'function') {
      gl.useProgram(this._spineProgram);
      this._setUniform2f(gl, this._spineProgram, 'uResolution', w, h);
      this._setUniform2f(gl, this._spineProgram, 'uTexelSize', 1 / Math.max(w, 1), 1 / Math.max(h, 1));
      this._setUniform1f(gl, this._spineProgram, 'uBloomRadius', 2.0);
      this._setUniform1f(
        gl,
        this._spineProgram,
        'uRimIntensity',
        fxEnabled ? this.options.rimBloomIntensity : 0.0
      );
      const [rc, gc, bc] = this.options.rimColor;
      this._setUniform3f(gl, this._spineProgram, 'uRimColor', rc, gc, bc);

      for (const item of drawList) {
        this._setUniform1f(gl, this._spineProgram, 'uAlpha', item.alpha);
        const tex = (item.page && this._pageTextures.get(item.page)) || this._fallbackTexture;
        if (tex && typeof gl.bindTexture === 'function') {
          if (typeof gl.activeTexture === 'function' && gl.TEXTURE0 !== undefined) {
            gl.activeTexture(gl.TEXTURE0);
          }
          gl.bindTexture(gl.TEXTURE_2D, tex);
        }
        if (this._quadBuffer && typeof gl.bindBuffer === 'function' && typeof gl.bufferData === 'function') {
          const hw = item.width * 0.5;
          const hh = item.height * 0.5;
          const [mA, mB, mC, mD] = item.matrix || [1, 0, 0, 1];
          const cx = w * 0.5 + item.worldX;
          const cy = h * 0.1 + item.worldY;
          const x0 = cx + mA * -hw + mB * -hh;
          const y0 = cy + mC * -hw + mD * -hh;
          const x1 = cx + mA * hw + mB * -hh;
          const y1 = cy + mC * hw + mD * -hh;
          const x2 = cx + mA * -hw + mB * hh;
          const y2 = cy + mC * -hw + mD * hh;
          const x3 = cx + mA * hw + mB * hh;
          const y3 = cy + mC * hw + mD * hh;
          const verts = new Float32Array([
            x0, y0, item.u0, item.v1,
            x1, y1, item.u1, item.v1,
            x2, y2, item.u0, item.v0,
            x3, y3, item.u1, item.v0,
          ]);
          gl.bindBuffer(gl.ARRAY_BUFFER, this._quadBuffer);
          gl.bufferData(gl.ARRAY_BUFFER, verts, gl.DYNAMIC_DRAW);
          if (typeof gl.enableVertexAttribArray === 'function' && typeof gl.vertexAttribPointer === 'function') {
            gl.enableVertexAttribArray(0);
            gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 16, 0);
            gl.enableVertexAttribArray(1);
            gl.vertexAttribPointer(1, 2, gl.FLOAT, false, 16, 8);
          }
          if (typeof gl.drawArrays === 'function') {
            gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
          }
        }
      }
    }

    // Render <= 25 floating warm dust particles (skipped in degraded/reducedMotion)
    const renderedParticles = fxEnabled ? this.dust.count : 0;
    if (renderedParticles > 0 && gl && this._dustProgram && typeof gl.useProgram === 'function') {
      gl.useProgram(this._dustProgram);
      this._setUniform2f(gl, this._dustProgram, 'uResolution', w, h);
      this._setUniform3f(gl, this._dustProgram, 'uDustColor', 1.0, 0.9, 0.68);
      if (this._dustBuffer && typeof gl.bindBuffer === 'function' && typeof gl.bufferData === 'function') {
        const data = this.dust.packVertexData(w, h);
        gl.bindBuffer(gl.ARRAY_BUFFER, this._dustBuffer);
        gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
        if (typeof gl.enableVertexAttribArray === 'function' && typeof gl.vertexAttribPointer === 'function') {
          gl.enableVertexAttribArray(0);
          gl.vertexAttribPointer(0, 4, gl.FLOAT, false, 16, 0);
        }
        if (typeof gl.drawArrays === 'function') {
          gl.drawArrays(gl.POINTS, 0, renderedParticles);
        }
      }
    }

    this.stats.framesRendered += 1;
    this.stats.lastClearCalled = cleared;
    this.stats.lastBloomActive = fxEnabled && this.options.rimBloomIntensity > 0;
    this.stats.lastParticleCount = renderedParticles;
    this.stats.lastDrawAttachments = drawList.map((d) => ({
      slot: d.slot,
      attachment: d.attachment,
    }));
  }

  _setUniform1f(gl, prog, name, v) {
    if (typeof gl.getUniformLocation !== 'function' || typeof gl.uniform1f !== 'function') return;
    const loc = gl.getUniformLocation(prog, name);
    if (loc !== null && loc !== undefined) gl.uniform1f(loc, v);
  }

  _setUniform2f(gl, prog, name, x, y) {
    if (typeof gl.getUniformLocation !== 'function' || typeof gl.uniform2f !== 'function') return;
    const loc = gl.getUniformLocation(prog, name);
    if (loc !== null && loc !== undefined) gl.uniform2f(loc, x, y);
  }

  _setUniform3f(gl, prog, name, x, y, z) {
    if (typeof gl.getUniformLocation !== 'function' || typeof gl.uniform3f !== 'function') return;
    const loc = gl.getUniformLocation(prog, name);
    if (loc !== null && loc !== undefined) gl.uniform3f(loc, x, y, z);
  }

  destroy() {
    if (this._destroyed) return;
    this._destroyed = true;
    const gl = this.gl;
    if (gl) {
      if (this._spineProgram && typeof gl.deleteProgram === 'function') gl.deleteProgram(this._spineProgram);
      if (this._dustProgram && typeof gl.deleteProgram === 'function') gl.deleteProgram(this._dustProgram);
      if (this._quadBuffer && typeof gl.deleteBuffer === 'function') gl.deleteBuffer(this._quadBuffer);
      if (this._dustBuffer && typeof gl.deleteBuffer === 'function') gl.deleteBuffer(this._dustBuffer);
      if (this._fallbackTexture && typeof gl.deleteTexture === 'function') gl.deleteTexture(this._fallbackTexture);
      if (typeof gl.deleteTexture === 'function') {
        for (const tex of this._pageTextures.values()) gl.deleteTexture(tex);
      }
    }
    this._pageTextures.clear();
    this._spineProgram = null;
    this._dustProgram = null;
    this._quadBuffer = null;
    this._dustBuffer = null;
    this._fallbackTexture = null;
    this.gl = null;
  }
}
