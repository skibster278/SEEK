// Voice I/O. STT: Web Speech API (Chrome, Edge, Safari).
// TTS: two engines. "neural" fetches an MP3 from SEEK's /api/tts (free Edge/Google voices, a
// British male by default); "browser" uses the device's own speechSynthesis. Neural playback is
// primarily through a single persistent <audio> element, which is the most reliable way to play
// fetched audio on iOS Safari (Web Audio is a fallback). The element is "unlocked" on the first
// user tap by playing a silent clip; after that, play() works even from a later websocket event.
export class Voice {
  constructor({ onFinal, onInterim, onState, onLevel, getToken }) {
    this.onFinal = onFinal; this.onInterim = onInterim; this.onState = onState; this.onLevel = onLevel;
    this.getToken = getToken;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    this.sttSupported = !!SR;
    this.ttsSupported = 'speechSynthesis' in window;
    this.listening = false; this.speaking = false;
    this.lastError = '';
    this.unlocked = false;
    this.settings = { rate: 1.02, pitch: 0.9, voice_name: '', engine: 'neural', neural_voice: 'en-GB-RyanNeural' };
    // One reusable <audio> element for all neural playback. Created eagerly so it exists before the
    // first gesture; `playsinline` keeps iOS from trying to go fullscreen.
    if (typeof Audio !== 'undefined') {
      this.audioEl = new Audio();
      this.audioEl.setAttribute('playsinline', '');
      this.audioEl.preload = 'auto';
    }
    if (SR) {
      this.rec = new SR();
      this.rec.lang = navigator.language || 'en-US';
      this.rec.interimResults = true; this.rec.continuous = false;
      this.rec.onresult = (e) => {
        let interim = '', final = '';
        for (let i = e.resultIndex; i < e.results.length; i++) {
          const r = e.results[i];
          if (r.isFinal) final += r[0].transcript; else interim += r[0].transcript;
        }
        this._heard = true;
        if (interim) { this._interim = interim; this.onInterim?.(interim); }
        if (final) { this._interim = final; this._deliver(final.trim()); return; }
        // Endpointing: iOS Safari often never marks a result final, so treat ~1s of no new words
        // as "done talking" and stop, which makes the browser hand back what it heard.
        clearTimeout(this._silenceTimer);
        this._silenceTimer = setTimeout(() => { if (this.listening) this.rec.stop(); }, 1000);
      };
      this.rec.onend = () => {
        this._clearListenTimers(); this.listening = false; this._stopMeter();
        // Stopped (silence timer, tap, or hard timeout) without a final result: send what we heard.
        if (!this._delivered && this._interim) this._deliver(this._interim.trim());
        this.onState?.('idle');
      };
      this.rec.onerror = (e) => {
        this._clearListenTimers(); this.listening = false; this._stopMeter();
        // "no-speech" / "aborted" just mean nothing was said: go quietly back to idle.
        this.onState?.(e.error === 'no-speech' || e.error === 'aborted' ? 'idle' : 'error', e.error === 'no-speech' || e.error === 'aborted' ? undefined : e.error);
      };
    }
    if (this.ttsSupported) speechSynthesis.onvoiceschanged = () => (this.voices = speechSynthesis.getVoices());
    this.voices = this.ttsSupported ? speechSynthesis.getVoices() : [];
  }

  // ---- audio context + iOS unlock -------------------------------------------
  // One context for the whole page. Created and resumed inside a user gesture (unlock), then
  // reused for every TTS playback and the mic meter.
  _ctx() {
    if (!this.audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (Ctx) this.audioCtx = new Ctx();
    }
    if (this.audioCtx?.state === 'suspended') this.audioCtx.resume?.();
    return this.audioCtx;
  }

  // iOS Safari starts the AudioContext suspended; a buffer started while suspended produces no
  // sound AND never fires `onended`, which would hang playback. Always resume (and wait for it)
  // before scheduling audio. resume() only works from/after a real user gesture.
  async _resume() {
    const ctx = this._ctx();
    if (ctx && ctx.state !== 'running') { try { await ctx.resume(); } catch { /* ignore */ } }
    return ctx;
  }

  // Build a short tone as a self-contained WAV data URI — no network, no AudioContext. Played
  // through an <audio> element it's the purest possible output check on iOS: hear it and the
  // device CAN play web audio (so the issue is the TTS, not output); hear nothing and it's the
  // device media volume or the hardware silent switch, nothing SEEK can fix from a web page.
  static wavDataUri({ freq = 660, ms = 350, rate = 8000, vol = 0.3 } = {}) {
    const n = Math.round((rate * ms) / 1000);
    const buf = new ArrayBuffer(44 + n * 2);
    const dv = new DataView(buf);
    const str = (o, s) => { for (let i = 0; i < s.length; i++) dv.setUint8(o + i, s.charCodeAt(i)); };
    str(0, 'RIFF'); dv.setUint32(4, 36 + n * 2, true); str(8, 'WAVE');
    str(12, 'fmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, rate, true); dv.setUint32(28, rate * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
    str(36, 'data'); dv.setUint32(40, n * 2, true);
    for (let i = 0; i < n; i++) {
      // Fade in/out to avoid a click, which on tiny clips can read as "no sound".
      const env = Math.min(1, i / (rate * 0.02), (n - i) / (rate * 0.02));
      dv.setInt16(44 + i * 2, Math.sin((2 * Math.PI * freq * i) / rate) * vol * env * 32767, true);
    }
    let bin = ''; const u8 = new Uint8Array(buf);
    for (let i = 0; i < u8.length; i++) bin += String.fromCharCode(u8[i]);
    return 'data:audio/wav;base64,' + btoa(bin);
  }

  // Play the network-free beep through a fresh <audio> element. Returns a promise that resolves
  // true if play() was accepted by the browser, false if it was rejected (e.g. no gesture yet).
  async _beep() {
    try {
      const a = new Audio(Voice.wavDataUri({ freq: 660, ms: 350 }));
      a.setAttribute('playsinline', '');
      await a.play();
      return true;
    } catch { return false; }
  }

  // Call from the first real user gesture: unlocks the <audio> element (by playing a silent clip),
  // warms up speechSynthesis and the AudioContext, and opens the mic stream — all of which iOS
  // only permits from a gesture, and which let SEEK speak later from a websocket event (no gesture).
  async unlock() {
    try {
      if (this.audioEl) {
        this.audioEl.src = Voice.wavDataUri({ freq: 1, ms: 60, vol: 0 }); // effectively silent
        await this.audioEl.play().catch(() => {});
        this.audioEl.pause();
        this.audioEl.currentTime = 0;
        this.unlocked = true;
      }
    } catch { /* best-effort */ }
    try {
      const ctx = this._ctx();
      if (ctx) { const src = ctx.createBufferSource(); src.buffer = ctx.createBuffer(1, 1, 22050); src.connect(ctx.destination); src.start(0); }
      if (this.ttsSupported) { const u = new SpeechSynthesisUtterance(' '); u.volume = 0; speechSynthesis.speak(u); }
    } catch { /* best-effort */ }
  }

  // ---- listening ------------------------------------------------------------
  _clearListenTimers() { clearTimeout(this._listenTimeout); clearTimeout(this._silenceTimer); clearTimeout(this._noSpeechTimer); }
  _deliver(text) {
    if (this._delivered) return; this._delivered = true;
    this._clearListenTimers();
    if (this.listening) { try { this.rec.stop(); } catch { /* already stopping */ } }
    if (text) this.onFinal?.(text);
  }

  async listen() {
    if (!this.sttSupported) { this.onState?.('error', 'Speech recognition is not supported in this browser (use Chrome or Edge).'); return; }
    this.stopSpeaking(); // barge-in: talking over SEEK interrupts it
    if (this.listening) { this.rec.stop(); return; }
    try {
      this._heard = false; this._delivered = false; this._interim = '';
      this._clearListenTimers();
      this.rec.start(); this.listening = true; this.onState?.('listening'); this._startMeter();
      // Safety nets: iOS Safari doesn't reliably end recognition on its own, which left the mic
      // "listening" forever. Give up if nobody says anything for 7s, and never listen past 20s.
      this._noSpeechTimer = setTimeout(() => { if (this.listening && !this._heard) this.rec.stop(); }, 7000);
      this._listenTimeout = setTimeout(() => { if (this.listening) this.rec.stop(); }, 20000);
    } catch (e) { this.listening = false; this.onState?.('error', String(e)); }
  }
  stopListening() { if (this.listening) this.rec.stop(); }

  // The orb's level while listening is a gentle synthetic pulse. We deliberately do NOT open a second
  // microphone stream (getUserMedia) next to SpeechRecognition: on iOS Safari the two compete for the
  // mic and recognition then never returns a result.
  _startMeter() {
    clearInterval(this._meterTimer);
    this._meterTimer = setInterval(() => this.onLevel?.(0.2 + Math.random() * 0.35), 120);
  }
  _stopMeter() { clearInterval(this._meterTimer); }

  pickVoice() {
    const vs = this.voices || [];
    if (this.settings.voice_name) { const v = vs.find((x) => x.name === this.settings.voice_name); if (v) return v; }
    const prefs = ['Google UK English Male', 'Daniel', 'Microsoft Ryan', 'Microsoft Guy', 'Arthur', 'Alex'];
    for (const p of prefs) { const v = vs.find((x) => x.name.includes(p)); if (v) return v; }
    return vs.find((x) => x.lang?.startsWith('en')) || vs[0];
  }

  static speakable(md) {
    let t = md.replace(/```[\s\S]*?```/g, ' (code omitted) ').replace(/`([^`]+)`/g, '$1')
      .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/https?:\/\/\S+/g, 'a link')
      .replace(/^#+\s*/gm, '').replace(/[*_>|#]/g, '').replace(/^\s*[-•]\s+/gm, '').replace(/\n{2,}/g, '. ').replace(/\n/g, ' ');
    if (t.length > 700) { const cut = t.slice(0, 700); t = cut.slice(0, Math.max(cut.lastIndexOf('. '), 300) + 1) + ' The rest is on screen.'; }
    return t.trim();
  }

  // ---- speaking -------------------------------------------------------------
  speak(md, onDone) {
    const text = Voice.speakable(md); if (!text) return onDone?.();
    this.stopSpeaking();
    if (this.settings.engine === 'neural') return this._speakNeural(text, onDone);
    if (!this.ttsSupported) return onDone?.();
    this._speakBrowser(text, onDone);
  }

  _speakBrowser(text, onDone) {
    if (!this.ttsSupported) { this.onState?.('idle'); return onDone?.(); }
    const u = new SpeechSynthesisUtterance(text);
    u.voice = this.pickVoice(); u.rate = this.settings.rate; u.pitch = this.settings.pitch;
    u.onstart = () => { this.speaking = true; this.onState?.('speaking'); };
    u.onboundary = () => this.onLevel?.(0.5 + Math.random() * 0.4); // synthetic level: TTS exposes no audio stream
    const end = () => { this.speaking = false; this.onState?.('idle'); onDone?.(); };
    u.onend = end; u.onerror = end;
    speechSynthesis.speak(u);
  }

  async _fetchTTS(text) {
    const res = await fetch('/api/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${this.getToken?.() || ''}` },
      body: JSON.stringify({ text, voice: this.settings.neural_voice, rate: this.settings.rate, pitch: this.settings.pitch }),
    });
    if (!res.ok) {
      let detail = ''; try { detail = (await res.json()).detail || ''; } catch { /* non-JSON */ }
      throw new Error(`server TTS failed (${res.status})${detail ? ': ' + detail : ''}`);
    }
    return res.arrayBuffer();
  }

  // Play an MP3 ArrayBuffer through the persistent <audio> element — the reliable iOS path.
  // Resolves when playback ends. Rejects if the element refuses to play (no gesture / locked).
  async _playElement(arrayBuffer, quiet = false) {
    const el = this.audioEl;
    if (!el) throw new Error('no <audio> element');
    const blob = new Blob([arrayBuffer], { type: 'audio/mpeg' });
    const url = URL.createObjectURL(blob);
    return new Promise((resolve, reject) => {
      let settled = false;
      const cleanup = () => { clearTimeout(this._playTimeout); cancelAnimationFrame(this._neuralRaf); try { URL.revokeObjectURL(url); } catch { /* ignore */ } };
      const done = () => { if (settled) return; settled = true; cleanup(); if (!quiet) { this.speaking = false; this.onState?.('idle'); } resolve(); };
      const fail = (err) => { if (settled) return; settled = true; cleanup(); if (!quiet) this.speaking = false; reject(err instanceof Error ? err : new Error(String(err))); };
      el.onended = () => done();
      el.onerror = () => fail(new Error('<audio> playback error'));
      el.src = url;
      el.play().then(() => {
        this.speaking = true; this.onState?.('speaking');
        const level = () => { if (!this.speaking) return; this.onLevel?.(0.4 + Math.random() * 0.5); this._neuralRaf = requestAnimationFrame(level); };
        level();
        // Safety net in case `ended` never fires: resolve a bit past the clip's duration.
        const secs = isFinite(el.duration) && el.duration > 0 ? el.duration : 8;
        clearTimeout(this._playTimeout);
        this._playTimeout = setTimeout(() => done(), (secs + 0.6) * 1000);
      }).catch((err) => fail(err));
    });
  }

  // Fallback: decode and play through the Web Audio API (shared, unlocked AudioContext).
  async _playBuffer(arrayBuffer, quiet = false) {
    const ctx = await this._resume();
    if (!ctx) throw new Error('no AudioContext');
    return new Promise((resolve, reject) => {
      let settled = false;
      const done = (err) => {
        if (settled) return; settled = true;
        clearTimeout(this._playTimeout);
        if (!quiet) { this.speaking = false; this.onState?.('idle'); }
        cancelAnimationFrame(this._neuralRaf); this._ttsNode = null; err ? reject(err) : resolve();
      };
      ctx.decodeAudioData(arrayBuffer.slice(0),
        (audioBuffer) => {
          const src = ctx.createBufferSource();
          src.buffer = audioBuffer; src.connect(ctx.destination);
          this._ttsNode = src; this.speaking = true; this.onState?.('speaking');
          const level = () => { if (!this.speaking) return; this.onLevel?.(0.4 + Math.random() * 0.5); this._neuralRaf = requestAnimationFrame(level); };
          level();
          src.onended = () => done();
          src.start(0);
          clearTimeout(this._playTimeout);
          this._playTimeout = setTimeout(() => done(), (audioBuffer.duration + 0.5) * 1000);
        },
        (err) => done(err || new Error('decodeAudioData failed')));
    });
  }

  // Play fetched MP3 bytes, trying the reliable <audio> path first, then Web Audio. Returns the
  // name of the method that actually played, or throws if both failed.
  async _playNeuralBytes(buf, quiet = false) {
    try { await this._playElement(buf.slice(0), quiet); return 'audio-element'; }
    catch (e1) {
      console.warn('<audio> playback failed, trying Web Audio:', e1);
      await this._playBuffer(buf, quiet);
      return 'web-audio';
    }
  }

  // ---- streaming speech ---------------------------------------------------
  // Speak while the reply is still being written: feed text deltas in, and as soon as a sentence is
  // complete it is sent for synthesis (up to a few in flight at once) and queued for playback in
  // order. The first words are heard about a second after the model starts, not after it finishes.
  // Only used with the neural engine; the device voice queues natively and keeps the old path.
  get streamingSpeech() { return this.settings.engine === 'neural'; }

  streamStart() {
    this.stopSpeaking(); this._sqInterrupted = false;
    this._sq = { id: (this._sqId = (this._sqId || 0) + 1), buf: '', fence: false, queue: [], playing: false, ended: false, count: 0, onDone: null };
  }

  streamFeed(delta) {
    const q = this._sq; if (!q || q.ended || q.capped || !delta) return;
    // never read code blocks aloud: drop everything between ``` fences
    let out = '';
    for (const part of delta.split('```')) { /* parts alternate outside/inside fences */
      if (!q.fence) out += part;
      q.fence = !q.fence;
    }
    // split() yields one more part than there are fence markers: undo the final toggle
    q.fence = !q.fence;
    q.buf += out;
    this._streamCut(q, false);
  }

  // Cut complete sentences off the front of the buffer. The first chunk is short so speech starts
  // fast; later ones gather ~60+ chars so we don't fire a request per tiny sentence.
  _streamCut(q, flush) {
    const min = q.count === 0 ? 18 : 60;
    for (;;) {
      let cut = -1;
      const re = /[.!?]+["')\]]*(?=\s)|\n+/g; let m;
      while ((m = re.exec(q.buf))) { if (m.index + m[0].length >= min) { cut = m.index + m[0].length; break; } }
      if (cut < 0 && q.buf.length > 240) cut = q.buf.lastIndexOf(' ', 200) + 1 || 200; // very long sentence
      if (cut < 0) break;
      this._streamEnqueue(q, q.buf.slice(0, cut)); q.buf = q.buf.slice(cut);
    }
    if (flush && q.buf.trim()) { this._streamEnqueue(q, q.buf); q.buf = ''; }
  }

  _streamEnqueue(q, raw) {
    const text = Voice.speakable(raw).replace(/\s+/g, ' ').trim();
    if (!/[\p{L}\p{N}]/u.test(text)) return; // nothing speakable (punctuation / emoji only)
    // Long answers: read the first ~600 characters, then point at the screen instead of droning on.
    q.chars = (q.chars || 0) + text.length;
    if (q.chars > 600 && q.count > 0) {
      q.capped = true; q.buf = '';
      const tail = 'The rest is on screen.';
      q.queue.push({ text: tail, audio: this._fetchTTS(tail).catch(() => null) });
      return this._streamDrain(q);
    }
    q.count++;
    const item = { text, audio: this._fetchTTS(text).catch((e) => { this.lastError = String(e?.message || e); return null; }) };
    q.queue.push(item);
    this._streamDrain(q);
  }

  async _streamDrain(q) {
    if (q.playing || this._sq !== q) return;
    q.playing = true;
    while (q.queue.length && this._sq === q) {
      const item = q.queue.shift();
      const buf = await item.audio;
      if (this._sq !== q) break; // interrupted while waiting
      this.speaking = true; this.onState?.('speaking');
      try {
        if (!buf) throw new Error(this.lastError || 'no audio');
        await this._playNeuralBytes(buf, true);
      } catch (e) {
        console.warn('Streaming voice chunk failed:', e);
        if (this._sq === q && this.ttsSupported) await new Promise((res) => { this._speakBrowser(item.text, res); });
      }
    }
    q.playing = false;
    if (this._sq === q && q.ended && !q.queue.length) this._streamFinish(q);
  }

  // Reply finished: flush the tail and call onDone once everything queued has been spoken.
  streamEnd(onDone) {
    const q = this._sq; if (!q) return onDone?.();
    q.ended = true; q.onDone = onDone;
    if (!q.capped) this._streamCut(q, true);
    if (!q.playing && !q.queue.length) this._streamFinish(q);
  }

  _streamFinish(q) {
    if (this._sq !== q) return;
    this._sq = null; this.speaking = false; this.onState?.('idle');
    const cb = q.onDone; q.onDone = null; cb?.();
  }

  get streamed() { return !!this._sq && this._sq.count > 0; }

  async _speakNeural(text, onDone) {
    this.onState?.('speaking');
    try {
      const buf = await this._fetchTTS(text);
      await this._playNeuralBytes(buf);
      onDone?.();
    } catch (e) {
      this.lastError = String(e?.message || e);
      console.warn('Neural voice failed, falling back to the device voice:', e);
      if (this.ttsSupported) this._speakBrowser(text, onDone);
      else { this.speaking = false; this.onState?.('error', this.lastError); onDone?.(); }
    }
  }

  // Diagnostic for the "Test voice" button. Runs each step and returns a structured, persistent
  // report so a "still can't hear it" can be pinned to the exact failing step rather than guessed.
  async test() {
    const text = "This is a test of SEEK's voice. If you can hear this, the voice is working.";
    const steps = [];
    this.stopSpeaking();

    // Step 1: network-free beep through <audio>. This alone tells us if the device can make sound.
    const beeped = await this._beep();
    steps.push(beeped ? 'beep: played ✓' : 'beep: blocked ✗ (tap the orb first, then Test)');

    if (this.settings.engine !== 'neural') {
      if (!this.ttsSupported) return { ok: false, steps, detail: steps.join(' · ') + ' — no device speech engine; switch engine to "realistic".' };
      this._speakBrowser(text);
      steps.push('device voice: started');
      return { ok: true, steps, detail: steps.join(' · ') };
    }

    // Step 2: fetch the MP3 from the server.
    let buf;
    try {
      buf = await this._fetchTTS(text);
      steps.push(`fetched ${Math.round((buf.byteLength || 0) / 1024)} KB ✓`);
    } catch (e) {
      steps.push(`fetch failed ✗: ${String(e?.message || e)}`);
      if (this.ttsSupported) { this._speakBrowser(text); steps.push('using device voice instead'); }
      return { ok: false, steps, detail: steps.join(' · ') };
    }

    // Step 3: play it, recording which method worked.
    try {
      const method = await this._playNeuralBytes(buf);
      steps.push(`played via ${method} ✓`);
      return {
        ok: true, steps,
        detail: steps.join(' · ') + ' — if you heard the beep but not the voice, tell me. If you heard NOTHING, the side switch must be off silent AND press volume-up WHILE it plays (iPhone media volume is separate).',
      };
    } catch (e) {
      steps.push(`playback failed ✗: ${String(e?.message || e)}`);
      if (this.ttsSupported) { this._speakBrowser(text); steps.push('using device voice instead'); }
      return { ok: false, steps, detail: steps.join(' · ') };
    }
  }

  stopSpeaking() {
    if (this._sq) this._sqInterrupted = true; // user barge-in: stay quiet for the rest of this reply
    this._sq = null; // abandon any streaming speech in flight
    if (this.audioEl) { try { this.audioEl.pause(); this.audioEl.currentTime = 0; } catch { /* ignore */ } }
    if (this._ttsNode) { try { this._ttsNode.stop(); } catch { /* already stopped */ } this._ttsNode = null; }
    clearTimeout(this._playTimeout);
    cancelAnimationFrame(this._neuralRaf);
    if (this.ttsSupported && (speechSynthesis.speaking || speechSynthesis.pending)) speechSynthesis.cancel();
    this.speaking = false;
  }
}
