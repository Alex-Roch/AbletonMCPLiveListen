# Ableton MCP Live Listen (AMLL) • listening log

## A plug-in-heavy song

Live 12.4 Suite on Windows, 2026-12-21, on the working copy of a 34-track song with 609 Arrangement clips and 4,918 top-level device controls. An agent's remix had been stopped by `Incomplete Live batch` on every edit. No audio was judged by ear here.

Two causes, both fixed:

- **Too many controls.** The Remote Script remembers 4,096 object IDs and drops the oldest. A scan listed every control with an ID, so it pushed out the tracks and clips it still had to read. Scans now list controls without IDs. Cleanup had the same problem and reported `CheckFailed`.
- **A control moving by itself.** A Max LFO switched a rack's Chain Selector between 0 and 89 about once a second, with Live stopped. Any two scans could differ, so rollbacks were refused. Live marks such controls as disabled. AMLL now ignores their value and still checks their name, state and everything else.

| Check on the song | Write | Rollback |
|---|---|---|
| Tempo 120 to 160 | 2.70 s | 3.47 s |
| Switch one device off | 2.49 s | 3.81 s |
| Tempo, device, 4 mutes, 3 volumes and a new Drum Rack part | 9.77 s | 5.15 s |
| MIDI phrase on an existing piano | 2.91 s | 3.99 s |
| Clone the track carrying the LFO | 4.99 s | 5.26 s |
| Two volumes compared over two bars, both captures included | 24.86 s | 6.30 s |
| Bars 17-24 of every track to bars 41-48, five edge-crossing clips left out | 18.98 s | 12.88 s |

A full scan took 1.12 s. After each rollback a scan matched the one taken before it. The added Echo targets were matched to the saved file by tag, range and value. No Echo automation has been written in Live yet.

- **Clips that remember an older tempo.** Unwarped clips placed before a tempo change can store an end past the point where they stop in the Arrangement. Live trims it in a copy, which first made section copies fail. AMLL now accepts a different end only if both ends lie past the last audible sample, allowing for transposition. A trimmed untransposed clip and a trimmed transposed clip each matched their source at a correlation of 1.0000 with no offset.
- **Clips crossing a section edge.** Five of them stopped the copy one at a time. The refusal now lists them all, and `"crossing":"skip"` copies the rest.

## Held plans, section copies and displayed values

Live 12.4 Suite on Windows, 2026-12-21, on a fresh copy of the 20-track group test Set at 132 BPM. This was a check of behaviour and timing, not of music. No audio was judged by ear. After each batch was rolled back, a scan of the Set matched the scan taken before it.

| Same 15 steps (2 mutes, 2 Operators with 8 clips and 512 notes, 4 mixer values, Reverb) | Before (b3642d6) | After |
|---|---|---|
| Write | 18.31 s, 716 requests | 8.25 s, 332 requests |
| Rollback | 13.11 s, 518 requests | 5.43 s, 228 requests |

- **Copy.** Bars 1-8 of 14 tracks to bars 33-48, 36 clips including audio, Serum racks, a nested group and a frozen track: 6.58 s to write, 4.04 s to roll back.
- **Sound of a copy.** Two bars recorded solo from the source and the copy correlated at 1.0000 with equal level, for the frozen Operator track and for the audio track.
- **Displayed values.** 306 of 316 values tried on Transient Shaper, Pro-Q 4, Utility, EQ Eight, Operator and a Serum rack read back exactly. Four differed only in form (`-40` and `-40.0`). Six were refused: the Transient Shaper's Off/On switch (fixed since), Utility's Mid/Side Balance and Operator's Ae Retrig. Those last two still need raw values.
- **Mix comparison.** Volume from its current level to -14 dB over two bars took 12.26 s including both captures. `measure(ticket=...)` took 0.24 s and reported -0.66 LUFS.
- **Outside change.** A fader moved by other means after the first step was reported by track name at the final check. The batch stopped and left everything for inspection.

Live behaviour found here and now handled:

- Copies of unwarped audio come back with loop times about 1e-7 s off.
- Placing a clip against an unwarped clip can move that clip's stored end by one floating-point step.
- Clips on frozen tracks can be copied with `duplicate_clip_to_arrangement`.
- Group tracks refuse to list Arrangement clips.

## External recordings and modulation on parallel Serum effects

Live 12.4 Suite, Serum 2.0.23, 132 BPM study copy. I heard the opening eight bars (02e1b8b9) and wanted a pickup into bar 5 that left space for the rim and glass replies. I used two locally synthesized external stereo AIFFs at 48 kHz. Each comparison used identical MIDI within the pair, bars 3–4 with a bar of pre-roll. I heard all twelve takes through native audio. Times after capture include tool overhead from the last audio delivery to the decision.

| Edit | A / B take IDs | Capture seconds A / B | B minus A | Decision seconds | Listening decision |
|---|---|---|---|---|---|
| Two delays at 110 and 340 ms, velocity to bus 2 wet only | a15fc660 / 201a9966 | 7.058 / 7.054 | −0.100 dB | 13.853 | Revert, high. A late echo behind the rim competed with the upper reply. |
| First 800 ms of a C4 tine as a sample vs 32-frame harmonic table | 55bcf780 / 320a2e74 | 7.031 / 7.059 | +0.724 dB | 13.974 | Refine, high. The mallet attack in A fell away. B sustained like a reed over the reply. |
| Same import through granular vs spectral | 23d86bcc / dca29ae6 | 7.074 / 6.927 | +2.925 dB | 10.362 | Revert, high. A almost disappeared. B sounded like a much louder hollow knock at these levels. |
| Single sample vs C4 and G3 multisample | 644da50a / 370c3ad1 | 7.106 / 7.038 | +1.721 dB | 17.870 | Refine, high. Rounder lower pair, but the phrase dominated the rim. Shorten the line. |
| Two strokes in bar 4, static returns vs velocity to hall decay and LFO 1 to chorus wet | fb55cdca / 66b1fb35 | 7.157 / 7.122 | −0.003 dB | 14.210 | Refine, low. The placement worked. I could not reliably distinguish the tails. |
| Repeat at master 0.30 with decay modulation 36, chorus modulation 58, sends 68/52 | 51450952 / 4fb479fb | 7.039 / 7.294 | +0.004 dB | 14.851 | Keep, medium. Replayed B then A. A faint wash in B connected the two strokes without adding a distinct echo. |

All pairs aligned at zero frames with no full-scale samples. Level differences are for the mix. Raw-level engine comparisons include differences in gain. The upstream reader hit transient Windows file-open errors. AMLL recovered the finalized recordings. Rollback verified for the first five pairs. On the eight-bar follow-up (9b974c22, 16.376 s capture, peak 0.381), the pickup left the next reed entrance clear. Saved track 19 (zero-based) matched Tine Trail on 51 controls with no reported module differences. The original Set hash was unchanged.

## Custom table, sampled engines and parallel routing

Live 12.4 Suite, Serum 2.0.23, 132 BPM study copy. I heard 7b53bae7 before the edits. Preserve the gaps around the rim and upper glass replies. All ten pairs reached the model as audio, using identical MIDI within each pair, with one bar of pre-roll. The timing column after capture shows seconds from last audio delivery to decision, including tool overhead.

| Bars and edit | A / B take IDs | Capture seconds A / B | B minus A | Decision seconds | Listening decision |
|---|---|---|---|---|---|
| 7–8, saw to 64-cycle additive table | ba23d6ea / 336d807b | 7.171 / 7.072 | +0.014 dB | 14.293 | Refine, high. B has a clearer flute-like centre with a whistling edge. |
| 7–8, delay below 950 Hz | 6948bef7 / edf9db9b | 7.075 / 7.046 | +0.007 dB | 21.534 | Revert, high. Chirp and low note sounded staggered. |
| 7–8, parallel hall and tap, sends 23/17 | 89695f13 / 3b94681e | 7.325 / 7.110 | 0.000 dB | 18.545 | Refine, low. No reliable audible difference. |
| 7–8, same comparison at 78/72 | 15122362 / 6f367b1e | 7.085 / 7.133 | +0.130 dB | 11.467 | Refine, high. Clearer space but the echo covered the reply. |
| 7–8, custom table vs granular piano | bca124cd / 3286c2c9 | 7.103 / 7.029 | −0.228 dB | 12.588 | Refine, medium. A faint flutter almost disappeared behind the rim. |
| 7–8, granular vs spectral on the same piano | 2a188728 / fcfb392c | 7.050 / 7.080 | +0.897 dB | 19.666 | Refine, high. Spectral attack sounded like a loud wooden knock. This was a raw-level comparison. |
| 7–8, table vs table with quieter sampled voices | 7071380a / a9b4f9f0 | 7.025 / 7.000 | +0.137 dB | 17.242 | Refine, medium. Softer wooden edge and a little air. |
| 7–8, upper-band chorus plus parallel hall and grain chorus | fdc2905c / 18c047ed | 7.069 / 6.991 | +0.021 dB | 11.197 | Keep, medium. Wider bloom with clear note endings and no extra tap. |
| 3–4, side-only delay | c53dbb45 / dc63bb45 | 7.152 / 7.218 | +0.001 dB | 12.770 | Revert, low. Subtle tail change, no clear musical preference. |
| 3–4, delay in 490–1,250 Hz middle band | ccfea1d7 / c055439a | 7.028 / 7.048 | 0.000 dB | 15.120 | Revert, medium. A little extra ring added too little here. |

All ten comparisons measured zero lag and no full-scale samples. The 200 ms split probes shifted the fundamental in the low branch and the third harmonic in the middle branch. In a 130 ms attack window, the mid/side probe left mid RMS at −19.29 dBFS and changed side RMS from −33.22 to −50.65 dBFS. Each discarded trial passed inverse verification. AMLL recovered the finished recordings after transient Windows file-open errors.

I heard the eight-bar result on 02e1b8b9 (16.294 s capture). The new voice answers Lantern Room in bars 7–8. The saved copy has 19 tracks, including Mist Canopy at index 18. All 52 comparable controls, the custom table path, both sample engines, 1,200 Hz crossover, effects and parallel sends matched on readback after the diagnostic trials. The source Set checksum remained unchanged.

## Serum 2 modules and effects

Live 12.4 Suite and Serum 2.0.23 VST3, 132 BPM study copy on Windows. I heard eight bars on 4174854a before designing a lower response. Preserve the gaps around the glass motif and rim. Both sides of each comparison used the same four MIDI notes on separate racks with one bar of pre-roll. Native audio reached the model for all ten takes. The last timing column measures from the final audio delivery to the decision, including tool overhead.

| Bars and change | A / B take IDs | Capture seconds A / B | B minus A | Decision seconds | Listening decision |
|---|---|---|---|---|---|
| 5–6, default saw to Piano wavetable | 9ac6b048 / d0914050 | 6.988 / 6.948 | +0.128 dB | 14.602 | Refine, high confidence. The hollow mallet tone separated the answer from the opening reed but felt static. |
| 5–6, LFO 1 to filter 1 cutoff, amount 32 | 4955f897 / 41120b25 | 6.956 / 7.101 | −0.106 dB | 16.291 | Refine, high confidence. The vowel-like swell leaned late against the snare. |
| 5–6, four-point eighth-note LFO | febc1a44 / a5f99d7d | 7.048 / 7.046 | +0.029 dB | 11.857 | Refine, high confidence. Two pulses articulated the longer notes. Retain the contour and try some depth. |
| 5–6, chorus into short hall | e5afe1d0 / 2b16b0d6 | 6.931 / 7.158 | −0.077 dB | 12.892 | Keep, medium confidence. A faint halo put the answer behind the bell without losing the separate pulses. |
| 3–4, dry pulses vs overdrive, EQ and 227 ms delay with velocity routed to wet | 0b9be31e / 2c3e76aa | 7.020 / 7.188 | −0.231 dB | 10.439 | Revert, high confidence. The echo intruded on the glass reply. This was a chain comparison. Individual contributions were not isolated. |

Every pair measured zero lag and no full-scale samples. AMLL recovered each completed recording after upstream Windows file-open errors. Refine and revert verified removal of the trial tracks. The final eight bars on bad14a9a took 15.908 seconds to capture. The saved study retained Lantern Room on track index 17, leaving bars 7–8 open. All 52 comparable base values agreed. The stored table path, filter route, LFO curve, rate, chorus and hall matched the patch. The source checksum was unchanged. No audio, preset or Live project files are distributed.

## Serum 2 sound design

Live 12.4 Suite, Serum 2.0.23 VST3 and the protected 132 BPM study copy on Windows. I heard the opening eight bars as native audio on b4a99d33. Preserve the high glass motif and the space around the rim. For each pair AMLL played the same four MIDI notes on two separate racks through the mix. Both takes reached the model. Times below separate capture from the interval between the last audio delivery and the decision, which includes tool overhead.

| Bars and comparison | A / B take IDs | Capture seconds A / B | B minus A | Decision seconds | Decision |
|---|---|---|---|---|---|
| 1–2, original three-voice reed, release 1.25 s vs 105 ms | d21c497d / ff21dbdf | 4.990 / 4.831 | −0.022 dB | 9.441 | Refine, low confidence. A faint buzz lingered on A but both voices were too buried to choose. Verified rollback. |
| 1–2, same release test, both master values raised from 0.29 to 0.5 | dc140ec7 / 060a1a62 | 4.759 / 4.860 | −0.063 dB | 8.139 | Keep B, medium confidence. A ran into the high replies in bar two. B bounced twice and left the last rim clear. |
| 3–4, factory Droplet Vibes vs a copy with GLASS at 100, one bar of pre-roll | 767880d9 / 685aa2da | 6.626 / 6.485 | +0.012 dB | 9.445 | Revert, medium confidence. B added a metallic ping to the second pair that competed with the higher bell. Verified removal of the trial. |
| 5–6, fresh Codex client, Reed Flicker vs filter cutoff 0.63 → 0.92, one bar of pre-roll | 07695ed7 / 9339fc76 | 6.636 / 6.564 | −0.008 dB | 7.077 | Revert, high confidence. The second pair on B sounded brassy and drew attention away from the upper ping. Verified rollback left the space open. |

All pairs measured zero lag and zero full-scale samples. The upstream reader reported transient Windows file-open errors. AMLL recovered the finished recordings and delivered audio for every comparison. The final eight bars on 60bc2244 took 15.748 s to capture. The new opening replies dropped out cleanly after bar two. The saved copy retained the editable Reed Flicker rack and MIDI on track index 16. All 52 comparable control values agreed with the patch. Comparing the saved sound with its long-release parent identified only the release difference. This comparison includes default values. The source Set and the library preset passed checksum checks.

## Nested group, frozen and Session duplication

Live 12.4 Suite on Windows, disposable 16-track derivative of the 132 BPM study. Live's UI was used to create the fixture with two group levels and a frozen Operator. All duplication and rollback used the programmatic bridge. The fixture included one Session audio clip and two Session MIDI clips.

- Full group duplication preserved the four tracks, parent relationships, three Arrangement clips and one Session clip. A separate three-clone batch cleared both views of the new group, copied a track with Session audio intact and cleared only the Session MIDI on a third duplicate. Track order and state matched after rollback.
- Frozen Porcelain retained Operator, Reverb, Chorus-Ensemble and seven clips. Main solo captures 17addc40 and d7c6b9ed covered bars 1–2 in 5.173 and 5.122 seconds. The raw arrays matched sample for sample. I heard the clone's two pairs of clear high notes. Technical check only. The duplicate was rolled back without thawing the source.
- For a musical test, I kept Session material in a copy of the rhythm group, cleared the copied Arrangement and wrote a soft kick pickup to the nested Drum Rack at beat 7.6875 from the start. I heard bars 1–2 in context on a0fcc1d1 and eabbeb94. The low tap made the end feel rushed. Revert, medium confidence, 9.811 seconds from last delivery. Capture took 5.094 and 5.112 seconds, zero lag, +0.008 dB, no full-scale samples.
- Renaming a copied child Session clip blocked rollback before a dependent pan change was reversed. Restoring the test name allowed verified rollback. A separate Simpler trial resolved Volume at index 20 on the duplicate instead of 30 on the source, verified −16 dB and restored the batch.
- A fresh Codex client ran the documented group example, verified the copied Session slot and new MIDI note and reversed both. Original track state and selection matched the baseline. The saved study and source fixture hashes stayed unchanged.

## Track cloning, solo and sends

Live 12.4 Suite on Windows, disposable 14-track study, 132 BPM, 4/4. Native Main previews in Codex. I heard the opening eight bars (b15b9131) and then the high Operator reply with its bass alone (828172fc). The temporary two-track solo cleared after capture. The gap after the high bend sounded like a place to test a lower answer.

| Bars 1–2 | What I heard and decided | Main capture and timing |
|---|---|---|
| cfa46035 / c2fefb7a | Duplicate Porcelain without clips. Add a four-note echo to the right with a 0.57 send to A-Reverb. It fills the space at the end of bar two but crowds the high bend in bar one. Refine, medium confidence. Verified full rollback. | 5.276 / 5.177 s, zero lag, +0.030 dB, 11.129 s from delivery to decision. |
| d9fb3e95 / 8159dfe8 | Keep the two notes in bar two only. The first bend has space again and the quieter right-hand pickup leaves the rim clear. Keep, medium confidence. Then tested rollback after keep. | 5.257 / 5.187 s, zero lag, +0.014 dB, 9.221 s from delivery to decision. |

No full-scale samples in either pair. Each candidate used a single Mix batch for duplication, the phrase, send, pan and volume. Full duplication also copied seven MIDI clips and, on a separate track, two audio clips. After two insertions, persistent solo still reached the original bass at its new index. I heard only the low pulses on 02109ac0. Rollback restored the track order and cleared solo. Saved Reverb and Chorus-Ensemble Dry/Wet breakpoints matched the source on both full and empty clones and on the source after rollback.

The initial Simpler test with kHs Transient Shaper and Pro-Q 4 stopped on a parameter count mismatch. The source exposed 83 Simpler parameters, the copy 63. After correcting a Detail View conflict I verified the sample and shared controls and compared separate two-bar solos (c2fde850 and d37a7508). The raw arrays were identical. I heard the sharp isolated rim on the duplicate. I removed the verified test clone by ID and checked the original state. The updated bridge reports the optional envelope-bank difference. A second clone, solo preview (43b113c2) and rollback passed. This result covers these settings and this passage only.

Cancellation, lost acknowledgement, external solo changes and unrecognized native clone differences were tested in simulation. In the last case the bridge reported an uncertain state and refused a duplicate retry.

## Compose, audition and mix in Live

Live 12.4 Suite on Windows. The disposable 120 BPM, 4/4 study had Study Pulse through Study Glass on zero-based tracks 4–8, the eight-bar Low phrase, and Porcelain with Operator on track 9. Use this extended study for the benchmark. An empty Set or a base study without these parts needs the missing material first. The test used the public companion tools and local study samples. No rendered substitutes, preset pack or fixed kit.

| Passage | Intent and result heard in native audio | Measurements and decision |
|---|---|---|
| Source bars 1–8, 61494165 | Keep the rounded chords, sharp rim and space for the bent high answer. | 17.703 s capture, 19.095 s combined handler. Peak 0.382. |
| Hook bars 1–4, 87f65cbb, then 8a26a50e after reopening | At 132 BPM the new Drum Rack ticks much faster. The warm, syncopated low reply leaves the rim and bent upper notes distinct. | 8.884 s capture, 8.958 s on reload. Both peaked at 0.35111. Keep for the study, medium confidence. First run reversed for rollback verification, then recreated and saved. |
| Operator bars 1–2 at 120 BPM, 25b67474 / 2f106968 | Lower Tone from 0.70 to 0.42 and Volume from 0.40 to 0.365 together. The reply moves behind the rim while its second note still speaks. | 5.441 / 5.348 s. Zero lag, −0.101 dB. Keep, medium, 11.702 s from last delivery. Explicit rollback after keep restored both values. |
| Hats bars 1–4 at 132 BPM, 5f76ea81 / aa04010e | Soften 42 hits by note ID under the high reply. Slightly less air there, but less propulsion into the rim. | 8.737 / 8.711 s. Zero lag, +0.001 dB. Revert, medium, 12.662 s from last delivery. Verified original velocities. |

No full-scale samples in these comparisons. The timing control used two independent, uncached single-parameter trials from the same 120 BPM starting point. Each was restored separately. Four fresh captures took 22.261 s combined, versus 10.789 s for the grouped comparison, a 52% reduction. These are capture times for two different workflows. Baseline reuse could reduce the single-edit cost. Delivery-to-decision includes time spent on tools.

After status, two sampler reads and a note read, one dry run took 0.566 s and one apply took 17.839 s. Those two calls wrote 15 steps with zero captures. A retry returned the same ticket. One context listen followed. Nine editable clips held 496 notes, including a 320-note capacity check across five adjacent clips on the existing Operator. The last 20 bars tested length and density. Only the hook was assessed musically. No finished-song timing or track cloning was tested.

An initial capture exposed Live clearing the new Detail View selection on recorder deletion. After correcting selection restoration, capture and rollback passed. Windows briefly held some recordings open. The existing readiness retry recovered them. A fresh Codex app-server thread discovered the installed amll skill, 50 tools and numeric note rows, wrote the batch, and saved the copy. After reopening, the track overview, routing, clip starts, all note rows and two synth controls matched. The combined preview returned text and two audio blocks. The original study hash stayed unchanged and no ticket remained pending. The skill sketch was also applied and reversed through Codex.

Simulated tests cover stale revisions, duplicate names, changed files, conflicting edits, a failure between steps with recovery available, missing controls, interrupted retries, loud paired delivery and failed audio conversion. A real process crash or plug-in failure can still require manual inspection.

## Saving and reopening automation and pitch bends

Live 12.4 Suite on Windows, English menus, verified 12-track study, 120 BPM, bars 1–2. I heard all six four-second Main previews in Codex. The native Save command cleared the modified indicator and wrote a readable Set. Each stage saved the working copy after recording A, opened its sibling, reconnected and recorded B. I checked the saved points after Live serialized B. No screenshots, key presses or save prompts were needed.

| Change and take IDs | What I heard and decided | A / B capture seconds | B minus A | Delivery to decision seconds |
| --- | --- | ---: | ---: | ---: |
| Duck the Glass chord to make room for the rim and high reply, 555dc5e6 / 55cfcb45 | The second chord receded too far. The upper notes already had space. Revert, high confidence. | 5.536 / 5.274 | −0.039 dB | 17.129 |
| Scoop into the second Porcelain note, 1127448f / 8c561815 | The pronounced rise competed with the existing bend later in the bar. Revert, high confidence. | 5.483 / 5.451 | +0.029 dB | 14.434 |
| Move the high pickup right with Utility Balance, 5e2a85eb / d179f3c7 | I could distinguish pickup and rim in both passes. I could not reliably hear an improvement. Revert, medium confidence. | 5.366 / 5.374 | 0.000 dB | 19.431 |

All three pairs aligned at zero frames with no full-scale samples. Both six-point envelopes had 0 ms maximum stored timing error. The new bend retained all four points at beats 1.2, 1.25, 1.49 and 1.8. Windows briefly locked the recordings and the readiness retry succeeded. Delivery times include tool overhead and, on rejection, the baseline reload.

Each rejection automatically reopened its saved A checkpoint. The SHA-256 and automation digest matched, the new bend disappeared and the existing four-point Glass bend survived. A fresh installed MCP client completed the final decision and confirmed a clean, stopped Set with no pending ticket. Keep, refine, interrupted comparisons and slow-load recovery were exercised separately in simulation.

## Automatic copy and recording cleanup

On Windows with Live 12.4 Suite, the modified study window blocked automatic opening. After reopening the saved study, I used a disposable project to check the sibling-copy workflow. Python created and opened the remix, reconnected after Live restarted the Remote Script and verified the active path and identical SHA-256 checksums. The test returned to the original study copy without saving either file.

For the cleanup check I used the 12-track study at 120 BPM, bars 1–2. A technical rollback removed the fresh B recording, its range copy and both matched files, freeing 5,315,288 bytes. All pre-existing recording paths, the A take, track fingerprint, MIDI notes and saved study checksum survived. Windows temporarily held the new recordings open during capture. The existing readiness retry recovered them.

**Listening decision.** On a fresh connection to the installed server I tried omitting the first beat-four rim to give the high answer room. I heard A (d743ca9d) and B (cd896267) as four-second stereo previews in Codex. B left the two high notes hanging in a gap. The rim in A gave them a clearer pickup into the next chord. Revert, high confidence. B took 5.392 s to capture. The two takes had zero lag, a −0.053 dB change and no full-scale samples. The interval from the last delivery to decision was 16.501 s.

The restored notes matched the original and no ticket remained pending. Cleanup freed 7,841,792 bytes including the earlier superseded baseline, with zero skipped files. I replayed A after deletion and verified that B's recording and listening copies were gone. The report and decision remained. Keep, refine, changed files, busy handles and saved references were checked separately in local tests.

## Reusing shorter passages and reading changed controls

Live 12.4 Suite on Windows, 12-track verified study copy, 120 BPM in 4/4, stereo Main at 44.1 kHz. The baseline was commit `851db1c`. Both runs enabled reuse and performed the same operations. Each timing is one observation on this machine. No model reasoning or preview transfer is included in the handler timings.

| Operation | Previous | Updated |
| --- | ---: | ---: |
| Listen to bars 1–8 | 18.021 s | 17.978 s |
| Try removing the first bar's beat-four rim, compare bars 1–2 | 13.511 s | 7.923 s |
| Roll back | 0.250 s | 0.271 s |
| Total | 31.782 s | 26.172 s |

I heard both pairs (previous a512ab48 / 6f00d023, updated 90dde372 / c8add6eb). In both, the crisp backbeat disappears just before the high reply and the second bar answers normally. The benchmark restored the original notes automatically. The shorter A matched all 176,400 stereo frames of the opening of 6aacd023 exactly. The fresh B aligned at zero lag, with no full-scale samples in either take. The previous independently recorded A and its context were slightly different performances. The saving comes from skipping one redundant capture. Uncached playback still runs in real time.

**Independent installed check.** Through a fresh Codex connection I heard four bars (10e44d6b), then A and B for bars 2–3 with one bar of pre-roll (a86d60dd / a7f12b89). I tried moving the high reply to 19L using Utility Balance. The high reply and snare remained distinct in both versions. I could not reliably hear better separation, so I reverted with medium confidence. A matched every frame from seconds 2–6 of the context. B took 7.314 s to record. The pair had zero lag, −0.003 dB level difference and no full-scale samples. The trial took 8.845 s, with another 19.962 s from delivery to decision. The parameter page reported just Balance on the edit and on the inverse. All 12 Utility parameters, Set state and source checksum matched afterward.

**Streaming retest.** For one-bar passages at bars 2, 4, 6 and 8 with no pre-roll, the MRecorder batch took 21.541 s including setup and recovery. The buffer check triggered fresh Live takes for bars 2 and 8. Four independent resampling passes took 13.977 s. The four final comparisons had zero lag, no full-scale samples and correlation from 0.9956 to 0.9998. Resampling stays the default. Windows briefly held some Live WAVs open. Validation succeeded after the existing readiness retry.

### Token and CPU measurements

Local `o200k_base` estimates for MCP text only. Revision IDs vary in token count. Full and brief pages below use the same 32 controls on track 8, device 0. Notes use the 16-note clip on track 5. Full page values agreed with the previous version. Reading the controls took one Live request instead of three.

| Measurement | Previous | Updated |
| --- | ---: | ---: |
| First parameter page | 872 | 708 full, 505 brief, 79 filtered to Transpose |
| Repeat with no changes | 872 | 26 |
| First note page | 589 | 443 |
| Repeat with no changes | 589 | 23 |
| Six inspection replies from the prior benchmark | 2,762 | 2,453 |
| Tool schemas and instructions | 7,776 | 7,849 full, 2,886 optional core |

The extra full-catalog tokens describe new arguments. Clients can load only a subset of schemas, so discovery size is not a bill estimate. The offline test used 32 tracks, three rack levels and 32,768 notes. Computing both state hashes took a median of 365.3 ms before and 182.4 ms after over five iterations each. Both hashes matched. This covers local data processing only. Live socket and audio timings are separate.

## Efficiency pass on the 12-track study

Windows, Live 12.4 Suite, 120 BPM, 4/4. Compared the previous release (`76cf9d3`) with the new installation. Two alternating pairs of fresh processes ran `benchmark.py --test-copy … --reuse` against the same verified Set. Each run muted the same rim note twice, reused A on the second pass, captured 12 seconds of music in real time and verified both inverses. A Windows recording lock triggered the existing post-stop file readiness check. The recordings passed validation.

| Measurement | Previous | Updated |
| --- | ---: | ---: |
| Whole process in seconds, including startup and verification | 31.56 / 28.33 | 24.70 / 24.19 |
| Eight MCP handlers in seconds | 22.26 / 21.93 | 20.96 / 20.92 |
| First trial in seconds | 13.60 / 13.31 | 13.61 / 13.74 |
| Repeat trial in seconds | 7.70 / 7.58 | 6.63 / 6.50 |
| Live requests in timed handlers | 392 / 392 | 275 / 274 |
| MCP text bytes in timed handlers | 12,440 / 12,440 | 6,660 / 6,659 |

Startup benefits from precompiled dependency imports and deferring SciPy signal processing until the first audio operation. The first trial can take slightly longer. Timed handlers exclude model reasoning, audio transfer and fixture assertions. Whole-process times include Python startup and fixture assertions. The sample is small and machine load varies.

### Local token measurements

These are estimates from a local `o200k_base` tokenizer, excluding audio, client framing, system prompts, reasoning and caching. They do not establish billed usage. The client can load only a subset of tools. The schema row counts compact JSON for the full SDK tool list plus server instructions. The six replies use the actual MCP text for status, overview, notes on track 5, parameters on track 8 device 0, track 5 detail and the Drum Rack on track 11. The phrase uses 32 consecutive quarter-beat notes at velocity 82, pitches 60–67 repeated.

| Text | Previous tokens | Updated tokens |
| --- | ---: | ---: |
| Tool list and instructions | 9,466 | 7,776 |
| Six read replies | 4,687 | 2,762 |
| MIDI phrase argument, named fields vs rows | 674 | 385 |

### Fresh Codex check

The updated installation exposed all 46 tools. Combined status and overview agreed with a separate inspection. In bars 3–4 I tried continuing the opening percussion with four compact MIDI rows. The paired preview contained exactly the same audio bytes as separate requests, A then B (0aa3550c / ddf2f8ae, capture 7.365 / 7.348 s with pre-roll, lag 0 frames, +0.021 dB, zero full-scale samples). The ticks filled the gap after the snare, but the high reply had more room without them. Revert, medium confidence. The saved source checksum, visible Set fingerprint, track and note readbacks matched afterward.

### Targets identified before the shorter-passage update

1. Real-time playback accounted for 12 of about 21 handler seconds. Keep previews short around the change and reuse only verified A takes. Measure the existing MRecorder path on a larger Set before changing capture defaults.
2. The parameter page still consumed 872 tokens. Use `query` and small pages when the control is known. Consider returning only changed rows on repeat inspections, with full reads available after uncertainty.
3. Profile deep racks and high note counts. Check how much time goes into state verification before introducing any persistent cache. Hidden plug-in state, samples and human edits remain reasons to invalidate it.

## Layered pad 46 and Simpler cuts

Live 12.4 Suite on Windows, verified 12-track copy, 120 BPM in 4/4. I heard bars 1–8 (f0c63c64) before editing. The backbeat and small high replies needed room. I heard both four-second stereo previews of every bars 1–2 trial below. All eight pairs measured zero frames of lag at the correlation peak and no full-scale samples. Capture and last-audio-to-decision intervals are in seconds. The latter includes tool overhead.

| Trial | Heard and decided | Confidence | Take A / B | Capture A / B | Change dB | Decision interval |
| --- | --- | --- | --- | --- | ---: | ---: |
| Add a rim and nested air sound on MIDI 46 | The wooden pickup just before the chord gives the first bar spring. Keep for the next two tests | High | f4ca95de / 68a6f651 | 5.590 / 5.339 | +0.084 | 25.40 |
| Replace only the Instrument Rack air layer with pitched Glass | Its ping competes with the melodic answer. Revert | High | 3240b276 / 9b10159e | 5.549 / 5.345 | +0.029 | 20.36 |
| Shorten, retune and soften only the direct rim | The tick disappears under the high note and the pickup loses its pull. Revert | High | 3284d97f / 5af607ea | 5.598 / 5.491 | −0.082 | 18.51 |
| Add four Region slices of a local percussion and tone sample | The soft lower answer steps down into the chord. Keep for comparison | High | 466fa682 / 21d49937 | 5.541 / 5.489 | +0.051 | 23.17 |
| Move the third cut from frame 23,999 to 26,200 | Less definition, no clear benefit after two passes. Revert | Medium | af10ee9b / fcea43b4 | 5.314 / 5.475 | −0.007 | 26.24 |
| Create a Manual map at 0, 12,000, 24,000 and 36,000 | The rounded answer follows the high one and leaves the tick distinct. Keep for comparison | High | 84b77a4e / 66378104 | 5.438 / 5.294 | +0.051 | 21.14 |
| Remove the cut at 12,000 | Catchy earlier note, but the new thud crowds the bass. Revert | High | e296481f / 5ad3985a | 5.525 / 5.513 | +0.096 | 23.62 |
| Insert a cut at 18,400 | The extra lower note drops out. The high reply hangs in the gap and the chord lands cleanly. Keep, then exercise rollback | High | 620c7840 / eeedd4b3 | 5.522 / 5.501 | −0.035 | 24.51 |

An initial rack build failed before the B recording because the new rack's name was missing from the local object. Cleanup restored the starting fingerprint. Reading the actual rack fixed it. In the completed trials, each pad edit changed only its selected Simpler, and rollback restored both layers. Live returned the original Region and Manual maps exactly. A fresh installed Codex process refused an outdated map before applying the valid insertion. After each series I rolled back the temporary instrument. The original 12-track fingerprint and source Set checksum matched, with no pending tickets. The interrupted slice batch and deeper Instrument Rack → Drum Rack → Instrument Rack traversal were tested offline.

## Simpler and Drum Rack • Brush answers

Live 12.4 Suite on Windows, 120 BPM in 4/4. I heard the eight-bar opening (15a34b1b) and both raw stereo previews for each bars 1–2 trial below. The goal was to answer the chords without masking the backbeat or the higher pitched pickups. Main resampling at 44.1 kHz produced four seconds per take. Every pair measured zero frames of lag at the correlation peak and zero full-scale samples. Times in seconds include separate A and B captures and the interval from last audio delivery to decision, including tool overhead.

| Edit | Audible result and decision | Confidence | A / B references | Capture A / B | Change dB | Decision interval |
| --- | --- | --- | --- | --- | ---: | ---: |
| Classic Simpler, trimmed Glass down an octave | Round replies add bounce between the chords. Keep for the next comparison, then roll back the test track | High | d31b7ed7 / 403433c3 | 5.37 / 5.39 | +0.034 | 17.04 |
| Swap that sample for Low | The pitched answer disappears into the kick. Revert and verify original markers, sample and tuning | High | 8afd83b5 / 9e35dfa3 | 5.30 / 5.17 | +0.083 | 17.54 |
| Drum Rack with Soft rim and Dust, choke group 1 | The dry tick fills a gap and the second reply is softer. Keep | High | bf0fd82a / 03000cc7 | 5.28 / 5.42 | +0.014 | 18.33 |
| Substitute a kick on pad 38 | Two low hits bunch together. Save and reload interrupted the decision | High | 57f68a11 / d53e990b | 5.54 / 5.39 | +0.052 | — |
| Restore rim using the reopened pad | The papery attack leaves the bass clear. Keep | High | 558f2810 / 56e55030 | 5.45 / 5.46 | −0.022 | 22.86 |
| Substitute trimmed Glass, +7 semitones and 4 cents | This anticipates the high melody too literally. Revert | High | c1f5022e / e30b79f8 | 5.57 / 5.36 | +0.018 | 22.54 |
| Trigger a stereo mix sample in 16 equal slices | A faint double at the bar ends adds little on replay. Revert | Medium | da41d62a / cef8b5fb | 5.60 / 5.34 | +0.036 | 33.79 |
| Shorten Dust to 20–60 ms, Classic, gain 0.66, choke off | The high breath sounds very similar on replay. No reliable improvement. Revert | Medium | ceeffeb1 / a3e22ee0 | 5.51 / 5.34 | +0.016 | 24.97 |

The test copy reopened with the kick still on pad 38 and new object IDs. I checked the reopened sample, MIDI and 63 previous parameter values by name, marked the pending comparison interrupted and auditioned the rim with a fresh ID. This required manual reconciliation. The old ticket did not perform a rollback. A later swap on that same pad restored both pad states and the Set fingerprint. A fresh Codex MCP process rejected a stale ID before the Dust test and verified the complete readback after reverting it.

I heard bars 1–8 again through MRecorder after Main processing (8c14ab94, 16.17 s capture, 20.91 s total). The little replies give the opening two bars extra movement, then leave space for the repeated high figure. The saved copy contains both one-shots and four MIDI notes. The temporary recorder is absent and the source Set checksum is unchanged.

## Sample sequencing and clip edits • Glass pickups

Live 12.4 Suite on Windows, 120 BPM in 4/4. The eight-bar baseline (04cf78a8) had a crisp backbeat, syncopated low part and a high answer. I heard the mono Glass sample in isolation, then both raw stereo previews of every bars 1–2 comparison. The intent was a short pickup in the space before beat two. Every pair had a zero-frame correlation peak and zero full-scale samples. Times are seconds. The decision interval starts at last audio delivery and includes tool overhead. All decisions were high confidence.

| Edit | Heard and decided | A / B take prefixes | A / B capture | Change dB | Decision interval |
| --- | --- | --- | --- | ---: | ---: |
| Two trimmed Glass clips in Tones, +12 and +11 | Small descending pings leave the snare distinct. Keep for further tests | 2163ad9f / 35b458f0 | 5.41 / 5.25 | +0.047 | 19.93 |
| Shorten first clip by 0.025 beats at the head and 0.25 at the tail | Abrupt ending breaks the pair. Revert | df8fffd2 / d80362d7 | 5.42 / 5.42 | +0.012 | 19.91 |
| First clip to +13 semitones, −8 cents | Unresolved rub against the opening chord. Revert | dbd3e290 / 581e5e2f | 5.38 / 5.45 | +0.070 | 23.40 |
| First clip to Complex Pro | Rounder attack loses the match with the second note. Revert | ec9ae69a / a1bed432 | 5.44 / 5.38 | +0.122 | 17.81 |
| Two unwarped rising Rim hits at +7 and +12 | Accurately placed but obscures the first high answer. Revert | 55fd6ac0 / 5f3477ac | 5.28 / 5.35 | +0.162 | 21.97 |
| Mono pickup then a stereo mix chop in Beats at −5 | Extra kick and hat spill into the snare. Revert | 90600062 / 05d5492a | 5.51 / 5.42 | +0.066 | 31.03 |
| Recreate the two Tones pickups | The descending step links the chord change cleanly. Keep in demo copy | 67384b48 / 396f8b94 | 5.59 / 5.31 | +0.032 | 19.48 |

The first sequence returned to its original fingerprint after each experimental edit. Rolling back that kept sequence also restored the ten-track baseline. A fresh Codex process rejected overlapping regions, then created and auditioned the mixed-source version. The next process reverted it and verified transport, track overview and source hash.

During development, the first attempts stopped on an omitted upstream errors field and a shadow marker whose extrapolated slope differed from the actual warp anchors. Both failures removed the added track. The final reader checks the real anchors for linear fit. A short one-shot had no movable end anchor. Live refused a dictionary as a new marker. Arbitrary warp-marker drawing remains unsupported.

The saved demo XML confirmed two editable AudioClips at beats 0.75–1.25 and 4.75–5.25, Tones mode, pitches +12/+11, and the same project-local sample. The final eight bars (15a34b1b, 17.33 s capture) retained the opening pair and left the later phrases open. The peak remained 0.382.

## Post-Main-device capture • MRecorder

Windows, Live 12.4 Suite, verified ten-track Study copy, 120 BPM in 4/4. MRecorder 17.07 VST3 wrote 44.1 kHz stereo float WAVs. Live resampled to 24-bit PCM. ReaStream was absent from this machine. All times below include setup and cleanup, excluding Python startup, audio delivery and model response.

**Signal and listening check.** Bars 1–2, neutral Main Utility versus Balance at −0.75. The soft chord attacks, rim pulse and high reply stayed recognizable. The second version pulled the phrase to the left and lost the centered balance. Reverted the test change and verified the original parameter. High confidence. Native A/B previews came through. Left/right RMS moved from −24.25/−24.23 to −21.40/−35.42 dBFS. This exercises Main processing at the recorder input. I did not test a specific limiter, an automated Main fader or the hardware output.

Four simultaneous captures on bars 2, 4, 6 and 8 had zero-frame stereo cross-correlation lag. Subtracting the two routes without shifting or level adjustment left errors 124.69–124.98 dB below the reference RMS. Maximum absolute sample difference was 5.96 × 10⁻⁸. These were the same performances. Separate runs varied even when aligned.

| Independent one-bar passages | MRecorder batch | Live resampling | Result |
| --- | ---: | ---: | --- |
| 2, 4, 6, 8 with one bar of pre-roll and warm-up | 22.171 s | 21.949 s | Four aligned |
| 2, 4, 6, 8, 3, 5, 7, 2 with warm-up, no pre-roll, before click detection | 21.808 s | 27.448 s | Reject speed result. Bars 3 and 5 each lost 512 frames |
| 2, 4, 3, 5, 7, 8 with detection and recovery, no pre-roll | 25.761 s | 21.091 s | Four direct, two resampled. All six aligned |

The guarded run repeated bars 2 and 8 through ordinary resampling after removing the rack. Final correlations ranged from 0.99484 to 0.99931 with no full-scale samples. Some Windows resampling reads encountered a file lock before track removal. The existing bridge reopened those WAVs and checked duration and content after cleanup. The timing includes that recovery.

An early rack inherited a volume mapping and muted its output. The generated effect rack now strips those mappings and verifies chain gain. Startup delays alone failed to prevent occasional buffer losses of 11.61 ms. A warm-up beyond the last event reduces dependence on the first file. One prototype sought beyond Live’s song length, requiring cursor restoration. The final version checks bounds. A click test flagged all five known shifted files and passed 31 aligned files in a retrospective check. It can miss a silent discontinuity or flag an intentional transient. A further six-passage test caught a real splice on bar 7 before automatic recovery was added.

**Installed MCP check.** A first recovery attempt near the test reservation’s storage limit hit the budget guard. No media was deleted. A shorter fresh Codex run delivered native audio from two direct MRecorder takes in 9.682 s of batch time including 3.732 s of setup. Bar 4 (cde1ce27) had a rounded low note under the bright offbeat keys and a crisp backbeat. Bar 6 (b834a675) had a busier high reply and the extra beat let me hear the next chord land. Both sounded clean. Peaks were 0.308 and 0.382, with no full-scale samples. Source hash, inspect_set and transport matched afterward. Delivery and model latency were outside this timer.

**Decision.** Keep standard resampling for edits and critical timing. Offer the local recorder as an experimental context tool. The measured speedup did not survive repeated reliability checks. No correction by shifting music, no extra audio service and no rack left on Main after verification.

## Existing device automation • Turn

Windows, Live 12.4 Suite, 120 BPM, 4/4. I heard the eight-bar source, three stereo A/B pairs and the full result including the two-second tail. The bass and rim keep the pulse under short keys and a rounded answering line. The goal was to recover the downbeat cleanly without losing the reply at the end of bar six.

| Pair and bars | Musical result | Decision | A / B capture | B minus A RMS | Last raw block to decision |
| --- | --- | --- | ---: | ---: | ---: |
| 01 • 6–7 | Lower existing Utility Output to 0.02 linear. The chord returns crisply, but the gap over the rim sounds hollow. | Revert, high confidence | 8.10 / 8.28 s | −0.053 dB | 104.68 s |
| 02 • 6–7 | Delay the dip and keep the floor at 0.34. Lift to 0.52 just before unity. The last low note is easier to follow into the chord. Confirmed on a repeated short comparison. | Keep, medium confidence | 8.16 / 8.33 s | +0.022 dB | 40.40 s |
| 03 • 7–8 | Move existing Reverb Dry/Wet from 24% up to 74% and back. The D speaks clearly, then falls behind the final keys. Rechecked at matched RMS. | Keep, medium confidence | 8.11 / 8.30 s | −0.037 dB | 40.33 s |

**Verification** All three pairs aligned at zero frames. After rejecting 01, I reopened the saved baseline. The SHA-256 of the entire file and the digest of its automation envelopes matched. The active Utility automation and parameter value were restored. The new recording of bars 6–7 matched the earlier one exactly across 176,400 decoded stereo frames. This comparison spans a Live restart. The WAV headers differed. The time to decision includes GUI switches, replays and verification. It is not isolated inference latency.

The original real-time return landed at beat 24.2709296, about 135.46 ms late. The existing-device version returned at beat 24. Live's own saved files preserved all seven accepted gain points and all six Reverb points at their requested times. The maximum measured stored timing error was 0 ms for these events. The gain envelope survived the Reverb edit unchanged. Playback sampling confirmed movement on both controls. These checks do not measure the latency of a speaker or internal device smoothing.

**Full review** The final pickup is quieter without disappearing. The next downbeat lands cleanly and the last phrase fades back with a brief room tail. Final capture 20.15 s, peak 0.386, no full-scale samples. An independent Codex thread discovered 22 tools, confirmed the active envelopes and returned a byte-identical listening block. The operator filter controls were discovered in Live. The musical write tests used Utility Output and Reverb Dry/Wet.

## Turn • existing MIDI and Arrangement automation

Live 12.4 Suite, 120 BPM, 4/4. A new saved copy of Porcelain. I listened to the eight-bar opening, all four pairs, and the full result with its two-second tail through native stereo WAV blocks. The clipped keys and rim leave just enough room for the rounded answer. I wanted the ending to develop without adding another part.

| Pair and range | Hypothesis and listening decision | RMS change | A / B capture | Delivery to decision |
| --- | --- | ---: | ---: | ---: |
| 01 • bars 7–8 | Raise three existing notes by an octave. The whistle competes with the high pickup and obscures the handoff. **Revert**, high confidence. Verified the original notes, IDs and Set fingerprint. | +0.032 dB | 8.01 / 7.96 s | 24.43 s |
| 02 • bars 7–8 | Move the final two notes earlier and hold D. The lower offbeat catches the groove and the D leaves a clearer breath before the keys. **Keep**, medium-high confidence after a matched replay. | +0.074 dB | 8.22 / 8.00 s | 35.41 s |
| 03 • bars 7–8 | Separate the two replies with a broad Utility Balance sweep. The whistle sounded thinner. Stereo direction was hard to judge in the preview. **Revert**, medium confidence. Verified removal of the new device and restoration of the pre-sweep state. | −0.004 dB | 7.95 / 7.96 s | 28.09 s |
| 04 • bars 6–7 | Attenuate the Glass pickup with Utility Output. The run falls back like an echo, leaving the rim clear. The next chord comes forward. **Keep**, medium-high confidence after replaying in reverse order. | −0.058 dB | 7.94 / 8.00 s | 20.54 s |

**Measurements** All four comparisons aligned at zero frames. Automation writing took an additional 5.18 and 5.10 seconds. The Balance readback crossed from −0.94 to +0.94 and returned to zero. The accepted Output lane reached −0.31 raw. In the saved Set, the return to unity landed at beat 24.271, roughly 135 ms after the requested beat 24. The lane is suitable for broad moves. Delivery timing includes tool overhead and listening, with no isolated model latency measurement.

**Full review** The quieter bar-six pickup makes the next answer stand out. The new ending recalls the opening rhythm while leaving the final high notes audible. Keep both changes. Final stereo peak 0.386, no full-scale samples. The capture took 20.08 s. Readback from a fresh Codex thread confirmed the edited notes, active Utility automation, the original playback position and no pending decisions. Both source Set hashes remained unchanged. Automated tests cover invalid edits and simulated interruption. Neither automated tests nor raw meter readings supplied the listening judgments.

## Porcelain • instruments and devices

Live 12.4 Suite on Windows, Glass Steps working copy, 120 BPM in 4/4. Stereo Main Resampling at 44.1 kHz, 24-bit. I received 24 kHz stereo WAV blocks, including the complete opening and final eight bars. The baseline's syncopated low part and dry rim make the clipped chords bounce. The high notes already fill the ends of bars. Keep both the backbeat and the high pickups.

Each row is a separate live A/B pair. A is the preceding version. B changes one idea. All five offsets measured zero frames. Capture times include real-time playback, pre-roll where applicable and recorder cleanup. Decision time runs from delivery of the last raw block to submitting the decision. It includes listening, any replays and tool overhead. It does not isolate model inference.

| Pair and bars | Intent and audible result | Decision | B vs A RMS | A / B capture | Decision time |
| --- | --- | --- | ---: | ---: | ---: |
| 01 • 1–4 | Fill the early gap with Operator and eight notes. The round two-note answer leaves room for the rim and the high pickup. The longer answer in bar 4 breaks the pattern. | Keep, high | +0.51 dB | 9.92 / 10.10 s | 20.22 s |
| 02 • 5–8 | Vary the repeat with a separate ten-note clip. Turning the opening interval down makes bar 5 feel new. The little lift at bar 8 clears before the keys finish. | Keep, medium-high | +0.43 dB | 11.94 / 12.00 s | 20.01 s |
| 03 • 6–7 | Put the new line behind the keys. Reverb at 55% leaves a soft trail. The dry tone pokes out more than needed on the matched replay. | Keep, medium | −0.22 dB | 7.91 / 7.99 s | 24.47 s |
| 04 • 6–7 | Clarify the leading edge. With Dry/Wet at 24% the three falling notes separate more cleanly. The space still comes through. Small difference, checked in reverse order at equal RMS. | Keep, medium | +0.17 dB | 8.04 / 7.99 s | 44.97 s |
| 05 • 4–5 | Try pushing the reply into the distance. At 100% wet the single reply nearly vanishes and the next entrance loses its shape. Confirmed on the matched replay. | Revert, high. Verified 24% restored | −0.34 dB | 8.07 / 8.05 s | 24.69 s |

**Full review** The new voice leaves a pause at the midpoint, then the falling figure changes the direction of the second half. The snare stays distinct and the final high note trails off gently. Keep the two editable clips and both devices. The final capture took 19.97 s for 16 s plus a two-second tail and recording overhead. Requested stereo RMS measured −24.33 / −24.32 dBFS with peak 0.386 and zero full-scale samples.

**Verification** The first instrument trial failed a view-state check. After verifying the created track, I restored the original selection, removed that track and checked the original fingerprint. The corrected run restores the initial view after capture. An exploratory attempt to clear detail_clip with None was rejected by Live and recorded in its log. The upstream doctor reported that historical warning. Windows initially held some newly stopped files open. The companion reopened and validated them after release.

A fresh Codex app-server thread listed all 16 tools, read 8 and 10 notes, returned the device list and delivered a byte-identical audio block. No pending decisions remained. The saved source hash was unchanged. Automated coverage uses the upstream simulator for failed and cancelled second passes, conflicts and inverse operations. The comparisons above used real Live. The repository omits the local WAVs, ticket IDs and Set files.

## Favorites and configured VST controls

Real Live 12.4 Suite, isolated copy, 120 BPM, 4/4. Heard the eight-bar source, then stereo A/B and B/A in the full mix for each idea. The local audio references below are the four-second native listening copies. Raw recordings remain local. All three pairs had zero measured lag and no full-scale samples. Decision latency includes tool and Set switching time.

| Local pair and bars | Intent and audible result | Decision | B vs A RMS | Capture A / B | Delivery to decision |
| --- | --- | --- | ---: | ---: | ---: |
| khs • 3–4 | Soften the beat-four rim under the keys with kHs Transient Shaper Attack. The first answer had space but the second bar lost its push. | Revert, high | −0.185 dB | 8.36 / 8.30 s | 43.56 s |
| chorus • 7–8 | Raise Chorus-Ensemble Dry/Wet to 56% then return to dry. A subtle doubled shimmer helped the high ping separate from the chord. The kick and snare stayed clear. | Keep, medium | −0.091 dB | 8.36 / 8.16 s | 35.93 s |
| wider • 5–6 | Spread Glass into bar six with Wider Amount, peaking at 100% on its display. The chord seemed fuller but the transition was no more convincing on replay. | Revert, low confidence in benefit | +0.170 dB | 8.41 / 8.47 s | 44.23 s |

Attack moved from 0.5 to 0.075 in Live. Wider reached raw 0.5. Both VST3 rollbacks matched the saved file and all envelope hashes. The seven chorus points survived a Live save with 0 ms measured stored timing error. This measures event positions, not sample-accurate plug-in response. The eight-bar replay after the chorus edit retained the crisp backbeat. The first upstream file read ran into Windows sharing locks. The companion waited for release and validated the resulting stereo WAVs. EQ Eight and Multiband Dynamics had target discovery checks only. VST2 and renamed Rack Macro mappings have synthetic coverage only.

A fresh local Codex thread found all 24 tools, matched both plug-ins and three stock effects, checked the saved chorus timing and retrieved a byte-identical stereo block. Live was stopped with no open decision.

## Browser loading and Configure

I used a new saved copy of the eight-bar study in Live 12.4 Suite. I listened to stereo Main recordings, including replays in reverse order. All four primary comparisons aligned at zero measured lag with no full-scale samples. The names below refer to local A/B WAVs. Capture and time since last primary delivery are separate. The latter includes any extra replay or Set switch.

| Pair and bars | Intent and audible result | Decision | RMS change | Capture A / B | Delivery to decision |
| --- | --- | --- | ---: | ---: | ---: |
| delay • 3–4 | Extend the high answer with stock Delay. Repeats spilled onto the next chord and filled a useful pause. | Revert, high | +0.068 dB | 8.09 / 8.02 s | 19.05 s |
| proq • 3–4 | Bring the rim down slightly using Pro-Q 4 Output Level at −1.32 dB. The attack remained crisp and the high pickup came through. | Keep, medium | −0.103 dB | 8.06 / 8.21 s | 21.51 s |
| serum • 1–4 | Add a four-note midrange response using Serum 2 with a 50 ms Env 1 Attack. The buzzing horn-like stabs distracted from the high notes, especially in the last two bars. | Revert, high | +0.127 dB | 10.22 / 10.18 s | 47.21 s |
| rimboost • 3–4 | Automate the newly exposed Output Level to accent beat four in bar four. The additional landing comparison across bars 4–5 made the pickup harder to follow. | Revert, medium | +0.074 dB | 8.10 / 8.14 s | 63.71 s |

Both VST3 instances initially exposed only Device On. I operated Live Configure and the actual plug-in editors through computer-use. The MCP bridge verified the added control on each instance. The six staged Pro-Q points had zero stored timing error and the parameter moved during playback. Reopening the earlier version restored the full envelope hash and fixed trim. The first Serum comparison and subsequent track rollback revealed a Detail View selection mismatch. Restoring the track before the clip, retrying the capture and verifying the already-removed track resolved it. The initial Windows recording read was retried after the file lock cleared.

## MIDI expression

Live 12.4 Suite, 120 BPM. I heard the eight-bar source and six two-bar stereo comparisons on the saved working copy. All pairs aligned at zero measured lag. The local WAV pairs use the prefixes below. Decision delay includes replay and any switch back to the baseline.

| Pair and bars | Edit and listening result | Decision | RMS change | A / B capture | Decision delay |
| --- | --- | --- | ---: | ---: | ---: |
| vel • 3–4 | Build the backbeat from 70 to 112. First hit felt weak against the bass. | Revert, medium | −0.124 dB | 8.27 / 8.30 s | 12.94 s |
| wheel • 1–2 | Scoop the first high Glass pickup from −35% toward center. The following note landed cleanly. | Keep, medium | +0.001 dB | 6.05 / 6.11 s | 16.23 s |
| poly • 1–2 | Lift only the top A of chord two by two semitones. Slight wavering, no clear benefit. | Revert, low | −0.014 dB | 6.14 / 6.06 s | 28.08 s |
| touch • 1–2 | Try release velocity 34 with velocity deviation −25. No clear improvement to the release. | Revert, low | −0.043 dB | 6.10 / 6.01 s | 14.15 s |
| press • 1–2 | Test a pressure swell on Porcelain. No audible response. | Revert, high | 0 dB | 6.06 / 6.11 s | 22.93 s |
| slide • 1–2 | Test slide on the upper chord tone. No change in color. | Revert, high | 0 dB | 6.17 / 6.16 s | 46.53 s |

Live opened all candidates. Pressure and slide had unity correlation on these patches, so audible modulation remains unverified. The saved bend survived reopening and all five rollbacks passed. A fresh Codex thread discovered 31 tools, read all four bend points and retrieved a byte-identical audio block.

## Preset auditions in Live

Heard bars 1–8 in stereo, then two separate four-bar A/B pairs with the same quiet beat-three answer on a new track. Both comparisons aligned at zero frames. Initial Windows recording locks cleared on the bridge's checked reopen. Both rollbacks removed the new track and verified the earlier state.

| Bars and local A/B take prefixes | Result | Decision | RMS change | Capture A/B | Last audio to decision |
| --- | --- | --- | --- | --- | --- |
| 1–4 ab5e79cc / 8c1824f0 | MPE Slide Pluck FM. Nice woody first answer, but the later notes doubled the bass pulse and crowded the gap before the rim. | Revert, medium | +0.063 dB | 10.24 / 10.24 s | 27.47 s |
| 1–4 a3240217 / c6ebefa6 | Serum 2 Factory / Pluck / PL - Droplet Vibes. Verified the title in the editor. The hollow attack sounded like a second rim shot over the high lead. | Revert, high | +0.027 dB | 10.36 / 10.19 s | 14.52 s |

Timing includes local delivery and tool overhead. These were timbre comparisons with ordinary MIDI notes.

## Real Live 12.4 efficiency benchmark

On the ten-track disposable study at 120 BPM, each run checked status, inspected the Arrangement, listed a Simpler's controls, read the rim clip and twice muted and restored its second note over bars 1–2. The original run used revision 646b118. Both optimized runs batched reads, paged text and used the same baseline for the second comparison.

| Timed operation | Original | Optimized | Confirmation run |
| --- | ---: | ---: | ---: |
| Set inspection | 0.934 s | 0.065 s | 0.056 s |
| First comparison | 20.369 s | 15.098 s | 15.147 s |
| Second comparison | 19.958 s | 8.361 s | 8.136 s |
| All eight handlers | 42.195 s | 24.417 s | 24.239 s |
| Live requests | 924 | 326 | 326 |
| MCP text bytes | 58,756 | 12,056 | 12,057 |
| Real-time takes | 4 | 3 | 3 |

These measurements exclude model time, audio delivery and fixture checks. Compact views return less detail. The text counts do not establish a token bill. Windows held the recordings briefly at stop. Checked reopen recovered them.

The technical benchmark always restored the fixture. I separately heard the cached comparison from the first optimized run. The rim drops out on beat four of bar one, leaving the high answer exposed. It returns in bar two. Zero frames of lag, −0.069 dB. The cached A and fresh B reached the model as stereo audio.

In a separate test I muted the same note, captured one bar and issued a single Live Undo. It restored the deleted MCP Rec master track and left the note muted. Redo restored the post-capture state. Targeted rollback recovered the original fingerprint. The automation override flag stayed off. This tested history order after resampling, not manual editing of a bend or envelope in Live's editor.

## Faster capture and automatic Serum 2

Reran the same eight calls with reuse enabled before and after changing the recording readiness checks. Three stereo takes, each four seconds of music at 120 BPM. Baseline was 1c620f8. The new code shortens upstream's fixed size-settling interval during the serialized capture and restores it in finally. It waits for stable size, modification time, readability and agreement with the recorded clip duration after cleanup. It checks for changes through decoding and hashing. The known Windows lock at the initial read still occurred. All checked reopens and restorations passed.

| Seconds | Previous | New | Repeat |
| --- | ---: | ---: | ---: |
| First audition | 14.960 | 12.418 | 12.435 |
| Cached audition | 8.297 | 6.995 | 6.819 |
| All handlers | 24.200 | 20.335 | 20.217 |
| All handlers less 12 s of music | 12.200 | 8.335 | 8.217 |

The last row includes inspection, edit, validation, transport and rollback. It measures more than file I/O. Compare handler wall times because the capture timer now also includes post-cleanup checks.

Both four-bar Serum auditions used the earlier MIDI answer and a single try_preset request with no GUI interaction. Native A/B audio arrived with zero-frame lag. Both trial tracks were removed and verified. Times include both takes and insertion, excluding audio delivery and decision.

| Bars 1–4 | What I heard | Level change | A/B capture | Handler | Decision |
| --- | --- | ---: | ---: | ---: | --- |
| PL - Droplet Vibes | The same hollow attack as the manually selected patch crowded the high answer. | +0.027 dB | 9.14 / 9.45 s | 22.59 s | Revert, high |
| PL - Glowing Pluck | The wider reed-like sound made the start feel like a duet but obscured the lead in bars three and four. | +0.131 dB | 9.38 / 9.39 s | 23.13 s | Revert, high |

For the Droplet prototype, subtracting A from B separately for each route gave a correlation of 0.999999 with the prior editor-loaded contribution and a residual 57.6 dB below that reference. This compares one phrase and patch only.
