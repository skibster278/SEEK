// Voice I/O. STT: Web Speech API (Chrome, Edge, Safari). TTS: either the browser's
// built-in speechSynthesis (no keys, no server round-trip, robotic) or SEEK's free
// /api/tts endpoint (Microsoft Edge's neural "read aloud" voices — realistic, needs
// the server and a network path out, e.g. a British male voice by default).
export class Voice {
  constructor({ onFinal, onInterim, onState, onLevel, getToken }) {
    this.onFinal = onFinal; this.onInterim = onInterim; this.onState = onState; this.onLevel = onLevel;
    this.getToken = getToken;
    const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
    this.sttSupported = !!SR;
    this.ttsSupported = 'speechSynthesis' in window;
    this.listening = false; this.speaking = false;
    this.settings = { rate: 1.02, pitch: 0.9, voice_name: '', engine: 'browser', neural_voice: 'en-GB-RyanNeural' };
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

  async listen() {
    if (!this.sttSupported) { this.onState?.('error', 'Speech recognition is not supported in this browser (use Chrome or Edge).'); return; }
    this.stopSpeaking(); // barge-in: talking over SEEK interrupts it
    if (this.listening) { this.rec.stop(); return; }
    try {
      this.rec.start(); this.listening = true; this.onState?.('listening'); this._startMeter();
      // Safety net: some mobile browsers (notably iOS Safari) don't reliably fire `onend` on
      // silence even with continuous=false, leaving the mic stuck "listening" forever with no
      // way out except this. Force a stop if nothing has ended it after a while.
      clearTimeout(this._listenTimeout);
      this._listenTimeout = setTimeout(() => { if (this.listening) this.rec.stop(); }, 12000);
    } catch (e) { this.onState?.('error', String(e)); }
  }
  stopListening() { if (this.listening) this.rec.stop(); }

  // A persistent (never stopped) microphone stream, requested once on first use and kept open
  // for the rest of the page's life. This is not for the level meter — it's the one documented
  // way to get iOS Safari to play subsequent audio (speechSynthesis AND <audio>) through a phone's
  // hardware silent/ringer switch: WebKit only ignores that switch while an input (recording)
  // session is active, so SEEK's voice would otherwise go silent whenever the phone is muted.
  async _ensureMicStream() {
    if (this._micStream?.active) return this._micStream;
    try { this._micStream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch { this._micStream = null; }
    return this._micStream;
  }

  async _startMeter() {
    try {
      const stream = await this._ensureMicStream();
      if (!stream) return;
      this.ctx = new AudioContext();
      const src = this.ctx.createMediaStreamSource(stream);
      this.analyser = this.ctx.createAnalyser(); this.analyser.fftSize = 512; src.connect(this.analyser);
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
    cancelAnimationFrame(this.meterRaf); this.analyser = null;
    this.ctx?.close(); this.ctx = null; // _micStream itself stays open — see _ensureMicStream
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

  speak(md, onDone) {
    const text = Voice.speakable(md); if (!text) return onDone?.();
    this.stopSpeaking();
    if (this.settings.engine === 'neural') return this._speakNeural(text, onDone);
    if (!this.ttsSupported) return onDone?.();
    this._speakBrowser(text, onDone);
  }

  _speakBrowser(text, onDone) {
    const u = new SpeechSynthesisUtterance(text);
    u.voice = this.pickVoice(); u.rate = this.settings.rate; u.pitch = this.settings.pitch;
    u.onstart = () => { this.speaking = true; this.onState?.('speaking'); };
    u.onboundary = () => this.onLevel?.(0.5 + Math.random() * 0.4); // synthetic level: TTS exposes no audio stream
    const end = () => { this.speaking = false; this.onState?.('idle'); onDone?.(); };
    u.onend = end; u.onerror = end;
    speechSynthesis.speak(u);
  }

  async _speakNeural(text, onDone) {
    this.onState?.('speaking');
    try {
      const res = await fetch('/api/tts', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${this.getToken?.() || ''}` },
        body: JSON.stringify({ text, voice: this.settings.neural_voice, rate: this.settings.rate, pitch: this.settings.pitch }),
      });
      if (!res.ok) throw new Error(`tts request failed (${res.status})`);
      const url = URL.createObjectURL(await res.blob());
      const audio = new Audio(url);
      this._neuralAudio = audio;
      this.speaking = true;
      const level = () => { if (!this.speaking) return; this.onLevel?.(0.4 + Math.random() * 0.5); this._neuralRaf = requestAnimationFrame(level); };
      level();
      const end = () => { this.speaking = false; this.onState?.('idle'); URL.revokeObjectURL(url); onDone?.(); };
      audio.onended = end; audio.onerror = end;
      await audio.play();
    } catch (e) {
      console.warn('Neural voice failed, falling back to the browser voice:', e);
      if (this.ttsSupported) this._speakBrowser(text, onDone); else { this.speaking = false; this.onState?.('idle'); onDone?.(); }
    }
  }

  stopSpeaking() {
    if (this._neuralAudio) { this._neuralAudio.pause(); this._neuralAudio = null; cancelAnimationFrame(this._neuralRaf); }
    if (this.ttsSupported && (speechSynthesis.speaking || speechSynthesis.pending)) speechSynthesis.cancel();
    this.speaking = false;
  }
}
