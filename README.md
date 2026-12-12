# Diktate

**Download:** [diktate (zip of the latest code)](https://github.com/handler92-byte/diktate/archive/refs/heads/main.zip) · Windows 10/11 · Python 3.12+

Push-to-talk dictation for Windows. Hold **Ctrl+Shift**, speak, release — the text appears
in whatever window has focus. English and Hebrew, including both in the same sentence.

A self-hosted alternative to subscription dictation apps such as Wispr Flow. No subscription: either fully offline and free, or
pay-per-minute cloud transcription at roughly **$1–3/month** at heavy use.

---

## Quick start

Windows 10 or 11, Python 3.12+. Clone or unzip into a local folder outside OneDrive
(for example `%USERPROFILE%\dev\diktate`), then run `setup.bat`. It creates the virtual
environment, installs everything, checks your keys and starts Diktate. Full steps in
[SETUP.md](SETUP.md). After that:

```bash
.venv\Scripts\python.exe -m diktate --check
```

That prints what is ready and what is missing. Then:

```bash
.venv\Scripts\pythonw.exe run.pyw
```

A microphone icon appears in the system tray. Hold Ctrl+Shift, say something, let go.

To run it with a visible console while you are still trying things out:

```bash
.venv\Scripts\python.exe -m diktate --console
```

---

## Choosing an engine

Diktate ships three, switchable at any time from the tray menu under **Engine**. It uses the
first one available, in this order.

| Engine | Speed | Hebrew + English mixed | Cost | Setup |
|---|---|---|---|---|
| **Soniox** *(active)* | **~60 ms** | Best — one model, no language setting | $0.12/hr of speech | API key |
| **Groq** | ~0.8 s | Weaker — stock Whisper | $0.04/hr | API key |
| **Local** | 6–13 s | Needs a language chosen up front | Free | ~500 MB download |

### Measured latency, end of speech to text on screen

Measured from real use, not estimates:

| Stage | Time |
|---|---|
| Soniox transcription after release | **320–360 ms** |
| Claude cleanup pass | 700–2400 ms |
| Inserting the text | ~70 ms |
| **Total, cleanup on** | **1.5–2.8 s** |
| **Total, cleanup off** | **~0.4 s** |

Because audio streams while you speak, transcription is essentially finished by the time you
let go — that stage no longer scales with how long you talk.

**The cleanup pass is now the entire cost**, roughly four times the transcription itself. It
is what removes filler words and fixes spoken self-corrections ("Tuesday, sorry, Wednesday"
→ "Wednesday"), so it earns its place if you dictate the way people actually speak. If you
tend to speak in clean sentences, set `enabled = false` under `[llm]` in `config.toml` and
dictation drops to about 0.4 s.

For reference, Wispr Flow's own server-side figure was ~314 ms, excluding network and
insertion.

### About the local engine — measured, not estimated

It works today with no signups, and it is genuinely private. But it is **slow on this
laptop**, considerably slower than published figures suggest. Measured on 4.4 seconds of
speech:

| Model | Time | Result |
|---|---|---|
| `base` | 2.5 s | heard "Kubernetes" as "Cabernet's" |
| `small` *(default)* | 6.0 s | "Kubernets" |
| `medium` | 10.2 s | fully correct |
| `large-v3-turbo` | 13.2 s | fully correct |

Two things drive this. The laptop has no NVIDIA GPU — CTranslate2 only supports CPU and
CUDA, so the Intel Arc iGPU sits idle — and Intel's NPU currently hangs on the Whisper Turbo
model. Whisper also pads every clip to 30 seconds internally, so those times are roughly
fixed per dictation no matter how briefly you speak.

**Treat local as an offline fallback, not a daily driver.** For everyday use you want a
cloud key. Change the model in `config.toml` under `[asr.local_fw]` if you would rather trade
speed for accuracy.

### Adding cloud keys

Create accounts at [console.soniox.com](https://console.soniox.com) and
[console.groq.com](https://console.groq.com). Both are pay-as-you-go with a card on file —
no subscription, no minimum. Then set the keys **once**, in PowerShell:

```powershell
setx SONIOX_API_KEY "your-key-here"
```

```powershell
setx GROQ_API_KEY "your-key-here"
```

For the Claude cleanup pass, from [console.anthropic.com](https://console.anthropic.com):

```powershell
setx ANTHROPIC_API_KEY "your-key-here"
```

`setx` writes the value permanently to your user account. **Open a new terminal afterwards** —
existing ones keep the old environment. Then re-run `--check`.

Keys are read from the environment by name and are never written into any config file.

---

## Everyday use

| Action | Keys |
|---|---|
| Dictate | Hold **Ctrl+Shift**, speak, release |
| Hands-free | **Double-tap Ctrl+Shift**, talk without holding, tap again to stop |
| Cancel mid-sentence | **Esc** while still holding |
| Correct the last dictation | **Ctrl+Shift+Z** |

Hands-free mode is for longer stretches where holding the keys is tiring. The overlay stays
red for as long as it is listening, and a single press stops it too. It cuts off after
`max_utterance_s` (default two minutes) so a forgotten session cannot run indefinitely.

Pressing Ctrl+Shift together with any letter is passed through untouched, so `Ctrl+Shift+T`
still reopens a browser tab. A press shorter than 250 ms is ignored as an accidental tap.

---

## Teaching it your vocabulary

This is what Wispr Flow called "learning your voice". It is not voice adaptation — it is a
list of words fed to the speech engine, plus corrections applied afterwards.

If you used Wispr Flow on the same machine, you can import the vocabulary you built there:

```bash
.venv\Scripts\python.exe -m diktate --seed-glossary
```

Edit it from the tray (**Edit vocabulary…**) or directly at
`%USERPROFILE%\.diktate\glossary.jsonl`. One JSON object per line; changes are picked up without
restarting:

```json
{"term": "Bituach Leumi", "aliases": [], "weight": 3.0}
{"term": "marbel.example", "aliases": ["merbil.example"], "weight": 1.1}
```

`term` is the correct spelling, sent to the engine to make it more likely. `aliases` are
misrecognitions replaced automatically afterwards.

**Aliases are validated before use.** An alias that is an ordinary word contained in the term
is rejected — Wispr Flow had learned `drive → onedrive` and `window → windows`, which would
silently rewrite "I need to drive to work". So is an unrelated pair like `Sarah → David`.
Rejected aliases are dropped, but the term itself is kept so it still helps the engine.

---

## Settings

`%USERPROFILE%\.diktate\config.toml`, or **Edit settings…** in the tray. Restart to apply.

The ones worth knowing about:

```toml
[hotkey]
combo = ["ctrl", "shift"]   # ctrl+alt is AltGr on Hebrew layouts — avoid it
min_hold_ms = 250

[audio]
preroll_ms = 600            # captures speech starting before the keys register
always_on = true            # false turns off the permanent mic indicator,
                            # at the cost of clipping your first word

[llm]
enabled = true              # Claude cleanup: punctuation, fillers, capitalisation
timeout_ms = 1200           # on timeout the raw transcript is inserted anyway
skip_apps = ["code.exe", "windowsterminal.exe"]   # never "tidy up" a shell command

[inject]
type_threshold = 25         # at or below this, type instead of paste
force_type = []             # add an app here if pasting misbehaves in it
```

---

## Privacy

Audio is **not** retained (`storage.keep_audio = false`). Screen
contents are never transmitted — the focused app's name is used locally, only to pick an
injection strategy and to skip the cleanup pass in terminals. On the local engine nothing
leaves the machine at all.

Transcripts are stored locally in `%USERPROFILE%\.diktate\diktate.db` so the correction flow and
latency statistics work. Delete that file at any time.

---

## Is it as fast as Wispr Flow?

Every dictation records its own timings, so this is a query rather than an impression:

```bash
.venv\Scripts\python.exe -c "from diktate.learn.store import Store; from diktate.config import DB_PATH; print(Store(DB_PATH).latency_percentiles(7))"
```

Wispr Flow's server-side figure was ~314 ms, plus network and injection.

---

## Which engine handles *your* Hebrew best

Published Hebrew accuracy figures are measured on monolingual Hebrew. Your actual pattern —
Hebrew sentences with English technical terms — is not benchmarked anywhere. The risk is
specific: Hebrew-finetuned models transliterate English into Hebrew letters, turning
"Kubernetes" into "קוברנטיס".

So measure it on your own voice. Record 25 stratified utterances:

```bash
.venv\Scripts\python.exe eval\record.py
```

Then run every engine over them:

```bash
.venv\Scripts\python.exe eval\run.py
```

This writes `eval/report.md` ranking engines by **English-term preservation inside Hebrew
sentences**, which is the number that matters. Plain error rate is misleading here: a model
that transliterates "Kubernetes" into one Hebrew word scores only one substitution, while
being useless for you.

The decision rule is fixed in `eval/score.py` before you see any results, so they cannot be
rationalised after the fact.

---

## Start automatically with Windows

```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut("$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\Diktate.lnk")
$dir = "$env:USERPROFILE\dev\diktate"   # where you put Diktate
$s.TargetPath = "$dir\.venv\Scripts\pythonw.exe"
$s.Arguments = "$dir\run.pyw --quiet-if-running"
$s.WorkingDirectory = $dir
$s.Save()
```

---

## What it costs

```bash
.venv\Scripts\python.exe -m diktate --cost
```

Computes your actual spend from recorded usage and projects a monthly figure. At roughly
600 dictations of 9 seconds each per fortnight, the total is about **$1.20/month** — of
which the Claude cleanup is about two thirds and transcription one third. The cleanup pass
costs more than the speech recognition.

Authoritative balances live at [console.soniox.com](https://console.soniox.com) under Usage,
and [console.anthropic.com/settings/usage](https://console.anthropic.com/settings/usage).
Both are pay-as-you-go: you are charged for what you use, with no monthly minimum, and you
can set a spending cap in either console.

## Limitations

**Windows blocks typing into elevated windows.** If an app is running as administrator and
Diktate is not, the text silently goes nowhere. This is a Windows security boundary, not a
bug. Either dictate elsewhere or start Diktate as administrator too.

**UAC prompts and the lock screen are off limits** to any application, by design.

**Games using DirectInput ignore synthetic keystrokes.** Chat boxes in full-screen games
often will not receive dictated text.

**Password fields will accept dictation.** Nothing stops it, and your spoken password would
be sent to a transcription service. Don't.

**A few apps intercept Ctrl+V.** If pasting misbehaves somewhere, add that executable to
`force_type` in `config.toml`. Diktate also switches to typing on its own after three
failures in the same app.

**Two-minute ceiling per utterance**, so a forgotten hands-free session cannot run
indefinitely. Raise `max_utterance_s` if you dictate long passages.

**Offline means slow.** Without a network connection Diktate falls back to the local model at
6–13 seconds per dictation. It keeps working; it is just not pleasant.

**The live preview shows the raw transcript.** Filler words and self-corrections are cleaned
up in a single pass at the end, so what you see while speaking is pre-correction.

## Maintenance

Very little. Nothing expires and nothing needs updating on a schedule.

- **Watch the first month's spend** with `--cost`, then only if your habits change.
- **Add words as you hit them.** When a name comes out wrong, press **Ctrl+Shift+Z** and fix
  it, or edit `glossary.jsonl` from the tray. Corrections are applied once they have been
  seen twice, and unused entries fade out on their own so the list cannot grow unbounded.
- **Back up `%USERPROFILE%\.diktate\glossary.jsonl`** occasionally. It is the only thing here that
  represents accumulated work.
- **History is text only** and grows by a few kilobytes a month. No audio is stored.
- If Windows or your microphone changes, run `--check`.

## Troubleshooting

**Nothing is typed.** The target window is probably running as administrator; Windows blocks
synthetic input from a normal process into an elevated one. Dictate somewhere else, or start
Diktate elevated too.

**Text goes to the wrong place.** Click into the text box first. Diktate types wherever focus
is at the moment you release the keys.

**The hotkey stops working after a while.** Check `%USERPROFILE%\.diktate\logs\diktate.log`. Windows
silently removes a keyboard hook that blocks for too long; Diktate is built to avoid this, but
the log will show it.

**Pasting misbehaves in one app.** Add its executable to `force_type` in the config. After
three failures Diktate switches that app to typing on its own.

**Hebrew looks reversed.** It is not — Hebrew is right-to-left and the punctuation belongs on
the left. If a Hebrew line *starting with an English word* lays out wrongly, that is the
`rtl_mark` setting, which defaults to `auto` and should already handle it.

---

## Running the tests

```bash
.venv\Scripts\python.exe tests\test_text.py
```

```bash
.venv\Scripts\python.exe tests\test_inject.py
```

```bash
.venv\Scripts\python.exe tests\test_glossary.py
```

```bash
.venv\Scripts\python.exe tests\test_audio.py
```

```bash
.venv\Scripts\python.exe tests\test_e2e.py
```

`test_e2e.py` runs the whole dictation loop against a scripted speech engine, so it needs no
API keys and types nothing into your windows.

---

## Author

Made by Menachem Handler. More of what I build with Claude, including my organization drawn
as a subway map, is on my Claude Explore profile:
[claude.ai/u/menachemhandler](https://claude.ai/u/menachemhandler).

---

## Licence

MIT. See [LICENSE](LICENSE). Diktate is an independent project and is not affiliated with
Wispr Flow or any speech provider it can use.
