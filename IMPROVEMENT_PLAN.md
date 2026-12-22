# AMLL improvement plan

Written 2026-12-22, before any code change. Baseline is commit `b3642d6`.

**Status, 2026-12-22.** Phase 1 and parts of phases 2 to 4 are built and have been checked in Live 12.4 on a disposable copy. Results are in [section 6](#6-results). Sections 1 to 5 are the original plan, written before that.

**Goal.** An agent given "remix this song" or "improve this mixdown" should find the Live tools easier than writing Python, spend fewer tokens on them, and wait less. The person at the computer should be able to install it, follow it and undo it without reading a manual.

**Where the numbers come from.** I ran the pinned upstream simulator in a Linux container (303 tests passed, 17 skipped). Token counts use `o200k_base`, as in `LISTENING.md`. Timings marked *Live* come from your existing log. I could not reach your Windows machine from this session, so **nothing here has been tested in Ableton yet**. Items that need that are marked.

## 1. What I found

AMLL is strong on safety and on A/B listening. The cost is in composing, arranging and mixing.

| # | Finding | Evidence |
|---|---|---|
| 1 | **Every composed idea is sent twice.** `compose_batch` needs a dry run, then the whole plan again. | 512 notes and 8 mixer settings: 3,393 tokens for the dry run, 3,443 for the apply |
| 2 | **Applying a batch is slow without recording anything.** The whole Set is scanned about twice per step. | 16 steps on a 24-track Set: 850 Live requests, 34 full scans. Undo: 633 requests, 27 scans. *Live*: 15 steps took 17.8 s with no captures |
| 3 | **Drums and chords are expensive to write.** Every hit is its own row. | Four bars of kick, snare and hats: 1,009 tokens. The same as a one-bar step grid: 25 |
| 4 | **There is no way to arrange.** Extending an intro or repeating a chorus means reading every note and writing it back. Audio clips cannot be reused in place at all. | No copy operation for Arrangement clips. Live offers `duplicate_clip_to_arrangement` |
| 5 | **Mixing is done one track at a time.** No loudness, spectrum or masking data is exposed, and isolating N tracks takes N real-time passes. | Upstream already has one-pass stem capture, masking analysis and reference comparison. AMLL uses none of them |
| 6 | **Controls need raw values.** To set −6 dB an agent reads the page, calls `parameter_scale`, guesses, then writes. | 3–4 calls per control. The installed Remote Script already accepts "-6 dB" and "800 Hz" |
| 7 | **Addressing is brittle.** Targets are numeric indices that shift after inserts. A control needs both index and exact name. A 32-character session ID goes into most calls. | About 21 tokens per call for the session argument |
| 8 | **Error messages hide the cause.** | "Unavailable, automated or out-of-range mixer control" covers three problems and gives no valid range |
| 9 | **The tool list is large.** | 56 tools, 11.9k tokens. `core` profile: 5.3k. `compose_batch` alone is 2.3k |
| 10 | **Setup is Codex-only and the README is a reference manual.** | 561 lines, 18k tokens. No Claude Code or Claude Desktop instructions |

Findings 1, 3, 4 and 6 are, I think, the main reasons agents fall back to Python: in a script a loop writes a drum part for almost nothing, copying a section is one line, and nothing is sent twice. This is a judgement from reading the tools, not from transcripts. Transcripts of sessions where that happened would be the best way to check it.

## 2. Plan

### Phase 1: composing and arranging (build now, testable on the simulator)

**1.1 Send a plan once.** The dry run stores the validated plan. Apply with `request_id` and `revision` only. Add `apply=true` to check and write in one call when the caller does not need to review. All preflight checks still run first, and a failure writes nothing. Resending the full plan still works.

**1.2 Scan once before and once after a batch.** Keep each step's own readback. Replace the per-step whole-Set scans with a before/after comparison confirming that nothing outside the plan's targets changed. Rollback checks the full state at the start and at the end.
- *Trade-off:* a human edit made during a batch is detected at the end instead of between steps. It is still detected, and still stops the batch.

**1.3 Shorter notes.** Accept in every tool that takes notes:
- chords: `[[57,60,64,67],0,4,80]`
- in `part`, a step grid: `"grid":{"36":"x...x...x...x...","42":"x.x.x.xX"}`, with `X` for accents and `o` for soft hits, repeated to fill the clip

These expand to ordinary editable MIDI and go through the existing validation.

**1.4 Arrange.** Add a `copy` operation: copy bars A–B of chosen tracks to bar C, 1–16 times, for MIDI and audio. It refuses occupied destinations and clips that cross the section edge, and rolls back like any other step.

**1.5 Address things by name.** Track names work wherever `compose_batch` takes a track, if unique. In `controls`, give a name without an index, and `"display":"-6 dB"` in place of a raw value. Volume accepts dB the same way.

**1.6 Useful errors.** Name the failed condition, the current value, the allowed range and close matches.

### Phase 2: mixing

**2.1 `measure`: numbers for a take already recorded** (build now, offline). LUFS, true peak, crest factor, band balance, stereo width and short observations. An optional local reference file adds tonal differences and suggested EQ moves. Needs no playback and returns text, so it also helps agents without audio.

**2.2 `mix_report`: all tracks in one pass** (*needs Live*). Record up to 24 tracks plus Main together, then report per-track loudness and which parts mask each other. For 10 tracks over 8 bars at 120 BPM that is 16 s of playback instead of 160 s of solo passes. This relaxes the guard that currently permits exactly one temporary recorder, so I will not ship it without testing in your Set.

### Phase 3: smaller footprint

**3.1 Slimmer schemas** (build now). Drop null branches, null defaults and `additionalProperties:false` from the advertised schema only. Measured: 11.9k → 10.6k full, 5.3k → 4.7k core. Validation is unchanged.

**3.2 Optional `session`** (build now). Default to the verified copy that is open. The same identity checks run on every call.

**3.3 Profiles** (*your decision*). Making `core` the default would halve discovery cost, but hides Serum, samplers and plug-ins unless asked for. I would keep `full` as the default until 3.1 and the new operations have been used for a while.

### Phase 4: for the person at the computer

**4.1 README** as a one-page quick start, with the current reference moved unchanged to `docs/REFERENCE.md`.
**4.2 Claude Code and Claude Desktop setup** next to Codex, including installing the skill (*needs Windows*).
**4.3 `rollback` without a ticket** reverts the latest change (build now).
**4.4 Start from an empty, unsaved Set** without a manual Save As (*needs Live*).

## 3. Order and acceptance

| Step | Done when |
|---|---|
| 1.1, 1.3, 1.5 | The benchmark batch costs under half its current input tokens across dry run and apply |
| 1.2 | The same batch uses at least 60% fewer Live requests, and every existing conflict, interruption and rollback test still passes |
| 1.4 | Copy and rollback restore an identical Set fingerprint for MIDI and audio on the simulator |
| 2.1 | Known test signals return the expected loudness and band |
| All | Existing tests pass. New behaviour has tests, including refusals |
| *Live* items | Confirmed on a disposable copy in Live 12.4, with timings added to `LISTENING.md` |

## 4. What I will leave alone

- Protection of the original Set, reservations and hash checks
- The pinned upstream revision and the Remote Script, so there is nothing to reinstall in Live
- Existing tool names and arguments. Everything above is additive
- Real-time capture. Live's API offers no faster-than-real-time render, so the saving has to come from fewer passes

## 5. Risks to check in Live first

1. Whether batch readbacks settle as fast without the scans between steps. Those scans may be hiding a timing dependency.
2. Length and position of copied clips, looped and unlooped, warped and unwarped. Upstream's notes record several special cases in 12.4.
3. Display values on third-party plug-ins. Upstream tested stock devices only.

## 6. Results

Measured on the simulator with the same 24-track benchmark as section 1: 4 instrument parts with 8 clips and 512 notes, plus 8 mixer settings.

| | Before | After |
|---|---|---|
| Input tokens, dry run and apply | 6,836 | 3,460 |
| Live requests, apply | 850 | 342 (−60%) |
| Live requests, rollback | 633 | 237 (−63%) |
| Full Set scans, apply | 34 | 2 |
| Four bars of kick, snare and hats, whole call | 1,069 tokens | 74 tokens |
| Copy a 16-bar section twice on every track | not possible | 60 tokens |
| Tool list, `full` | 11,915 tokens, 56 tools | 11,236 tokens, 57 tools |
| Tool list, `core` | 5,304 tokens, 24 tools | 5,229 tokens, 25 tools |

- **Input tokens missed the target slightly**: 50.6% of the original, against a target of under half. `apply=true` skips the separate dry run and costs about the same as the dry run alone.
- **Tool list savings are smaller than planned.** The slimmer schemas worked, but the new options use most of what they freed.

In Live, on a 20-track Set with 15 steps:

| | Before | After |
|---|---|---|
| Write | 18.3 s, 716 requests | 8.3 s, 332 requests (−54%) |
| Rollback | 13.1 s, 518 requests | 5.4 s, 228 requests (−56%) |

- **Live requests missed the 60% target**: 54% fewer to write and 56% fewer to roll back. Time fell by 55% and 59%.
- All three risks in section 5 were tested. Batches settled without the scans between steps. Copied audio needed two fixes for unwarped clips. Displayed values worked on the plug-ins tried, with a few refusals. Details are in the [listening log](LISTENING.md#held-plans-section-copies-and-displayed-values).

| Item | State |
|---|---|
| 1.1–1.6 Composing and arranging | Built, checked in Live |
| 2.1 `measure` | Built, checked in Live. Reference comparison only on generated signals |
| 2.2 `mix_report` | Not built. Needs Live |
| 3.1, 3.2 Schemas and optional `session` | Built |
| 3.3 Default profile | Unchanged. Your decision |
| 4.1 README and reference | Done |
| 4.2 Claude Code and Claude Desktop setup | Not built. Needs Windows |
| 4.3 `rollback` without a ticket | Built, checked in Live |
| 4.4 Empty, unsaved Set | Not built. Needs Live |

### After the first real remix

An agent tried AMLL on a 34-track song and could not edit anything. Its feedback led to these changes. Measurements are in the [listening log](LISTENING.md#a-plug-in-heavy-song).

| Feedback | Change |
|---|---|
| Every edit failed with `Incomplete Live batch` | Fixed. Songs with more than 4,096 device controls now scan |
| Not reported, found while checking the fix: rollback refused in Sets with a Max LFO | Fixed. Values driven by a Macro or modulator are ignored |
| Not reported, found the same way: section copies refused after a tempo change, or over one clip at the edge | Fixed. Unheard ends may differ, and `"crossing":"skip"` leaves edge-crossing clips out |
| Errors gave no cause | A refused read names the path and Live's reason. A changed Set names what changed |
| Cleanup said only `CheckFailed` | Same cause, fixed. A deferred cleanup now gives its reason |
| No detail while Live restarted | Says that Live is not answering and what to do next |
| `capture_s` read as playable length | Results include `audio_s`. `hear` states the length when the offset is too large |
| No sample paths in a track's clip list | `inspect_set(track=...)` lists each file once |
| Echo Feedback and Dry Wet could not be automated | Added with 23 other stock controls. Matched to a saved file, not yet written in Live |
| Unclear `sampler_info` and tempo refusals | Reworded |
| Two different counts of full-scale samples | `measure` now states its threshold |

`prepare_remix` still takes about 20 s on this song. That has not been looked into.

## Sources

- [Anthropic: Writing tools for agents](https://www.anthropic.com/engineering/writing-tools-for-agents), on choosing tools, returning useful context and token-efficient responses
- [Pinned upstream, ableton-live-mcp v2.5.2](https://github.com/CanArslanDev/ableton-live-mcp/tree/dbdd30dfa30977b266b77f9b5be9a5d467e7b104). Its code and `CLAUDE.md` record measured Live 12.4 behaviour for clip copies, display values and stem capture
- [Cycling '74 Live Object Model](https://docs.cycling74.com/apiref/lom/)
- [LISTENING.md](LISTENING.md) for all *Live* timings
