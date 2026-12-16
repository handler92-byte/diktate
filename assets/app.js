// Diktate landing page: hero demo animation, waitlist form, channel tag, visitor counter.
(function () {
  var cfg = window.DIKTATE_FORM || { formAction: "", entries: {}, goatcounter: "" };
  var version = document.body.dataset.version || "a";

  // Channel tag from the link, e.g. ?src=linkedin. Letters, digits and dashes only.
  var src = (new URLSearchParams(location.search).get("src") || "direct").toLowerCase().replace(/[^a-z0-9-]/g, "").slice(0, 40) || "direct";

  // ---------- Visitor counter (GoatCounter, no cookies). Off until config.js names the site code. ----------
  function count(path, title) {
    if (window.goatcounter && window.goatcounter.count) window.goatcounter.count({ path: path, title: title, event: true });
  }
  if (cfg.goatcounter) {
    var gc = document.createElement("script");
    gc.async = true;
    gc.src = "https://gc.zgo.at/count.js";
    gc.dataset.goatcounter = "https://" + cfg.goatcounter + ".goatcounter.com/count";
    gc.onload = function () { count("visit-" + version + "-" + src, "visit"); };
    document.head.appendChild(gc);
  }

  // ---------- Hero demo: keys go down, words stream into the live strip, release, clean text lands. ----------
  var data = {};
  try { data = JSON.parse(document.getElementById("mock-data").textContent); } catch (e) { data = {}; }
  var pill = document.getElementById("pill");
  var raw = document.getElementById("raw");
  var typed = document.getElementById("typed");
  var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var idleText = raw ? raw.textContent : "";

  function showClean(all) {
    typed.innerHTML = "";
    (data.clean || []).forEach(function (piece, i) {
      if (piece === "<br>") { typed.appendChild(document.createElement("br")); return; }
      var s = document.createElement("span");
      s.className = all ? "" : "w";
      if (!all) s.style.animationDelay = (i * 0.07) + "s";
      s.innerHTML = piece + " ";
      typed.appendChild(s);
    });
  }

  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }

  var first = true;
  function loop() {
    var words = (data.raw || "").split(" ");
    raw.textContent = idleText;
    pill.classList.remove("on");
    wait(first ? 700 : 1600)
      .then(function () { first = false; typed.innerHTML = ""; pill.classList.add("on"); raw.textContent = ""; return wait(450); })
      .then(function () {
        // The strip shows the last few words heard, like the real live preview.
        return words.reduce(function (p, w, i) {
          return p.then(function () { raw.textContent = words.slice(Math.max(0, i - 4), i + 1).join(" "); return wait(210); });
        }, Promise.resolve());
      })
      .then(function () { return wait(350); })
      .then(function () { pill.classList.remove("on"); raw.textContent = "מנקה ומקליד..."; return wait(900); })
      .then(function () { raw.textContent = "נכתב."; showClean(false); return wait(6500); })
      .then(loop);
  }

  if (pill && raw && typed && data.clean) {
    if (reduced) { showClean(true); raw.textContent = "נכתב."; }
    else loop();
  }

  // ---------- Waitlist form ----------
  var form = document.getElementById("waitlist");
  var msg = document.getElementById("form-msg");
  if (!form) return;
  form.elements.src.value = src;

  function say(text, kind) { msg.textContent = text; msg.className = "form-msg " + (kind || ""); }

  function radio(n) { var r = form.querySelector('input[name="' + n + '"]:checked'); return r ? r.value : ""; }

  function collect() {
    var f = form.elements;
    var writes = Array.prototype.filter.call(form.querySelectorAll('input[name="writes"]'), function (c) { return c.checked; })
      .map(function (c) { return c.value; });
    return {
      name: f.name.value.trim(),
      email: f.email.value.trim(),
      phone: f.phone.value.trim(),
      writes: writes,
      uses: radio("uses"),
      device: radio("device"),
      pay: radio("pay"),
      consent: f.consent.checked ? "כן" : "",
      version: f.version.value,
      src: f.src.value
    };
  }

  function check(d) {
    form.querySelectorAll(".invalid").forEach(function (el) { el.classList.remove("invalid"); });
    var bad = [];
    if (!d.name) bad.push(form.elements.name.closest("label"));
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(d.email)) bad.push(form.elements.email.closest("label"));
    ["uses", "device", "pay"].forEach(function (n) {
      if (!d[n]) bad.push(form.querySelector('input[name="' + n + '"]').closest("fieldset"));
    });
    if (!d.consent) bad.push(form.elements.consent.closest("label"));
    bad.forEach(function (el) { el.classList.add("invalid"); });
    return bad;
  }

  form.addEventListener("change", function (e) {
    var holder = e.target.closest(".invalid");
    if (holder) holder.classList.remove("invalid");
  });

  form.addEventListener("submit", function (e) {
    e.preventDefault();
    var d = collect();
    var bad = check(d);
    if (bad.length) {
      say("חסרים כמה פרטים, הם מסומנים באדום.", "err");
      bad[0].scrollIntoView({ behavior: reduced ? "auto" : "smooth", block: "center" });
      return;
    }

    if (!cfg.formAction) {
      console.info("[test mode] sign-up not sent:", d);
      say("מצב בדיקה: הטופס תקין, אבל עדיין לא מחובר. שום דבר לא נשלח.", "ok");
      return;
    }

    var body = new URLSearchParams();
    Object.keys(cfg.entries).forEach(function (k) {
      var id = cfg.entries[k];
      if (!id) return;
      var v = d[k];
      if (Array.isArray(v)) v = v.join(", ");
      if (v) body.append(id, v);
    });

    var btn = form.querySelector("button");
    btn.disabled = true;
    say("שולח...", "");
    fetch(cfg.formAction, { method: "POST", mode: "no-cors", body: body })
      .then(function () {
        form.reset();
        form.elements.src.value = src;
        say("נרשמתם. נעדכן אתכם ראשונים.", "ok");
        count("signup-" + d.version + "-" + d.src + "-pay-" + d.pay, "signup");
      })
      .catch(function () { say("משהו השתבש בשליחה. אפשר לנסות שוב בעוד רגע.", "err"); })
      .then(function () { btn.disabled = false; });
  });
})();

// Demo video: plays (muted) when half of it is on screen, pauses when it leaves.
// Visitors who asked for reduced motion get the poster and the play button only.
(function () {
  var v = document.getElementById("demo-video");
  if (!v) return;
  // Phones get the portrait cut (same story, bigger text).
  if (window.matchMedia && window.matchMedia("(max-width: 640px)").matches) {
    v.poster = "../assets/demo-mobile.jpg";
    v.src = "../assets/demo-mobile.mp4";
    if (v.parentNode) v.parentNode.classList.add("portrait");
  }
  if (!("IntersectionObserver" in window)) return;
  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  var started = false;
  new IntersectionObserver(function (entries) {
    entries.forEach(function (e) {
      if (e.isIntersecting) {
        if (!started) { started = true; v.preload = "auto"; }
        var p = v.play();
        if (p && p.catch) p.catch(function () {});
      } else if (!v.paused) {
        v.pause();
      }
    });
  }, { threshold: 0.5 }).observe(v);
})();
