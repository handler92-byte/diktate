// Diktate live trial: up to 20 seconds of real dictation in the browser.
// Microphone -> 16 kHz PCM -> Soniox (one-time key from the trial service) -> live text,
// then the transcript goes through Diktate's cleanup rules on the trial service.
(function () {
  var cfg = window.DIKTATE_FORM || {};
  var box = document.getElementById("trial");
  if (!box) return;
  var btn = document.getElementById("try-btn");
  var label = document.getElementById("try-label");
  var status = document.getElementById("try-status");
  var rawEl = document.getElementById("try-raw");
  var cleanEl = document.getElementById("try-clean");
  var ring = box.querySelector(".try-progress");

  var LIMIT_S = 20;
  var RATE = 16000;
  var version = document.body.dataset.version || "a";
  var src = (new URLSearchParams(location.search).get("src") || "direct").toLowerCase().replace(/[^a-z0-9-]/g, "").slice(0, 40) || "direct";
  var S = null;          // the running session
  var holding = false;   // started with Ctrl+Shift, stops when they are released

  function count(name) {
    if (window.goatcounter && window.goatcounter.count) window.goatcounter.count({ path: name + "-" + version + "-" + src, title: name, event: true });
  }
  function setState(st, text) {
    box.dataset.state = st;
    if (text != null) status.innerHTML = text;
    label.textContent = st === "listening" ? "סיום" : st === "done" || st === "error" ? "לנסות שוב" : st === "idle" ? "לחצו ודברו" : "רגע...";
    btn.disabled = st === "starting" || st === "finishing" || st === "cleaning";
  }
  function progress(f) { if (ring) ring.style.strokeDashoffset = String(339.3 * (1 - f)); }
  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function isSpecial(t) { return /^<.*>$/.test(t); }

  var MESSAGES = {
    your_limit: "הגעתם למספר הניסיונות להיום. אפשר <a href=\"#join\">להצטרף לרשימה</a> ולשמוע ראשונים.",
    full_today: "הניסיונות להיום נגמרו. נסו שוב מחר, או <a href=\"#join\">הצטרפו לרשימה</a>.",
    slow_down: "רגע, יותר מדי ניסיונות ברצף. נסו שוב בעוד דקה.",
    mic: "הדפדפן לא קיבל גישה למיקרופון. אשרו את המיקרופון בהגדרות האתר ונסו שוב.",
    nomic: "לא נמצא מיקרופון במכשיר הזה.",
    empty: "לא שמענו כלום. בדקו שהמיקרופון פועל ונסו שוב.",
    off: "הניסיון החי עוד לא פועל. בינתיים אפשר לראות את ההדגמה למעלה.",
    generic: "משהו השתבש בחיבור. נסו שוב בעוד רגע."
  };

  // ---------- start / stop ----------

  function start(byKeys) {
    if (S) return;
    holding = !!byKeys;
    rawEl.textContent = "";
    cleanEl.textContent = "";
    progress(0);
    if (!cfg.trialService) { setState("error", MESSAGES.off); return; }
    if (cfg.trialService === "mock") return mockRun();

    S = { final: "", nonfinal: "", stopped: false, finished: false };
    setState("starting", "מתחבר...");
    count("trial-start");

    var micP = navigator.mediaDevices && navigator.mediaDevices.getUserMedia
      ? navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } })
      : Promise.reject({ name: "NotFoundError" });
    var keyP = fetch(cfg.trialService.replace(/\/$/, "") + "/key", { method: "POST" })
      .then(function (r) { return r.json().then(function (j) { if (!r.ok) throw { code: j.error || "generic" }; return j; }); });

    Promise.all([micP, keyP]).then(function (res) {
      if (!S) { res[0].getTracks().forEach(function (t) { t.stop(); }); return; }
      S.stream = res[0];
      S.token = res[1].token;
      openSocket(res[1].api_key);
      openAudio();
    }).catch(function (e) {
      micP.then(function (st) { st.getTracks().forEach(function (t) { t.stop(); }); }, function () {});
      var code = e && e.code ? e.code : e && (e.name === "NotAllowedError" || e.name === "SecurityError") ? "mic" : e && e.name === "NotFoundError" ? "nomic" : "generic";
      fail(code);
    });
  }

  function openSocket(key) {
    var ws = new WebSocket("wss://stt-rt.soniox.com/transcribe-websocket", ["soniox-api-key", key]);
    ws.binaryType = "arraybuffer";
    S.ws = ws;
    S.queue = [];
    ws.onopen = function () {
      ws.send(JSON.stringify({
        model: "stt-rt-v6",
        audio_format: "pcm_s16le",
        sample_rate: RATE,
        num_channels: 1,
        language_hints: ["he", "en"],
        enable_language_identification: true,
        enable_endpoint_detection: false
      }));
      S.queue.forEach(function (b) { ws.send(b); });
      S.queue = null;
      S.started = Date.now();
      setState("listening", "מקשיב. דברו עכשיו.");
      tick();
      if (S.stopAfterStart) setTimeout(stop, 300);   // the keys were let go while connecting
    };
    ws.onmessage = function (ev) {
      var m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.error_code) { console.warn("speech service", m.error_code, m.error_message); if (S && !S.stopped) fail("generic"); return; }
      var nf = "";
      (m.tokens || []).forEach(function (t) {
        if (isSpecial(t.text)) return;
        if (t.is_final) S.final += t.text; else nf += t.text;
      });
      S.nonfinal = nf;
      rawEl.innerHTML = "";
      rawEl.appendChild(document.createTextNode(S.final));
      if (nf) { var g = document.createElement("span"); g.className = "nf"; g.textContent = nf; rawEl.appendChild(g); }
      if (m.finished) S.finished = true;
    };
    ws.onerror = function () { if (S && !S.stopped) fail("generic"); };
    ws.onclose = function () { if (S) S.finished = true; };
  }

  function openAudio() {
    var Ctx = window.AudioContext || window.webkitAudioContext;
    var ctx = new Ctx();
    var srcNode = ctx.createMediaStreamSource(S.stream);
    var proc = ctx.createScriptProcessor(4096, 1, 1);
    var mute = ctx.createGain();
    mute.gain.value = 0;
    var ratio = ctx.sampleRate / RATE;
    proc.onaudioprocess = function (e) {
      if (!S || S.stopped) return;
      var input = e.inputBuffer.getChannelData(0);
      var outLen = Math.floor(input.length / ratio);
      var out = new Int16Array(outLen);
      for (var i = 0; i < outLen; i++) {
        var a = Math.floor(i * ratio), b = Math.min(input.length, Math.floor((i + 1) * ratio)), sum = 0;
        for (var k = a; k < b; k++) sum += input[k];
        var v = sum / Math.max(1, b - a);
        out[i] = v < 0 ? Math.max(-32768, v * 32768) : Math.min(32767, v * 32767);
      }
      if (S.queue) S.queue.push(out.buffer);
      else if (S.ws && S.ws.readyState === 1) S.ws.send(out.buffer);
    };
    srcNode.connect(proc);
    proc.connect(mute);
    mute.connect(ctx.destination);
    if (ctx.state === "suspended") ctx.resume();
    S.ctx = ctx; S.proc = proc; S.srcNode = srcNode;
  }

  function tick() {
    if (!S || S.stopped) return;
    var f = (Date.now() - S.started) / 1000 / LIMIT_S;
    progress(Math.min(1, f));
    var left = Math.max(0, Math.ceil(LIMIT_S * (1 - f)));
    if (box.dataset.state === "listening") status.textContent = "מקשיב. נשארו " + left + " שניות.";
    if (f >= 1) { stop(); return; }
    requestAnimationFrame(tick);
  }

  function releaseAudio() {
    if (!S) return;
    try { S.proc && S.proc.disconnect(); S.srcNode && S.srcNode.disconnect(); } catch (e) {}
    try { S.ctx && S.ctx.close(); } catch (e) {}
    if (S.stream) S.stream.getTracks().forEach(function (t) { t.stop(); });
  }

  function stop() {
    if (!S || S.stopped || box.dataset.state !== "listening") return;
    S.stopped = true;
    holding = false;
    setState("finishing", "מסיים לשמוע...");
    // Keep the microphone a moment longer so the last word is not cut, then end the stream.
    var s = S;
    wait(250).then(function () {
      releaseAudio();
      try { if (s.ws.readyState === 1) s.ws.send(""); } catch (e) {}
      var t0 = Date.now();
      return (function waitFinished() {
        if (s.finished || Date.now() - t0 > 4000) return Promise.resolve();
        return wait(80).then(waitFinished);
      })();
    }).then(function () {
      try { s.ws.close(); } catch (e) {}
      var raw = (s.final + s.nonfinal).trim();
      rawEl.textContent = raw;
      if (!raw) { S = null; setState("error", MESSAGES.empty); return; }
      return cleanUp(raw, s.token);
    });
  }

  function cleanUp(raw, token) {
    setState("cleaning", "מנקה ומקליד...");
    return fetch(cfg.trialService.replace(/\/$/, "") + "/clean", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: raw, token: token })
    }).then(function (r) { return r.json(); }).then(function (j) {
      typeOut(j.text || raw);
    }).catch(function () { typeOut(raw); });
  }

  function typeOut(text) {
    cleanEl.textContent = "";
    var parts = text.split(/(\s+)/), i = 0;
    (function next() {
      if (i >= parts.length) {
        S = null;
        setState("done", "ככה זה נראה בכל תוכנה במחשב. <a href=\"#join\">להצטרף לרשימת ההמתנה</a>");
        count("trial-done");
        return;
      }
      cleanEl.textContent += parts[i++];
      setTimeout(next, 18);
    })();
  }

  function fail(code) {
    if (S) { S.stopped = true; releaseAudio(); try { S.ws && S.ws.close(); } catch (e) {} }
    S = null;
    holding = false;
    progress(0);
    setState("error", MESSAGES[code] || MESSAGES.generic);
  }

  // ---------- a rehearsal without the service, for local previews only ----------
  function mockRun() {
    var d = {};
    try { d = JSON.parse(document.getElementById("mock-data").textContent); } catch (e) {}
    var words = (d.raw || "").split(" "), i = 0, t0 = Date.now();
    S = { mock: true };
    setState("listening", "מקשיב (הדגמה מקומית).");
    (function step() {
      progress(Math.min(1, (Date.now() - t0) / (words.length * 220)));
      if (i < words.length) { rawEl.textContent = words.slice(0, ++i).join(" "); setTimeout(step, 220); return; }
      setState("cleaning", "מנקה ומקליד...");
      setTimeout(function () {
        var tmp = document.createElement("div");
        tmp.innerHTML = (d.clean || []).filter(function (p) { return p !== "<br>"; }).join(" ");
        typeOut(tmp.textContent);
      }, 700);
    })();
  }

  // ---------- controls ----------

  btn.addEventListener("click", function () {
    if (box.dataset.state === "listening") stop();
    else if (!S) start(false);
  });

  function trialInView() {
    var r = box.getBoundingClientRect();
    return r.top < window.innerHeight * 0.85 && r.bottom > window.innerHeight * 0.15;
  }
  document.addEventListener("keydown", function (e) {
    if (e.repeat || !(e.ctrlKey && e.shiftKey) || (e.key !== "Control" && e.key !== "Shift")) return;
    if (S || !trialInView()) return;
    e.preventDefault();
    start(true);
  });
  document.addEventListener("keyup", function (e) {
    if (!holding || (e.key !== "Control" && e.key !== "Shift")) return;
    if (box.dataset.state === "listening") stop();
    else if (box.dataset.state === "starting") { holding = false; S && (S.stopAfterStart = true); }
  });

  setState("idle");
})();
