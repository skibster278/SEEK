// Voice I/O. STT: Web Speech API (Chrome, Edge, Safari).
// TTS: two engines. "neural" fetches an MP3 from SEEK's /api/tts (free Edge/Google voices, a
// British male by default) and plays it through the Web Audio API; "browser" uses the device's
// own speechSynthesis. Neural playback goes through a single AudioContext that is unlocked on the
// first user tap and kept alongside a held microphone stream — on iOS that combination is what
// lets audio play through the hardware silent switch, which otherwise mutes web audio outright.
export class Voice {
  constructor({ onFinal, onInterim, onState, onLevel, getToken }) {
    this.onFinal = onFinal; this.onInterim = onInterim; this.onState = onState; this.onLevel = onLevel;
    this.getToken = getToken;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    this.sttSupported = !!SR;
    this.ttsSupported = 'speechSynthesis' in window;
    this.listening = false; this.speaking = false;
    this.lastError = '';
    this.settings = { rate: 1.02, pitch: 0.9, voice_name: '', engine: 'neural', neural_voice: 'en-GB-RyanNeural' };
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
        if (interim) this.onInterim?.(interim);
        if (final) this.onFinal?.(final.trim());
      };
      this.rec.onend = () => { clearTimeout(this._listenTimeout); this.listening = false; this._stopMeter(); this.onState?.('idle'); };
      this.rec.onerror = (e) => { clearTimeout(this._listenTimeout); this.listening = false; this._stopMeter(); this.onState?.('error', e.error); };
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

  // Call from the first real user gesture: unlocks audio output AND opens the mic stream, both of
  // which iOS only permits from a gesture, and both of which are needed for sound over the silent
  // switch later (when SEEK speaks on its own from a websocket event, with no gesture of its own).
  unlock() {
    const ctx = this._ctx();
    try {
      if (ctx) {
        const src = ctx.createBufferSource();
        src.buffer = ctx.createBuffer(1, 1, 22050);
        src.connect(ctx.destination);
        src.start(0);
      }
      if (this.ttsSupported) { const u = new SpeechSynthesisUtterance(' '); u.volume = 0; speechSynthesis.speak(u); }
    } catch { /* best-effort */ }
    this._ensureMicStream();
  }

  // ---- listening ------------------------------------------------------------
  async listen() {
    if (!this.sttSupported) { this.onState?.('error', 'Speech recognition is not supported in this browser (use Chrome or Edge).'); return; }
    this.stopSpeaking(); // barge-in: talking over SEEK interrupts it
    if (this.listening) { this.rec.stop(); return; }
    try {
      this.rec.start(); this.listening = true; this.onState?.('listening'); this._startMeter();
      // Safety net: some mobile browsers (notably iOS Safari) don't reliably fire `onend` on
      // silence, leaving the mic stuck "listening" forever. Force a stop after a while.
      clearTimeout(this._listenTimeout);
      this._listenTimeout = setTimeout(() => { if (this.listening) this.rec.stop(); }, 12000);
    } catch (e) { this.onState?.('error', String(e)); }
  }
  stopListening() { if (this.listening) this.rec.stop(); }

  // A microphone stream kept open for the page's life. Not for the meter: on iOS, an active input
  // (recording) session is what makes the audio session ignore the hardware silent switch, so
  // without it SEEK's voice is muted whenever the phone's ringer switch is off.
  async _ensureMicStream() {
    if (this._micStream?.active) return this._micStream;
    try { this._micStream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch { this._micStream = null; }
    return this._micStream;
  }

  async _startMeter() {
    try {
      const stream = await this._ensureMicStream();
      const ctx = this._ctx();
      if (!stream || !ctx) return;
      const src = ctx.createMediaStreamSource(stream);
      this.analyser = ctx.createAnalyser(); this.analyser.fftSize = 512; src.connect(this.analyser);
      const buf = new Uint8Array(this.analyser.fftSize);
      const tick = () => {
        if (!this.analyser) return;
        this.analyser.getByteTimeDomainData(buf);
        let sum = 0; for (const v of buf) { const x = (v - 128) / 128; sum += x * x; }
        this.onLevel?.(Math.min(1, Math.sqrt(sum / buf.length) * 4));
        this.meterRaf = requestAnimationFrame(tick);
      };
      tick();
    } catch { /* mic meter is cosmetic */ }
  }
  _stopMeter() {
    cancelAnimationFrame(this.meterRaf);
    this.analyser?.disconnect?.(); this.analyser = null; // keep the context + mic stream alive
  }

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

  // Decode an MP3 ArrayBuffer and play it through the shared (unlocked) AudioContext. Resolves
  // when playback ends. This is the path that plays over the iOS silent switch.
  _playBuffer(arrayBuffer) {
    return new Promise((resolve, reject) => {
      const ctx = this._ctx();
      if (!ctx) return reject(new Error('no AudioContext'));
      const done = (err) => {
        this.speaking = false; cancelAnimationFrame(this._neuralRaf); this._ttsNode = null;
        this.onState?.('idle'); err ? reject(err) : resolve();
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
        },
        (err) => done(err || new Error('decodeAudioData failed')));
    });
  }

  async _speakNeural(text, onDone) {
    this.onState?.('speaking');
    try {
      const buf = await this._fetchTTS(text);
      await this._playBuffer(buf);
      onDone?.();
    } catch (e) {
      this.lastError = String(e?.message || e);
      console.warn('Neural voice failed, falling back to the device voice:', e);
      if (this.ttsSupported) this._speakBrowser(text, onDone);
      else { this.speaking = false; this.onState?.('error', this.lastError); onDone?.(); }
    }
  }

  // Diagnostic for the "Test voice" button: speaks a fixed phrase and reports exactly what
  // happened, so a "still can't hear it" can be pinned to server vs. device.
  async test() {
    const text = "This is a test of SEEK's voice. If you can hear this, the voice is working.";
    this.stopSpeaking();
    if (this.settings.engine === 'neural') {
      try {
        const buf = await this._fetchTTS(text);
        await this._playBuffer(buf);
        return { ok: true, detail: `played ${Math.round(buf.byteLength / 1024)} KB of audio. If you heard nothing, it's your device's output or mute switch, not SEEK.` };
      } catch (e) {
        const msg = String(e?.message || e);
        if (this.ttsSupported) { this._speakBrowser(text); return { ok: false, detail: `${msg} — fell back to the device voice instead.` }; }
        return { ok: false, detail: msg };
      }
    }
    if (!this.ttsSupported) return { ok: false, detail: 'This browser has no speech engine. Switch the voice engine to "realistic" in Settings.' };
    this._speakBrowser(text);
    return { ok: true, detail: 'Spoke through the device voice. If you heard nothing, check your volume and mute switch.' };
  }

  stopSpeaking() {
    if (this._ttsNode) { try { this._ttsNode.stop(); } catch { /* already stopped */ } this._ttsNode = null; }
    cancelAnimationFrame(this._neuralRaf);
    if (this.ttsSupported && (speechSynthesis.speaking || speechSynthesis.pending)) speechSynthesis.cancel();
    this.speaking = false;
  }
}
