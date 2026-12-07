// SEEK's central intelligence visual. Plain Three.js, no post-processing: glow is done
// with additive sprites and fresnel shaders so it stays smooth on integrated GPUs.
import * as THREE from '/vendor/three.module.min.js';

const COLORS = {
  idle: 0x36e0ff, thinking: 0x7a8cff, acting: 0xffb347, speaking: 0x3dffc5,
  listening: 0x3dffc5, waiting: 0xffd400, error: 0xff4d6d,
};
const STATE_ENERGY = { idle: 0.12, thinking: 0.55, acting: 0.8, speaking: 0.6, listening: 0.4, waiting: 0.35, error: 0.3 };
const STATE_SPEED = { idle: 0.6, thinking: 1.6, acting: 2.4, speaking: 1.3, listening: 1.0, waiting: 0.8, error: 0.5 };

const NOISE = /* glsl */`
vec3 mod289(vec3 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 mod289(vec4 x){return x-floor(x*(1.0/289.0))*289.0;}
vec4 permute(vec4 x){return mod289(((x*34.0)+1.0)*x);}
vec4 taylorInvSqrt(vec4 r){return 1.79284291400159-0.85373472095314*r;}
float snoise(vec3 v){
  const vec2 C=vec2(1.0/6.0,1.0/3.0); const vec4 D=vec4(0.0,0.5,1.0,2.0);
  vec3 i=floor(v+dot(v,C.yyy)); vec3 x0=v-i+dot(i,C.xxx);
  vec3 g=step(x0.yzx,x0.xyz); vec3 l=1.0-g; vec3 i1=min(g.xyz,l.zxy); vec3 i2=max(g.xyz,l.zxy);
  vec3 x1=x0-i1+C.xxx; vec3 x2=x0-i2+C.yyy; vec3 x3=x0-D.yyy;
  i=mod289(i);
  vec4 p=permute(permute(permute(i.z+vec4(0.0,i1.z,i2.z,1.0))+i.y+vec4(0.0,i1.y,i2.y,1.0))+i.x+vec4(0.0,i1.x,i2.x,1.0));
  float n_=0.142857142857; vec3 ns=n_*D.wyz-D.xzx;
  vec4 j=p-49.0*floor(p*ns.z*ns.z); vec4 x_=floor(j*ns.z); vec4 y_=floor(j-7.0*x_);
  vec4 x=x_*ns.x+ns.yyyy; vec4 y=y_*ns.x+ns.yyyy; vec4 h=1.0-abs(x)-abs(y);
  vec4 b0=vec4(x.xy,y.xy); vec4 b1=vec4(x.zw,y.zw);
  vec4 s0=floor(b0)*2.0+1.0; vec4 s1=floor(b1)*2.0+1.0; vec4 sh=-step(h,vec4(0.0));
  vec4 a0=b0.xzyw+s0.xzyw*sh.xxyy; vec4 a1=b1.xzyw+s1.xzyw*sh.zzww;
  vec3 p0=vec3(a0.xy,h.x); vec3 p1=vec3(a0.zw,h.y); vec3 p2=vec3(a1.xy,h.z); vec3 p3=vec3(a1.zw,h.w);
  vec4 norm=taylorInvSqrt(vec4(dot(p0,p0),dot(p1,p1),dot(p2,p2),dot(p3,p3)));
  p0*=norm.x; p1*=norm.y; p2*=norm.z; p3*=norm.w;
  vec4 m=max(0.6-vec4(dot(x0,x0),dot(x1,x1),dot(x2,x2),dot(x3,x3)),0.0); m=m*m;
  return 42.0*dot(m*m,vec4(dot(p0,x0),dot(p1,x1),dot(p2,x2),dot(p3,x3)));
}`;

function glowTexture() {
  const c = document.createElement('canvas'); c.width = c.height = 128;
  const g = c.getContext('2d');
  const grd = g.createRadialGradient(64, 64, 0, 64, 64, 64);
  grd.addColorStop(0, 'rgba(255,255,255,1)'); grd.addColorStop(0.2, 'rgba(255,255,255,0.55)');
  grd.addColorStop(0.5, 'rgba(255,255,255,0.12)'); grd.addColorStop(1, 'rgba(255,255,255,0)');
  g.fillStyle = grd; g.fillRect(0, 0, 128, 128);
  const t = new THREE.CanvasTexture(c); t.colorSpace = THREE.SRGBColorSpace; return t;
}

function arcRing(radius, arcs, seed) {
  const pts = []; let a = seed;
  for (let i = 0; i < arcs; i++) {
    const len = 0.25 + ((Math.sin(seed * 13.1 + i * 7.7) + 1) / 2) * 1.1;
    const steps = Math.max(6, Math.floor(len * 40));
    for (let s = 0; s < steps; s++) {
      const t0 = a + (len * s) / steps, t1 = a + (len * (s + 1)) / steps;
      pts.push(Math.cos(t0) * radius, 0, Math.sin(t0) * radius, Math.cos(t1) * radius, 0, Math.sin(t1) * radius);
    }
    a += len + 0.18 + ((i * 0.37) % 0.4);
  }
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3)); return g;
}

function tickRing(radius, n) {
  const pts = [];
  for (let i = 0; i < n; i++) {
    const a = (i / n) * Math.PI * 2, l = i % 10 === 0 ? 0.16 : 0.06;
    pts.push(Math.cos(a) * radius, 0, Math.sin(a) * radius, Math.cos(a) * (radius + l), 0, Math.sin(a) * (radius + l));
  }
  const g = new THREE.BufferGeometry(); g.setAttribute('position', new THREE.Float32BufferAttribute(pts, 3)); return g;
}

export class Core3D {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.quality = opts.quality || 'auto';
    this.state = 'idle';
    this.audio = 0; this.energy = 0.12; this.speed = 0.6;
    this.color = new THREE.Color(COLORS.idle); this.targetColor = new THREE.Color(COLORS.idle);
    this.pointer = { x: 0, y: 0 }; this.focus = { x: 0.5, y: 0.4 };
    this.tasks = []; this.frameTimes = []; this.running = true; this.t = 0;

    const high = this.quality === 'high' || (this.quality === 'auto' && (navigator.hardwareConcurrency || 4) >= 8);
    this.level = high ? 'high' : 'low';
    try {
      this.renderer = new THREE.WebGLRenderer({ canvas, antialias: high, alpha: false, powerPreference: 'high-performance' });
    } catch (e) { this.failed = true; console.warn('WebGL unavailable', e); return; }
    this.renderer.setClearColor(0x02050b, 1);
    this.scene = new THREE.Scene();
    this.scene.fog = new THREE.FogExp2(0x02050b, 0.06);
    this.camera = new THREE.PerspectiveCamera(42, 1, 0.1, 100);
    this.camera.position.set(0, 0.35, 8);
    this.root = new THREE.Group(); this.scene.add(this.root);
    this.glowTex = glowTexture();
    this._build();
    this._resize();
    addEventListener('resize', () => this._resize());
    addEventListener('pointermove', (e) => { this.pointer.x = e.clientX / innerWidth - 0.5; this.pointer.y = e.clientY / innerHeight - 0.5; });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) { this.last = performance.now(); this._loop(); } });
    this.last = performance.now();
    this._loop();
  }

  _build() {
    const high = this.level === 'high';
    this.uniforms = { uTime: { value: 0 }, uAmp: { value: 0.1 }, uSpeed: { value: 1 }, uColor: { value: this.color.clone() } };

    // Core: noise-displaced fresnel sphere.
    const coreGeo = new THREE.IcosahedronGeometry(1, high ? 40 : 22);
    const coreMat = new THREE.ShaderMaterial({
      uniforms: this.uniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: NOISE + /* glsl */`
        uniform float uTime; uniform float uAmp; uniform float uSpeed;
        varying vec3 vN; varying vec3 vV; varying float vNoise;
        void main(){
          float n = snoise(normal*1.5 + vec3(uTime*0.3*uSpeed));
          float n2 = snoise(normal*4.2 - vec3(uTime*0.55*uSpeed));
          vec3 p = position + normal*((0.07 + 0.25*uAmp)*n + 0.05*uAmp*n2);
          vNoise = n;
          vec4 mv = modelViewMatrix*vec4(p,1.0);
          vV = normalize(-mv.xyz); vN = normalize(normalMatrix*normal);
          gl_Position = projectionMatrix*mv;
        }`,
      fragmentShader: /* glsl */`
        uniform vec3 uColor; uniform float uTime; uniform float uAmp;
        varying vec3 vN; varying vec3 vV; varying float vNoise;
        void main(){
          float fres = pow(1.0 - max(dot(vN, vV), 0.0), 2.0);
          float bands = 0.5 + 0.5*sin(vNoise*14.0 + uTime*2.2);
          vec3 col = mix(uColor*0.12, uColor, fres) + uColor*bands*0.16*(0.4+uAmp) + vec3(1.0)*pow(fres,5.0)*0.55;
          gl_FragColor = vec4(col, clamp(0.25 + fres, 0.0, 1.0));
        }`,
    });
    this.core = new THREE.Mesh(coreGeo, coreMat); this.root.add(this.core);

    // Glow halos.
    const halo = (scale, opacity) => {
      const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.glowTex, color: this.color, transparent: true, opacity,
        blending: THREE.AdditiveBlending, depthWrite: false }));
      s.scale.setScalar(scale); this.root.add(s); return s;
    };
    this.haloOuter = halo(6.5, 0.32); this.haloInner = halo(1.9, 0.85);

    // Geodesic shell.
    const shellMat = new THREE.LineBasicMaterial({ color: this.color, transparent: true, opacity: 0.22, blending: THREE.AdditiveBlending, depthWrite: false });
    this.shell = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.IcosahedronGeometry(1.42, 1)), shellMat);
    this.root.add(this.shell);

    // Orbital arc rings + HUD tick ring.
    this.rings = [];
    const ringDefs = [[1.85, 5, 0.3, [1.2, 0.2, 0]], [2.2, 4, 1.7, [0.4, 0, 0.6]], [2.55, 6, 2.9, [-0.5, 0, -0.3]]];
    for (const [r, arcs, seed, rot] of ringDefs) {
      const m = new THREE.LineBasicMaterial({ color: this.color, transparent: true, opacity: 0.55, blending: THREE.AdditiveBlending, depthWrite: false });
      const ring = new THREE.LineSegments(arcRing(r, arcs, seed), m);
      const holder = new THREE.Group(); holder.rotation.set(...rot); holder.add(ring);
      this.root.add(holder); this.rings.push(ring);
    }
    this.ticks = new THREE.LineSegments(tickRing(3.05, 120), new THREE.LineBasicMaterial({ color: this.color, transparent: true, opacity: 0.35, blending: THREE.AdditiveBlending }));
    this.ticks.rotation.x = 1.35; this.root.add(this.ticks);

    // Particle field.
    const N = high ? 2600 : 900;
    const pos = new Float32Array(N * 3), rnd = new Float32Array(N);
    for (let i = 0; i < N; i++) {
      const u = Math.random() * 2 - 1, th = Math.random() * Math.PI * 2, r = 1.75 + Math.pow(Math.random(), 1.7) * 2.6;
      const s = Math.sqrt(1 - u * u);
      pos[i * 3] = r * s * Math.cos(th); pos[i * 3 + 1] = r * u * 0.85; pos[i * 3 + 2] = r * s * Math.sin(th);
      rnd[i] = Math.random();
    }
    const pg = new THREE.BufferGeometry();
    pg.setAttribute('position', new THREE.BufferAttribute(pos, 3)); pg.setAttribute('aRand', new THREE.BufferAttribute(rnd, 1));
    this.pUniforms = { uTime: this.uniforms.uTime, uAmp: this.uniforms.uAmp, uColor: this.uniforms.uColor, uPR: { value: 1 } };
    this.particles = new THREE.Points(pg, new THREE.ShaderMaterial({
      uniforms: this.pUniforms, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending,
      vertexShader: /* glsl */`
        attribute float aRand; uniform float uTime; uniform float uAmp; uniform float uPR; varying float vA;
        void main(){
          vec3 p = position*(1.0 + 0.035*sin(uTime*0.8 + aRand*6.283) + 0.12*uAmp*aRand);
          vec4 mv = modelViewMatrix*vec4(p,1.0);
          gl_PointSize = (1.2 + 2.6*aRand) * uPR * (7.0 / -mv.z);
          vA = 0.25 + 0.75*abs(sin(uTime*(0.5 + aRand*1.7) + aRand*31.0));
          gl_Position = projectionMatrix*mv;
        }`,
      fragmentShader: /* glsl */`
        uniform vec3 uColor; varying float vA;
        void main(){ float d = length(gl_PointCoord - 0.5); if (d > 0.5) discard;
          float g = smoothstep(0.5, 0.0, d); gl_FragColor = vec4(mix(uColor, vec3(1.0), 0.25), g*g*vA); }`,
    }));
    this.root.add(this.particles);

    // Floor: polar grid for depth.
    const grid = new THREE.PolarGridHelper(9, 24, 10, 96, 0x0d3550, 0x0a2638);
    grid.position.y = -2.6; grid.material.transparent = true; grid.material.opacity = 0.45; this.scene.add(grid);

    // Pools: activity pulses and task satellites.
    this.pulses = [];
    for (let i = 0; i < 28; i++) {
      const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.glowTex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false, opacity: 0 }));
      s.scale.setScalar(0.35); s.visible = false; this.root.add(s);
      this.pulses.push({ s, v: new THREE.Vector3(), life: 0 });
    }
    this.sats = [];
    for (let i = 0; i < 8; i++) {
      const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: this.glowTex, transparent: true, blending: THREE.AdditiveBlending, depthWrite: false }));
      s.scale.setScalar(0.42); s.visible = false; this.root.add(s); this.sats.push(s);
    }
  }

  _resize() {
    if (this.failed) return;
    const w = innerWidth, h = innerHeight;
    const pr = Math.min(devicePixelRatio || 1, this.level === 'high' ? 2 : 1);
    this.renderer.setPixelRatio(pr); this.renderer.setSize(w, h, false);
    this.pUniforms.uPR.value = pr;
    this.camera.aspect = w / h;
    // Shift the projection so the orb sits at the focus point (center of the middle column).
    const ox = (0.5 - this.focus.x) * w, oy = (0.5 - this.focus.y) * h;
    this.camera.setViewOffset(w, h, ox, oy, w, h);
    this.camera.updateProjectionMatrix();
  }

  setFocus(xFrac, yFrac) { this.focus = { x: xFrac, y: yFrac }; this._resize(); }
  setState(state) {
    if (!COLORS[state]) return;
    this.state = state; this.targetColor.setHex(COLORS[state]);
  }
  setAudioLevel(v) { this.audio = Math.max(this.audio, Math.min(1, v)); }
  setTasks(statuses) { this.tasks = statuses.slice(0, this.sats?.length || 0); }
  pulse(state = 'acting', n = 3) {
    if (this.failed) return;
    const col = new THREE.Color(COLORS[state] || COLORS.acting);
    for (let k = 0; k < n; k++) {
      const p = this.pulses.find((q) => q.life <= 0); if (!p) return;
      p.v.set(Math.random() - 0.5, (Math.random() - 0.5) * 0.7, Math.random() - 0.5).normalize().multiplyScalar(2.4 + Math.random() * 1.6);
      p.s.position.set(0, 0, 0); p.s.material.color.copy(col); p.life = 1; p.s.visible = true;
    }
  }
  setQuality(q) {
    this.quality = q;
    const lvl = q === 'auto' ? this.level : q;
    if (lvl !== this.level) { this.level = lvl; this._resize(); this.particles.geometry.setDrawRange(0, lvl === 'high' ? Infinity : 900); }
    document.body.classList.toggle('q-high', this.level === 'high');
  }

  _autoTune(dt) {
    if (this.quality !== 'auto' || this.tuned) return;
    this.frameTimes.push(dt);
    if (this.frameTimes.length >= 150) {
      const avg = this.frameTimes.reduce((a, b) => a + b, 0) / this.frameTimes.length;
      this.tuned = true;
      if (avg > 0.024 && this.level === 'high') {  // < ~42 fps: drop to low quality
        this.level = 'low'; this._resize(); this.particles.geometry.setDrawRange(0, 900);
      }
      document.body.classList.toggle('q-high', this.level === 'high');
    }
  }

  _loop() {
    if (this.failed || document.hidden) return;
    requestAnimationFrame(() => this._loop());
    const now = performance.now(); const dt = Math.min(0.1, (now - this.last) / 1000); this.last = now;
    this._autoTune(dt);
    const lerp = 1 - Math.pow(0.02, dt);
    this.energy += ((STATE_ENERGY[this.state] ?? 0.1) + this.audio * 0.9 - this.energy) * lerp;
    this.speed += ((STATE_SPEED[this.state] ?? 0.6) - this.speed) * lerp;
    this.audio *= Math.pow(0.08, dt);
    this.t += dt * this.speed;
    this.color.lerp(this.targetColor, lerp * 0.8);

    const u = this.uniforms; u.uTime.value = this.t; u.uAmp.value = this.energy; u.uColor.value.copy(this.color);
    for (const m of [this.haloOuter, this.haloInner]) m.material.color.copy(this.color);
    this.shell.material.color.copy(this.color); this.ticks.material.color.copy(this.color);
    this.rings.forEach((r, i) => { r.material.color.copy(this.color); r.rotation.y += dt * this.speed * (0.25 + i * 0.12) * (i % 2 ? -1 : 1); });
    const breathe = 1 + Math.sin(this.t * 1.3) * 0.03 + this.energy * 0.08;
    this.core.scale.setScalar(breathe);
    this.haloInner.scale.setScalar(1.9 * breathe + this.audio * 0.8);
    this.haloOuter.material.opacity = 0.22 + this.energy * 0.25;
    if (this.state === 'waiting') this.haloOuter.material.opacity = 0.25 + 0.2 * Math.abs(Math.sin(now / 300));
    this.shell.rotation.y += dt * 0.15 * this.speed; this.shell.rotation.x += dt * 0.05 * this.speed;
    this.ticks.rotation.z += dt * 0.04 * this.speed;
    this.particles.rotation.y += dt * 0.04 * this.speed;

    for (const p of this.pulses) {
      if (p.life <= 0) continue;
      p.life -= dt * 0.9; p.s.position.addScaledVector(p.v, dt);
      p.s.material.opacity = Math.max(0, p.life); if (p.life <= 0) p.s.visible = false;
    }
    this.sats.forEach((s, i) => {
      const st = this.tasks[i];
      s.visible = !!st;
      if (!st) return;
      const a = this.t * 0.5 + (i / Math.max(1, this.tasks.length)) * Math.PI * 2;
      s.position.set(Math.cos(a) * 2.75, Math.sin(a * 1.3) * 0.5, Math.sin(a) * 2.75);
      s.material.color.setHex(COLORS[st === 'running' ? 'acting' : st] || COLORS.idle);
    });

    this.root.rotation.y += ((this.pointer.x * 0.5) - this.root.rotation.y) * lerp * 0.3;
    this.root.rotation.x += ((this.pointer.y * 0.25) - this.root.rotation.x) * lerp * 0.3;
    this.renderer.render(this.scene, this.camera);
  }
}
