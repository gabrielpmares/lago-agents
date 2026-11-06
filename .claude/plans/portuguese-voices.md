# Portuguese voices in the Voice list

## Request
Gabriel can't find the Portuguese voices in Settings (Talk to Lago page → "Settings: Model, Voice,
Quiet Hours" → Voice section). The Voice dropdown lists ~30 English Kokoro voices, Edge Ryan/Andrew/Ava,
and Piper "Cadu (Portuguese, offline)" only when its model is downloaded. Kokoro's pt voices
(pm_alex, pm_santa, pf_dora) are reachable only indirectly, through the Language setting.

## User story
As Gabriel, I open Settings and see every Portuguese voice the app can speak in the Voice list,
clearly labelled; I press Test on each and hear Portuguese. English voices are hidden by default
but one click brings them back.

### Acceptance criteria
1. The Voice dropdown lists, labelled with name, country and online/offline:
   - Kokoro: Alex, Santa, Dora (Portugal and Brazil pronunciation as separate entries is fine but
     not required; pick the simplest that speaks correctly), e.g. "Alex (Portugal, offline)".
   - Piper: "Cadu (Brazil, offline)".
   - Edge (online, verified against `edge-tts --list-voices` on 2026-10-28):
     pt-PT-DuarteNeural (Duarte, m), pt-PT-RaquelNeural (Raquel, f), pt-BR-AntonioNeural (Antonio, m),
     pt-BR-FranciscaNeural (Francisca, f), pt-BR-ThalitaMultilingualNeural (Thalita, f).
2. Portuguese voices come first. Non-Portuguese voices are hidden by a "Portuguese voices only"
   checkbox (or equivalent toggle) next to the Voice field, on by default; unticking it shows all
   voices again. Nothing is deleted; the currently saved voice always stays selectable even when
   it is hidden by the filter (so English setups don't break). The Fallback dropdown gets the
   same filter and includes the offline pt voices.
3. Choosing a Portuguese voice and pressing Test speaks a Portuguese sentence in that voice
   (not English text read by a Portuguese voice, and not silently replaced by another voice).
4. Real announcements with a Portuguese voice chosen are in Portuguese too: when the user picks a
   Portuguese voice while Language is English, the Language select switches to the matching
   pt-pt / pt-br (UI only; the user can still change it). With a language set, a voice that
   already speaks that language is kept (voice.py currently replaces every voice with a Kokoro
   one when a language is set — keep that replacement for voices NOT in the language).
5. Voice effects apply to the new voices wherever speak.py already applies them to that engine
   (Kokoro, Edge; check Piper — if the effects pipeline works on Piper's wav too, keep it on).
6. The English default (kokoro:bm_george, fallback kokoro:bm_lewis), persona voices and
   languages.voice_for keep working unchanged.
7. If Cadu's model is missing, it is offered the same way Kokoro is: the existing "Install voices"
   callout (voice_setup.installed() already checks PIPER_FILES — verify it, don't duplicate it).

### Out of scope
Deleting any voice files or models; speech-to-text (do NOT touch lago/transcribe.py or
lago/listen.py, another task is on them); any other UI change; restarting the running app.

## ADR (Conductor's design — keep it small, match the surrounding style)
- lago/voice.py: add the Portuguese voices as data. Kokoro ids use the existing "@lang" form
  speak.py understands (`kokoro:pm_alex@pt`, see speak.kokoro and languages.LANGUAGES "kokoro"
  codes: pt-pt → "pt", pt-br → "pt-br"). Add EDGE pt entries; relabel PIPER Cadu "(Brazil, offline)".
  Give each entry in voices() a `"language"` field ("pt-pt", "pt-br" or "" for English) — derive it
  from the id rather than a second table where clean. Order: Portuguese first.
- lago/voice.py speak path (~line 466): with a language chosen, keep `chosen` when it already
  speaks that language (same pt family is acceptable: a pt-BR voice with pt-pt chosen may be kept
  or replaced — choose and note it). Make sure the test phrase / announcement text comes from
  languages.text for the chosen language (already the case once Language is set).
- lago/api.py test_voice: if the settings' voice is Portuguese but language is English, test with
  that voice's language so Test speaks Portuguese.
- lago/languages.py: woman()/voice_for must classify the new ids correctly (pf_ / Raquel /
  Francisca / Thalita are women).
- lago/ui/app.js settings dialog (~line 6050): "Portuguese voices only" checkbox, filtering both
  Voice and Fallback selects by `o.language`; keep the current selection visible; on choosing a pt
  voice while Language is English, set the language select to that voice's language. Persist the
  checkbox in voice settings (e.g. `pt_only`, default true, in DEFAULTS) or localStorage — the
  simplest that fits how the dialog saves.
- Tests: extend the existing tests (tests/ — see test_voice_setup.py and any voice tests) for
  voices() ordering/labels/language field and the "keep a voice already in the language" rule.

## Verification the implementer must do
- Run the test suite touched.
- For each new voice, synthesize a Portuguese sentence to a file with speak.py `--out` (do NOT
  play audio aloud, do NOT restart the app) using ~/.local/share/lago-agents/tts/bin/python, with
  and without an effect (e.g. retro-computer); confirm a non-empty audio file each time. Optionally
  transcribe with faster-whisper from that venv (reading only, not editing transcribe.py) to confirm
  it's Portuguese.
- Work on branch `feat/portuguese-voices` from main; commit there. Do not push. No Claude
  co-author/footer lines in commit messages.

## Implementation Summary
- Strategy used: single-agent. Branch `feat/portuguese-voices`, commit `3f19455` (not pushed, no co-author/footer).
- Files changed: lago/voice.py, lago/languages.py, lago/api.py, lago/ui/app.js, tests/test_portuguese_voices.py (new).
  Untouched: lago/speak.py (effects already apply to Piper: `finish()` resamples to 24 kHz first), lago/transcribe.py, lago/listen.py, lago/voice_setup.py.
- What was implemented:
  - voice.py: Edge Duarte/Raquel (Portugal, online), Antonio/Francisca/Thalita (Brazil, online); Kokoro `kokoro:pm_alex@pt`,
    `pm_santa@pt`, `pf_dora@pt` as "Alex/Santa/Dora (Portugal, offline)"; Cadu relabelled "Cadu (Brazil, offline)".
    `voices()` gives every entry a `language` (derived from the id) and sorts Portuguese first. `DEFAULTS["pt_only"] = True`.
    `say()`: with a language set, a voice that already speaks it is kept, and its fallback becomes a Kokoro voice in that language
    when the saved fallback doesn't speak it. A voice that isn't installed is now stood in for by one of the same sex *and language*
    (without this, the new order would have made Duarte read English for a missing George).
  - languages.py: `of(voice_id)` → "pt-pt" / "pt-br" / "" from the id; Raquel, Francisca, Thalita added to WOMEN;
    `voice_for` ignores the "@lang" suffix when matching the speaker, so Dora@pt with pt-br becomes Dora@pt-br.
  - api.py: `test_voice` uses the voice's own language when Language is English, and builds the phrase from the dialog's
    settings (not only the saved ones); `save_voice` keeps `pt_only` as a bool.
  - app.js: "Portuguese voices only" switch above the Voice row; filters Voice and "When it's offline" by `o.language`,
    the chosen voice always stays listed; picking a voice in another language sets the Language select to it.
- Pt family decision: pt-PT vs pt-BR is exact. A Kokoro pt voice with the other variant gets the same speaker re-accented
  (Dora@pt → Dora@pt-br); an Edge/Piper voice of the other variant is replaced by Kokoro, as before. In the UI, picking
  Cadu while Language is pt-pt switches it to pt-br, so the voice isn't silently swapped.
- Sanity checks: `python3 -m unittest discover -s tests` → 404 tests OK (1 skipped); `node --check lago/ui/app.js` OK.
- Install callout (criterion 6): `voice_setup.installed()` already requires every PIPER_FILES model (pt_BR-cadu-medium), so a
  missing Cadu shows the existing Install voices callout. Verified by reading it, nothing duplicated.
- Verification per voice (speak.py --out, "Olá Gabriel, uma etapa do trabalho na loja está feita.", nothing played; Whisper base
  detected language, no effect / retro-computer):
  | Voice | Size (no effect / retro) | Whisper |
  |---|---|---|
  | kokoro:pm_alex@pt | 27.6 KB / 26.8 KB, 3.1 s | pt 0.56 / 0.98 |
  | kokoro:pm_santa@pt | 26.9 KB / 27.8 KB, 3.2 s | pt 0.80 / 0.60 |
  | kokoro:pf_dora@pt | 26.9 KB / 26.5 KB, 3.0 s | pt 0.91 / 0.92 |
  | piper:pt_BR-cadu-medium | 38.5 KB / 35.3 KB, 4.3 s | pt 0.99 / 0.99 |
  | edge:pt-PT-DuarteNeural | 29.9 KB / 29.1 KB, 3.8 s | pt 1.00 / 0.97 |
  | edge:pt-PT-RaquelNeural | 33.1 KB / 33.2 KB, 4.3 s | pt 0.99 / 0.97 |
  | edge:pt-BR-AntonioNeural | 36.7 KB / 35.6 KB, 4.4 s | pt 0.99 / 0.99 |
  | edge:pt-BR-FranciscaNeural | 34.0 KB / 33.2 KB, 4.2 s | pt 0.99 / 0.99 |
  | edge:pt-BR-ThalitaMultilingualNeural | 29.0 KB / 29.9 KB, 3.5 s | pt 0.99 / 0.98 |
- Restart: yes. The running app has the old voice.py/api.py/languages.py imported and the old app.js loaded, so the new list and switch
  appear after the user restarts Lago Agents (not done here). speak.py runs fresh for each announcement anyway.
- Undo: `git switch main` (the branch stays unmerged), or after merging `git revert 3f19455`. No data or settings are migrated;
  a saved `pt_only` key is harmless to old code (save_voice drops unknown keys).
- Deviations from ADR: the language auto-switch fires whenever the picked voice's language differs from the Language select
  (not only when it is English), so Cadu with pt-pt doesn't get swapped silently. The stand-in rule in `say()` (same sex and
  language) was added because the new ordering would otherwise have broken English setups.
- Ready for QA: YES
- Skipped / not checked: the UI wasn't clicked through in the running app (no restart allowed), and WebKit rendering of the switch
  wasn't screenshotted. Whisper's own decoder fails with the installed PyAV (`metadata_errors`), so the audio was decoded with ffmpeg;
  that's the venv's issue, not this change, but transcribe.py may hit it too (task #41).
