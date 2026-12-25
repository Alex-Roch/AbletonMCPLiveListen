# AMLL reference

The full manual. Start with the [README](../README.md) for a short introduction.

A Windows Python companion for Codex and Ableton Live 12.4. Write editable clips and devices in a verified working copy, hear the stereo Arrangement and compare changes in context. The repository contains code and [listening notes](../LISTENING.md). Music, recordings, local settings and decision files stay on the workstation.

The repository is [Alex-Roch/AbletonMCPLiveListen](https://github.com/Alex-Roch/AbletonMCPLiveListen). The MCP server ID remains `ableton_live`. The examples use `%LOCALAPPDATA%\AbletonMCPLiveListen` for a permanent installation.

**Upgrading from Glass Steps**. An existing installation can stay in its original directory. To migrate, place the checkout in the new folder, run `app\Setup.ps1` without surface flags to build its environment and update the paths in the existing Codex block. Keep the same remix directory and Remote Script. Preserve the matching `work\remote-owned.json` receipt for removal. Never move a virtual environment or rename sample folders inside Live projects. The old `GLASS_STEPS_RUNS`, `GLASS_STEPS_LIBRARY` and `GLASS_STEPS_CACHE` settings still work. The corresponding `AMLL_` variables take priority. Start a new Codex session and verify the open Set before writing.

## Remix an existing Set

Open the saved song in Live and stop playback. Ask Codex to start a remix.

> Use ableton_live to develop a remix of the open Set. Work on a verified copy. Listen to bars 1–8, try a gentle answering phrase on a stock instrument and compare it in the mix. Keep it only if it improves the groove.

AMLL starts with `remix_status(overview=true)`. Inspection alone never makes a copy. Codex reuses a verified remix. For a saved original, the default is `prepare_remix()`. Python creates a unique sibling such as `Song Remix-8c4d9012.als`, checks the bytes, registers the copy and asks Windows to open it in Live. **Opening a different Set clears Live's Undo history.** The original file stays untouched. Keep it available and unchanged. Both Sets share project media and backups.

- Leave one Live 12 window open. The command checks the saved window title, Live transport, source identity, and Windows .als association. It won't save the source, dismiss a prompt or overwrite a file. It reconnects after Live reloads the Remote Script. A slow load may take longer than the 30-second check. Wait for the load, then run `remix_status` again. Before writing, require the exact copy path, session and `protected=false`.
- For a standalone Python launch, use the setup variables below, including the same `AMLL_RUNS` as Codex, then run `& $python -B .\app\companion.py remix`. Disconnect other bridge clients first. A retry can reuse an unopened, byte-identical reservation.
- For unsaved work, an unrecognized title or a separate project, use `new_destination` and Live **Save As** to the returned path. Verify the resulting session before continuing. For a duplicate you already made in Explorer, open it before editing and supply the absolute original and copy paths to `register_copy`. The files must still have identical bytes.

## See the whole song

`song_map` reads the saved Set and returns one compact page. It needs no playback, changes nothing and works on an original as well as on a copy.

- **sections**: bars, how many layers play, which tracks come `in` and go `out`, the usual kick and snare beats, and the earlier passage a section `repeats`, with the layers it goes `without`. Sections follow your locators if there are at least two. Otherwise they start where enough layers or the snare change on a four-bar line.
- **tracks**: probable role, group, fader level, the bars in which it sounds, the instrument or main sample, and whether it is muted, ducked or has automated volume
- **sidechain**: each trigger, what it ducks, with which device and tap, and whether that device is off

Numbers in sections are track indices. Roles come from names, sounds and drum pads, so an unusual name can mislead them. "Half time" and similar labels describe where the snare falls. The fader level is not loudness. Session clips, chance and automated mutes are not followed. `unsaved` means Live holds newer changes than the file.

**Put a new track in a group.** Add `"group":"Instruments"` to a new `part`. Live has no command to move a track, so AMLL creates it in the right place. The group's ducking and effects then reach it.

**Duck from the new kick.** `{"op":"effect","track":"sub","effect":"Compressor","sidechain":"Drums","tap":"Kick"}` adds a Compressor keyed from one Drum Rack pad, so hats and snares do not trigger it. `tap` is the pad's name or `Pre FX`, `Post FX` (default) or `Post Mixer`. Set Threshold, Ratio and Release with `controls`. A wrong name lists what Live offers and leaves nothing behind. On a scratch Set in Live 12.4 this lowered a held chord by about 21 dB on each hit with the drum track muted.

The Live API cannot change the sidechain source of a plug-in. For those, change what the trigger track plays, or use Compressor.

## Replace a pattern in place

**Clear a section.** `{"op":"clear","track":"Kick","bar":17,"bars":16}` moves the clips in those bars to a muted, grey track named `(old) Kick`, at the same positions. Clips crossing the edge stop the plan unless you set `"crossing":"skip"`. Later clears of the same track reuse the old track where it has room. `remove_retired` deletes it with the other retired tracks. Rollback copies the clips back. Live gives them new internal numbers, so edits made before the clear can then no longer be rolled back automatically.

**Place audio hits.** `{"op":"hits","track":"Kick","bar":17,"bars":16,"grid":"x.........x....."}` puts a one-shot on every `x`. The grid works as in `part`, without velocities. Without `clip` or `path` it uses the file the track plays most. `clip` picks another clip of that track, and `path` a WAV, AIFF or FLAC, which is copied into the project first. `length` in beats shortens the sound and `gain` (0 to 1, where 0.4 is 0 dB) sets its level. A hit stops where the next one starts, and never rings past the section. Because the track stays the same, its effects and everything it triggers stay the same too.

## Compare sounds for one part

`compare_sounds(track="Reese", bar=17, bars=2, options=[...])` plays the part on its own instrument (A) and on one to three others (B to D). Each option is a clone of the track with only the instrument swapped, so effects, group, sends and automation of the mixer stay. AMLL records each one alone, matches its loudness to A with the fader, then records it in the full mix. You get up to four seconds of each, with loudness, band balance and low-end width measured alone, plus a note on silent sounds and on basses with almost nothing above the bass range. The Set is restored afterwards.

```json
{"track":"Reese","bar":17,"bars":2,"options":[
  {"name":"Drift","controls":[{"name":"LP Freq","display":"400 Hz"}]},
  {"source":"live","name":"NAME.adg","key":"KEY FROM preset_search"},
  {"source":"serum","name":"NAME","key":"KEY FROM preset_search"}]}
```

`compare_sounds(ticket=..., keep="B")` puts that sound in place for the whole song at the matched level and retires the old track. It is one edit with its own rollback. Automation of the old instrument's own controls cannot follow. In a batch, `{"op":"swap","track":"alias","sound":{...}}` does the same for a fresh clone.

## Finish a remix

Call `save_remix`, then `finish_check`. It compares the last save with the untouched original and returns only what is still open:

- **ducking**: a sidechained device that is now off, a trigger track that went silent or runs out of clips, and new tracks outside the ducked group. In Live 12.4 a muted track still feeds a sidechain tapped Pre FX or Post FX. Muting stops only a Post Mixer tap, and muting the group around the trigger stops neither. The Live API does not show a plug-in's sidechain source, so this comes from the saved file.
- **switched_off**: other devices that were on in the original
- **muted_leftovers** and **retired**: tracks that no longer play
- **missing_in_repeats**: layers absent where most of an earlier eight-bar block returns. Gaps the original already had are left out.
- **unclear_names**: new tracks whose name says nothing about their role
- **soloed**, **pending** and **unsaved**

Each point can be deliberate, so nothing is blocked or changed. The owner's style lines come back with it. AMLL does not judge them. Bass placement, for example, is left to the agent and the style file.

**Retiring a replaced track.** `{"op":"retire","track":"Old drums"}` in `compose_batch` mutes the track or group, colors it grey and puts `(old)` before its name. It rolls back like any other edit. A track that triggers a sidechain is refused. Play the new kick there, or mute it with `set` and keep it as a silent trigger.

**Removing retired tracks.** `remove_retired` saves the copy, writes `<name> complete.als` beside it, checks that file and then deletes the retired tracks and saves again. It refuses when another track still takes a signal from one of them. Tracks the original already named `(old)` are never touched. Earlier tickets cannot be rolled back afterwards. Open the complete version to get everything back.

`save_remix(from_start=true)` puts playback at bar 1 before saving.

**After an update.** `remix_status` compares the running code with the installed files and returns `restart_needed` when they differ. Quit the agent app fully and start a new session.

## Faster composing, arranging and measuring

Checked in Live 12.4 on a 20-track copy. See the [listening log](../LISTENING.md#held-plans-section-copies-and-displayed-values).

**Write a plan without sending it twice.** `compose_batch` holds a checked dry run. Write it with just the request ID and revision. To check and write in one call use `apply=true`. A failed check writes nothing either way. If the connection drops, resend the operations.

```json
{"request_id":"answer-01","revision":"REVISION FROM THE DRY RUN"}
```

**Drums as a grid.** In `part`, use `grid` in place of `notes` or alongside it. Keys are MIDI notes. `x` is velocity 90, `X` 115, `o` 55 and `.` a rest. `1` to `9` are nine even levels from 14 to 127. `vary` (0 to 30) moves each velocity by up to that much, always the same way for the same grid. `swing` (0 to 0.5) delays every second step by that share of a step. The three letters are only a shorthand: `notes` rows and `patch` take any velocity from 1 to 127 on any instrument. Spaces and `|` are ignored. `step` is in quarter notes, 0.25 by default. A short row repeats to fill the clip.

```json
{"op":"part","track":"Drums","name":"Beat","bar":1,"bars":4,"grid":{"36":"x... x... x... x...","38":".... x... .... x...","42":"x.o."}}
```

**Chords.** Any `notes` list accepts a list of pitches in the first position, such as `[[57,60,64,67],0,4,80]`.

**Repeat a section.** `{"op":"copy","bar":1,"bars":8,"to_bar":9,"times":2}` copies bars 1-8 to 9-16 and 17-24 for MIDI and audio on every track. Limit it with `tracks`. Destinations must be empty. Clips crossing the edge of the section stop the plan, which names them all. Set `"crossing":"skip"` to copy the rest and get those listed under `left_out`. Clip envelopes come along. Track automation does not. Frozen tracks can be copied and stay frozen.

**Names and displayed values.** `track` accepts a unique track name. In `controls`, `index` is optional when the name is unique, and `"display":"800 Hz"` can replace `value`. Volume, pan and sends accept text such as `"-6 dB"` or `"25L"`. Plug-ins with unusual displays still need raw values.

**Checks.** A batch scans the Set before the first write and after the last one, and stops if anything outside the plan changed. Each step still reads back its own result. An outside edit during a batch is therefore found at the end.

**Report on the mix.** `mix_report(bar=33, bars=8)` records every sounding track, every group that changes the sound, the returns and Main, then measures them. It adds one temporary track per part and removes them again. Up to 23 parts fit in one pass, so a full section may play two or three times. Nothing in the Set changes.

| Field | Meaning |
| --- | --- |
| `tracks` | One row per track: group, fader, pan, level in LUFS as heard, peak, width, strongest band, how much is covered and by what, and its state (solo, automated fader, devices off, bypasses its group) |
| `bands` | Up to three leading tracks in each of nine frequency ranges |
| `compete` | Pairs within 6 dB of each other in one range, with the percentage of the rarer track's time |
| `not_heard` | Every silent track and why: muted, in a muted group, not soloed, no clips here, or not routed to Main |
| `main` | Loudness, true peak, dynamics, balance and stereo of the section |
| `take` | The recording of Main, for `hear` or `measure` |

How it works: each part is split into 0.1 s moments and nine frequency ranges with an FFT. A track's own output comes before its group's effects, so AMLL also records the group and applies its gain, per moment and range, to the tracks inside. A bass that is ducked by its group is judged as ducked. `peak_db` and `side_to_mid_db` describe the track's own output, before its group.

`covered_pct` counts the moments and ranges in which everything else is at least 10 dB louder, weighted like loudness. A high value is normal for a pad or a reverb and a problem for a lead. Processing on Main is not split between tracks. `compare_bar=65` measures a second section of the same length and lists the tracks whose level moved by at least 1 dB against the mix, plus those that play in only one of them. Clear solos before comparing.

**Measure a take.** `measure(take=...)` returns loudness, true peak, dynamics, band balance and stereo from a recording you already have. `measure(ticket=...)` shows A and what B changed. `reference` accepts a local audio file and adds EQ Eight suggestions. Nothing plays and nothing leaves the computer. Measure a take before the next listen, because older takes are released.

**Shorter calls.** `session` defaults to the open verified copy. `rollback()` without a ticket reverts the latest change still in place. Calling it again goes one step further back. A clip you have opened since may stay open in Live.

## Compose an editable section

In a fresh Codex session try this request.

> Use $amll on a verified copy. Hear the first eight bars. Keep the main hook, then write a four-bar answer using sounds from this project. Show me the dry run, apply it if safe, hear it in context, and save only if the groove improves. Keep the MIDI editable.

Choose the workflow by the musical question.

- **Compose** writes related changes together with no recording. Follow with `listen_preview` on the section that matters. Leave a good result in place or use `rollback(session,ticket)` immediately. No pending decision blocks the next batch.
- **Audition** uses the existing `try_*` tools for a single change. Hear the pair and submit a decision.
- **Mix** applies related changes with one comparison. Use `mode="mix"` and top-level `bar` and `bars` for a shared 1–16 bar window. Use `hear(session,ticket=...)` then `decision`. Finish this before the next edit.

### Example batch

Pass this to `compose_batch` on a verified 4/4 copy with Operator available. Substitute the actual session and a fresh request ID. The default dry run resolves tracks, checks the plan and estimates playback seconds excluding setup and pre-roll. Read `deferred` for checks requiring a loaded device. Then send only the `request_id` and the returned `revision`. Resending the same payload with `dry_run=false` and the `revision` also works. Check `verified`, track aliases and readbacks before proceeding.

```json
{
  "session": "SESSION",
  "request_id": "answer-01",
  "intent": "Leave room for the source hook between the two replies",
  "operations": [
    {"op":"part","alias":"lead","instrument":"Operator","name":"First","bar":1,"bars":2,"notes":[[60,0.25,0.5,87],[72,1,0.5,89]]},
    {"op":"part","track":"lead","name":"Answer","bar":3,"bars":1,"repeat":2,"notes":[[64,0,0.25,70]]}
  ]
}
```

| Operation | Targets and units |
|---|---|
| `part` | `bar` starts at 1. `bars` is 1–128 per clip, ending by bar 4096. Use 1–256 notes per clip as [pitch, start, duration, velocity] or objects with pitch, start_time, duration, velocity. Start and duration are clip-relative quarter notes. Repeat 1–32 adjacent, separately editable clips. Split dense material at phrase boundaries. |
| `part` destination | Supply a zero-based MIDI track index, a unique track name or an earlier alias for an empty span. For a new track supply alias and a [supported instrument](../app/edits.py), including Simpler with `voice` or Drum Rack with `pads` using the existing sampler schemas. Tracks append in order. |
| `patch` | Supply track, clip index, bar, bars and up to 128 changes by note_id from `clip_notes`. Old and new notes must fit in the window and clip. Trimmed or repeating loops and same-pitch overlaps are refused. |
| `set` | Use field and value. Tempo is BPM without a track in Compose only. For a track use volume 0–1 or text such as "-6 dB", pan −1 to 1 or "25L", mute or solo booleans, name or color_index 0–69. |
| `controls` | Track, zero-based device and up to 24 parameters. Give the exact name, an index if the name is not unique, and a raw `value` or a `display` such as "800 Hz". Use enabled, unautomated controls, including Device On where exposed. |
| `effect` | Append a supported stock audio effect to a track. Inspect controls after loading. |
| `clone` | Copy an audio/MIDI track or a nested group with Live's native Duplicate Track. Specify name, alias, clips (`all` or `empty`) and automation (`preserve`). Put clones first, parents before their children. |
| `send` | Set a track send by exact name and zero-based index from `inspect_set(track=...)`. Raw level 0–1 or text such as "-12 dB". Automated or disabled sends are refused. |
| `copy` | Copy the clips in `bar` to `bar + bars - 1` to `to_bar`, `times` in a row (1–16), on `tracks` or on every track. Destinations must be empty. |

### Reuse a sound, solo it and set its space

To hear two parts together without leaving them soloed, use `listen_preview(session,bar=1,bars=2,solo=[9,13])`. Supply 1–16 distinct zero-based track indices with no existing solos or pending comparison. This captures through Main with Live's solo routing, including audible returns. AMLL records the previous state, clears the solos it applied and verifies restoration, including on ordinary errors and cancellation. A lost connection can prevent cleanup. Check the Set and local solo journal after interruption. Use a normal preview to judge the full mix. For persistent solo use one `{"op":"set","track":9,"field":"solo","value":true}` per batch. Set it false to clear or roll back the change.

These example operations add a quiet response on the study's Operator chain. Adapt the source and send to the open Set. Pass them in the same dry run and apply workflow above. Use Mix for a two-bar A/B.

```json
[
  {"op":"clone","track":9,"alias":"reply","name":"Soft echo","clips":"empty","automation":"preserve"},
  {"op":"part","track":"reply","bar":1,"bars":2,"name":"Late glass","notes":[[62,6.75,0.25,65],[59,7.25,0.3,50]]},
  {"op":"send","track":"reply","index":0,"name":"A-Reverb","value":0.57},
  {"op":"set","track":"reply","field":"pan","value":0.27},
  {"op":"set","track":"reply","field":"volume","value":0.51}
]
```

- All numeric inputs refer to the **pre-batch track order**. Live inserts each duplicate immediately after its source. Further clones of the same source go closest to it. Use aliases in that batch. Read the returned final indices and refresh the overview before later operations.
- Start stopped with the source and all children disarmed and unsoloed. Stop Session playback and queued clips. `inspect_set(track=...)` includes the selected track's Session clips, freeze state and parent, plus descendant indices for groups. It also lists each distinct audio file once under `files`, and every audio clip's `file` is an index into that list. Returns and Main are outside the numbered track list.
- `clips` applies to both Arrangement and Session by default. Override `session_clips` with `all` or `empty` to separate them. Emptying affects only the corresponding clips and clip envelopes on the duplicate. The native chain, mixer, routing and track automation are retained. Audio clips share media. Frozen tracks and groups containing them require full copies and stay frozen. Unfreeze the copy in Live for MIDI or device edits.
- For a group, address copied members by mapping aliases to their **original absolute track indices**. The example below copies tracks 11–14, including the subgroup at 13, keeps Session slots and writes to the cloned child of that subgroup. Substitute your own indices and notes. This is one `operations` array for `compose_batch`.

```json
[
  {"op":"clone","track":11,"alias":"drums","name":"Drum copy","clips":"empty","session_clips":"all","automation":"preserve","member_aliases":{"pulse":14}},
  {"op":"part","track":"pulse","name":"Last pickup","bar":1,"bars":2,"notes":[[36,7.6875,0.16,75]]}
]
```

Check the final alias indices after inserting multiple copies. A copied group is removed as a unit on rollback. The bridge first checks the member IDs, grouping, freeze state and Session content. A changed Session clip blocks reversal before dependent mixer edits are touched. Session copying does not launch clips or add a Session recording workflow.
The bridge compares exposed controls, samples, timing and content. Hidden plug-in state and every automation lane cannot be verified. Some Simpler duplicates expose fewer pitch and filter envelope controls. AMLL warns on the observed difference involving complete, unautomated envelope banks. Within a batch it resolves shared top-level Simpler controls on a clone by unique name, bounds, quantization and source value. A changed index is reported. Missing or ambiguous controls stop the edit. Inspect again before later changes. If duplication or verification fails midway, check the reported recovery state before proceeding. The bridge leaves uncertain material for inspection.

Up to 32 operations and 64 expanded steps per request. The revision covers the request, open Set identity, file metadata, visible state and input sample fingerprints. Inspect target indices and names, especially for duplicate names. Keep hands off Live. Browser availability, opaque plug-in state and concurrent UI actions limit what can be checked in advance.

**Recovery**. A local request claim and per-step inverse records precede writes. A timeout retry must reuse the same request ID and payload. A historical receipt is evidence of the previous attempt. Recheck current state. A stale plan requires another dry run. For a failed step, read `recovery`. AMLL tries to reverse verified steps in reverse order. A disconnect or incomplete write can leave partial changes. If Live stalls during a take, AMLL keeps trying to stop it for a minute and only then removes its recorders and arms your tracks again. If Live takes longer than that, stop it yourself, delete the tracks named `MCP Rec`, arm your own tracks again and call `rollback` if a trial edit is still there. Stop on uncertainty and inspect the ticket, journal and working copy. Only retry a corrected plan with a new ID after checking recovery. Rollback depends on unchanged objects in the same open Set and does not survive a reload. Save accepted work with `save_remix`.

**Scope**. Use existing specialist tools separately for plug-in loads, presets, automation and expression. Locators and destructive range replacement remain outside this batch API. The [reversible study benchmark](../app/benchmark_composition.py) uses project samples and a stock synth. Set `AMLL_RUNS` as below, disconnect other clients, open a disposable verified 120 BPM 4/4 Study with the required tracks and run `& $python -B .\app\benchmark_composition.py --test-copy SESSION`. See [measured results and fixture requirements](../LISTENING.md).

## First listen and edit

1. Inspect the verified copy with `remix_status(overview=true)`. Request `inspect_set(devices=true)` only if you need the device browser.
2. `listen_preview(session,bar=1,bars=8,pre=1,tail=0,blocks=4)` captures Main via Resampling and returns measurements and up to 16 seconds of native audio. For longer takes continue with `hear` and offset in seconds. The separate `listen` and `hear` calls still work. Each block carries up to four seconds of stereo PCM at 24 kHz. If resampling would overload PCM, AMLL attenuates the delivery to 1 dB of headroom and reports the gain. All blocks and both sides of one ticket delivery share that gain. Separate calls can differ. Raw audio and diagnostics are unchanged. If the client presents only text, use a short manual attachment or report measurements only. No extra service or paid adapter is enabled.
3. Use one `try_*` operation. Each produces fresh A/B recordings, exact ranges, signal checks and a ticket. Use `hear` for both, including any relevant approach and landing. Use raw `range.wav` to judge dynamics. For tone, both `matched-A.wav` and `matched-B.wav` live in take B. These use equal RMS and preserve the raw levels separately.
4. Submit `decision(session,ticket,choice,heard,confidence)`. Choose `keep`, `refine` or `revert`. The last two restore the earlier version. Replay ambiguous comparisons or retain A. A pending pair blocks further auditions. `rollback` can recover a verified edit while the same Set and object IDs are still live. Stay in the same open Set except when following the saved-version workflow below.
5. After several changes hear 8–16 bars again. Review longer arrangements in sections. Save only the verified copy. Keep original media available or use Collect All and Save on the copy for a portable project.

## Saving and switching Sets on Windows

Call `save_remix(session)` to save all unsaved changes in the stopped, verified working copy. Finish any pending ticket first. A clean Set needs no write. Inspection and target reads remain read-only.

For device automation, pitch bends and MPE, use the following workflow.

1. Call `save_remix` before reading targets. Use the hash from the fresh target read.
2. Stage the edit. With `automatic=true` (default), AMLL captures A, asks Live to save the working copy if the temporary recorder marked it modified, and checks the saved baseline. It creates a sibling `Automation-…als`, opens it and reconnects. **Switching Sets clears Undo.** Stay hands off until the decision finishes.
3. When `opened=true`, call the matching comparison tool. AMLL captures B, saves the candidate through Live if needed and checks the saved points. Use `hear(session,ticket=...)` before deciding.
4. Keep leaves the saved candidate open. Revert, refine or pending rollback reopens A and verifies the baseline hash, saved automation and target readback before releasing audio. The rejected sibling Set stays on disk. A slow load can return `opened=false` or `complete=false`. Wait for Live, verify the exact path and pending ticket via `remix_status`, then continue the comparison or retry the decision. Never stage a duplicate to resume.

Windows must have one visible Live 12 window, the English **Save Live Set** menu entry and a matching .als association. Python looks up the enabled command each time and sends it directly to the verified window. This requires the desktop application. There are no screenshots, simulated keys, mouse clicks or automatic responses to dialogs. The bridge checks the saved path, window title and file contents. If Live shows a dialog or an unexpected change, stop and inspect it.

For manual switching, save the working copy first and pass `automatic=false` to the stage tool. Open the returned `open_in_live` file before comparing, keep on B or reopen the unchanged baseline before rejecting. Protect unrelated work if a recording leaves Live modified. The original song remains protected in either mode.

## Automatic recording cleanup

Finish any A/B or level-matched listening **before** submitting a decision. Both sides remain available while the ticket is pending. After a successful decision or verified rollback, AMLL releases the unused resampling audio.

| Event | Audio kept |
| --- | --- |
| Keep | B becomes the latest accepted take |
| Revert, refine or rollback | The rejected B is released. A remains available after a pending trial |
| New standalone listen | The latest context replaces the previous one |

The latest context, current winning take and active baseline can overlap. Once a take is superseded, its eligible raw recording, range and tail copies can be deleted. Both matched files are temporary. Decision notes, measurements, checksums, MIDI and rollback data stay on disk. Old take IDs may refer to released audio. Capture again if needed.

AMLL records ownership at capture time. It checks the project boundary, newly saved Sets, visible Arrangement and Session clips, take lanes and nested Simpler sources. It checks file identity and SHA-256 under an exclusive Windows handle before deletion. Busy, changed, linked or referenced files are left in place. The `cleanup` result reports bytes freed, skipped files or a deferred check. A deferred check gives its reason. The new take is still good, only older audio stays on disk. Previous installations' recordings, imported samples and MRecorder files are outside this policy. Interrupted operations and uncertain files can still need manual review.

Keep hands off Live while AMLL works. Live's Undo history, unrelated projects and opaque plug-in state cannot be fully inspected. Avoid reusing temporary recordings as project media. To retain all future audio, add `AMLL_KEEP_AUDIO = '1'` inside the existing MCP `env` table and start a fresh Codex session. The storage cap still applies.

## Low-overhead sessions

> Use my open verified fork exclusively. Start with remix_status(overview=true) and resume from project_recap. Inspect only the relevant tracks. Use the direct tools and reuse=true while the mix is stable. Hear the section, audition one change at a time, and keep a short brief for next time. Stop if the copy identity is uncertain.

- `remix_status(overview=true)` combines the copy check and the `inspect_set()` summary. Check `protected`, the Set path and pending tickets before proceeding. Skip the separate overview in this workflow.
- For new MIDI phrases each note can be a four-value row `[pitch,start_time,duration,velocity]`. For example, `"notes":[[60,0,0.5,92],[67,0.75,0.25,78]]` plays C then G. Times use quarter notes relative to the clip. The original named fields still work. For edits to existing notes use the IDs and named changes from `clip_notes`.
- `hear(session,ticket=...)` delivers the raw A and B audio from a completed pair in one call. Use `blocks=1` for up to four seconds each or `blocks=2` for up to eight. All A blocks precede all B blocks. Use the same `offset` in seconds for both. If A is already in context, request just B by take. Use single takes for matched audio or tails.

- `inspect_set()` returns track indices, clip counts, beat spans, devices and outputs. For a single track request `track=5`. `clip_notes` and `device_parameters` return paged rows in the listed column order. Use `offset`, `limit` and a parameter name `query`. Request `detail=true` for the former full responses, including IDs. This also works on listens and trials. Full reports stay on disk.
- `project_recap(session,limit=5)` summarizes prior decisions, including capture times and the interval from audio delivery to decision. This interval includes tool overhead. Supply `brief` to persist up to 800 characters of musical direction, constraints and next steps. History is shared by the reservation's versions. Verify current state before acting on it.
- `listen` returns a take ID. A completed audition returns `a.take` and `b.take`. Use `hear(session,take,offset=0,blocks=2)` for up to eight seconds in one call. Each of up to four blocks carries at most four seconds. Check that all blocks actually arrive. Use one block at a time if necessary.
- For a continuous, hands-off pass, set `reuse=true` on each listen and direct trial. AMLL can reuse a baseline for up to 120 seconds on one connection. It checks the Set, save timestamp and size, visible state, local sample file metadata and hashes of the listening files and report. Keeping an edit can promote B. A verified revert can reuse A. B is always freshly captured.
- A shorter A can come from the previous Live capture when the requested audio and tail are covered and both passes start playback on the same beat. For example, listen to bars 1–8 and then try an edit on bars 2–3 with one bar of pre-roll. Both play from bar 1. A trial starting at bar 5 with one bar of pre-roll needs a new take. The bridge copies exact stereo frames. The response shows the original `capture_beats`, requested `beats`, `reused=true` and zero new capture time for A. The full report records `context_take`. Only skip hearing A again if you have already heard that exact interval in context.
- Reuse defaults off. Calling `remix_status` clears the cache. Refresh after any human input, reload, patch change, sample replacement or uncertainty. The bridge cannot detect every nested control, free-running device, external signal, plug-in edit or envelope. Visible MIDI chance, velocity deviation and overridden automation disable reuse. A checked fingerprint still guards each edit.
- Start with eight bars, one or two for a detail, four for a phrase or transition and longer for a section review. Batch a new instrument or preset and its MIDI in the same trial. No new screenshots are needed for ordinary direct edits.

### Lasting preferences

`style.md` holds the owner's preferences for every song: names, devices to keep, groove, mix habits and things to avoid. It sits in the `AMLL_RUNS` folder, which Setup points at `Documents\Ableton\Remix Copies`. Without `AMLL_RUNS` it sits in `work\sessions`.

- `remix_status(overview=true)` returns it as `style`. Comments and empty sections are left out, and nothing is added when there is no file.
- `style()` returns the path and text. The first call creates the file from [the template](../app/style-template.md).
- `style(add="Bass lands on beat 1", section="Groove")` adds one line. `remove` takes one full existing line, and both together replace it. Every other line stays as written.
- Up to 3,000 characters are sent. A line can have 240.

These are preferences for the agent, not checks that AMLL enforces. Genre-dependent rules, such as where the bass lands, belong here and not in AMLL itself. A request in the chat takes priority, and nothing in the file changes how originals are protected. Use the `brief` in `project_recap` for notes about one song.

Git ignores `style.md` and its copies anywhere in this checkout. The template is the only version that belongs in the repository. A file renamed to something else, or added with `git add -f`, is not covered.

### Smaller responses and tool lists

Use `device_parameters(track=8,device=0,brief=true)` for index, name, value, display string and availability. Add `query="Transpose"` for a known control. Omit `brief` for bounds, quantization and automation state. Paged numbers omit redundant decimal zeros. No fractional values are rounded.

Both `device_parameters` and `clip_notes` return a `revision` on paged reads. Pass it as `since` with the same arguments. Live is read again on every call. When `delta=true`, update the previous page by parameter index or note ID. Empty rows mean nothing changed on that page. When `delta=false`, replace the whole page. Changes in target, query, layout, page membership or total count trigger a full page. Only the last 16 revisions are held per connection. Request `detail=true` to bypass paging. Revisions never authorize edits or determine audio reuse.

The full 63-tool catalog is the default. For dedicated MIDI writing and basic mixing sessions, add `AMLL_PROFILE = 'core'` inside the existing `env = { ... }` table of `[mcp_servers.ableton_live]` and start a fresh Codex session. This advertises 31 tools covering copy protection, lasting preferences, the song map, the closing check, composition, listening, measuring, the mix report, MIDI, stock instruments and effects, parameter edits, decisions and rollback. Remove the variable for specialist sample, plug-in, preset, automation, MPE and streaming tools. Finish pending decisions before switching. The profile changes discovery only and is not an access control.

### Performance benchmark

For a read-only check on any open Set, close other bridge clients and run the following in PowerShell. It reports discovery size, status and overview time, Live requests and response size. This check does not record, edit or print project details.

```powershell
$root = Join-Path $env:LOCALAPPDATA 'AbletonMCPLiveListen'
$env:AMLL_RUNS = Join-Path $env:USERPROFILE 'Documents\Ableton\Remix Copies'
& "$root\work\upstream\.venv\Scripts\python.exe" -B "$root\app\benchmark.py" --read-only
```

Use only the disposable 120 BPM study copy with Study Rim at track 5 and Study Glass at track 8. Leave Live stopped and give the benchmark exclusive control. The command edits a rim note twice, captures audio and verifies each inverse. It leaves local evidence, recording media and Live history. Close other bridge clients first.

```powershell
$root = Join-Path $env:LOCALAPPDATA 'AbletonMCPLiveListen'
$env:AMLL_RUNS = Join-Path $env:USERPROFILE 'Documents\Ableton\Remix Copies'
$python = Join-Path $root 'work\upstream\.venv\Scripts\python.exe'
$session = Read-Host 'Verified study session ID'
& $python (Join-Path $root 'app\benchmark.py') --test-copy $session --reuse
```

Omit `--reuse` for fresh A on both trials. Totals cover the eight timed MCP handlers, excluding process startup, fixture assertions, audio transfer and reasoning. Calls count Python-to-Live requests. UTF-8 bytes measure the MCP text field only. See [measured results](../LISTENING.md). No remote telemetry.

With the same variables and the same disposable Study copy, run `& $python "$root\app\benchmark_context.py" --test-copy $session` to time eight bars of context, a two-bar mute and rollback. It checks exact equality of the cached samples, confirms a new B recording and verifies the Set and notes afterward. Run `& $python "$root\app\benchmark_dense.py"` for a separate offline CPU test with 32,768 notes and nested racks. The latter never connects to Live.

### Optional MRecorder batches

Use `stream_sections` for several context checks on the same verified, stopped copy. For example, ask Codex to “Check remix_status(overview=true), then use stream_sections for bars 2, 4, 6 and 8, one bar each with one bar of pre-roll. Hear each take and describe how the high answer changes. Leave the Set unsaved.” Use `listen` and the normal edit tools for single passages, A/B decisions and critical timing.

The optional path needs the tested MRecorder 17.07 VST3 at its default Windows location and the matching Live Core Library rack. [tap.py](../app/tap.py) verifies both files by hash. No separate process, editor, audio driver, network stream or extra Python package is needed. An incompatible installation fails closed. Leave the bridge on resampling if either dependency is missing.

- Supply `session` and a `sections` list of objects such as `{"bar":4,"bars":1,"pre":1,"tail":0}`. Use 1–8 fixed-tempo passages, 1–16 bars each, 1.1–65 seconds including pre-roll (bars) and tail (beats), up to 120 seconds total. The 512 MiB evidence budget still applies. Use a short local ASCII evidence path.
- A temporary rack sits **after the last Main device and before the Main fader**. Use a centered, unity, unautomated Main mixer. Limiting and filtering upstream feed this recorder. Separate hardware outputs and monitoring corrections outside the chain are excluded. The bridge disables looping and the metronome for playback, without arming tracks or engaging Live Record.
- Stay hands off through cleanup. The bridge runs a 1.1-second warm-up four beats past Live’s last event, then starts each passage separately. Avoid external gear, free-running inputs and tempo or meter changes. The warm-up can contain sound from devices. Only the requested takes are returned. Live may mark the copy modified and retain undo history.
- MRecorder streams stereo float WAVs to a private local evidence directory. The reader checks PCM during playback, validates the completed files after detaching, then returns take IDs for `hear`. Use `file="with-tail.wav"` to include a requested tail. The model receives completed excerpts. No live PCM is sent over a network. These takes never populate the edit baseline cache.
- The bridge screens buffer boundaries for isolated clicks. A suspect passage gets a fresh Live resampling pass after verified removal. Check each take’s `route` (`MRecorder` or `Live`). The total includes setup, cleanup and retries. Click detection can miss a dropout or reject a legitimate sharp attack. Resampling uses the existing temporary recording track and restores its state. Other errors stop the batch.
- If interrupted, check Main and transport before retrying. A disconnect, new recording or unexpected chain change may leave a generated `AMLL… AMLL MRecorder` rack. After stopping safely, remove only that exact temporary rack if still present. Do not undo into the recording rack or save a copy with it attached. The bridge retains raw files including the excluded warm-up and any rejected takes.

For the disposable Study fixture use the PowerShell variables above and run `& $python (Join-Path $root 'app\benchmark_tap.py') $session`. Add `--bars 2 4 6 8 --pre 1` to test pre-roll. It times independent passes, verifies state, then reports stereo cross-correlation lag and unshifted sample errors. Independent performances can differ. See [the simultaneous signal check and benchmark](../LISTENING.md).

## Simpler and Drum Rack

> Use AMLL on the open verified remix copy. Inspect the Set and listen to bars 1–8. Preview C:\Samples\Rim.wav and C:\Samples\Air.wav. Try a two-bar Drum Rack answer on pads 38 and 42 with the second reply slightly softer. Compare both takes in the mix, keep only if the backbeat still has space and verify the result.

Use `sample_info` and `hear_sample` first. Each creation tool adds one MIDI track, a stock instrument and an editable Arrangement clip. Use `start_time` and `duration` in quarter notes relative to the requested audition. Replace the session and local paths in this tested `try_drum_rack` example.

```json
{
  "session": "<verified session>", "name": "Brush answers",
  "bar": 1, "bars": 2, "intent": "Let a dry rim answer the chord without covering the backbeat",
  "pads": [
    {"note": 38, "name": "Soft rim", "path": "C:/Samples/Rim.wav", "out_seconds": 0.098, "gain": 0.43, "semitones": -4, "choke": 1},
    {"note": 42, "name": "Dust", "path": "C:/Samples/Air.wav", "out_seconds": 0.095, "gain": 0.57, "semitones": -5, "choke": 1}
  ],
  "notes": [
    {"pitch": 42, "velocity": 78, "start_time": 1.725, "duration": 0.25},
    {"pitch": 38, "velocity": 87, "start_time": 2.25, "duration": 0.25},
    {"pitch": 42, "velocity": 74, "start_time": 5.725, "duration": 0.25},
    {"pitch": 38, "velocity": 81, "start_time": 6.25, "duration": 0.25}
  ]
}
```

- `try_drum_rack` supports 1–16 named voices on MIDI notes 0–127. Repeat a note with distinct names to layer sounds on one pad. Add `"nested":true` to put a voice inside an Instrument Rack on that drum chain. Use `one_shot` (default) or `classic`. Set `choke` to 0 for independent playback or 1–16 for a shared choke group. Every note must address a loaded pad.
- `try_simpler` takes the same outer arguments with a single `voice` in place of `pads`. Example voice for the notes above is `{"path":"C:/Samples/Loop.wav","mode":"slicing","regions":16}`. Slicing maps 2–64 equal regions from MIDI 36. For melodic playing use `classic` (default) or `one_shot` and omit `regions`.
- Both tools import unwarped local media under the same format and size limits as audio clips below. Use optional `in_seconds` and exclusive `out_seconds` in the source file. Live reports inclusive frame markers. Set absolute `gain` from 0 to 1 (new voices default to 0.4), `semitones` from −48 to 48 and `cents` from −50 to 50.
- For existing instruments use `sampler_info(track,device)` with zero-based indices. On a rack this lists chains. Add `pad=38` to inspect the pad and obtain its Simpler's `device_id`. Call `try_sampler_edit` with that ID, the same track, device and optional pad, plus session, bar, bars, intent and a `patch` such as `{"path":"C:/Samples/Rim.wav","out_seconds":0.098,"semitones":-4}`. Replacement uses the complete new file unless trimmed. Other edits retain unspecified bounds. Use `choke` only on pads. Changes affect every clip playing that instrument.
- Target one loaded, single-sample Simpler directly on the track or inside Instrument Racks and Drum Racks. Replacement requires a simple unwarped, unsliced source. Existing slicing maps are protected against trimming and mode changes. Automated tuning controls are guarded. Empty devices and multisamples remain unsupported.
- Hear A and B, then call `decision`. Reverting a new track removes the owned track. Reverting a pad edit checks the device and audio identity and restores the previous sample and controls. Imported files remain for Live history. Finish decisions before closing the Set. A reload can invalidate all object IDs. Stop on a stale ticket, reconcile the saved state and inspect fresh IDs before another audition.

### Select one layer

> With AMLL on the verified remix, listen to bars 1–8 and inspect the Drum Rack. Find the Simpler layers of the snare. Try shortening only the noise layer. Compare two bars around the backbeat, check the other layers and revert if the groove loses weight.

1. Use the track and **top-level device index** for every call. `sampler_info(track=12,device=0,pad=46)` returns `targets` for a layered pad. Omit the pad to explore a whole rack. Each target includes a Simpler `device_id`, its name and its route through rack and chain names and IDs. A pad filter refers to the innermost Drum Rack.
2. Pass the chosen `device_id` back to `sampler_info` with the same indices to read its sample. Use that ID for `try_sampler_edit`. The bridge checks membership each time. Inspect again after moving devices or reloading the Set. The ID is valid only in the current Live session.
3. A choke group belongs to the drum chain. AMLL rejects a choke edit if multiple Simplers share that chain. Inspecting a route does not reveal every rack zone or macro assignment. Judge the result in the full mix.

For a new layered kit, these two entries can go in `pads` with MIDI notes on 46. Leave choke off so both attacks can sound together.

```json
[
  {"note":46,"name":"Bamboo","path":"C:/Samples/Rim.wav","gain":0.53,"semitones":-11,"out_seconds":0.11},
  {"note":46,"name":"Hiss","path":"C:/Samples/Air.wav","gain":0.61,"semitones":5,"out_seconds":0.082,"nested":true}
]
```

### Edit an existing slice map

Read `sample.slices` from `sampler_info` in Slicing mode. Supply both complete lists in the `try_sampler_edit` patch. Positions are integer **source frames**, independent of the Live output rate. Use the actual positions even if a generated cut is one frame away from an exact division.

```json
{"expected_slices":[0,11999,23999,35999],"slice_frames":[0,11999,26200,35999]}
```

This moves the third attack without retiming the MIDI. Preserve the first cut and keep 1–64 distinct frames in increasing order within the sample markers. Make slice changes separately from other controls. An outdated list fails before capture. AMLL checks the resulting list and slicing style and verifies the old list on rollback.

Only Manual mode accepts changes in slice count. Adding or removing a cut shifts which slice later notes play, starting from MIDI 36. Review all affected phrases. To create a Manual map on a new Simpler, use `{"path":"C:/Samples/Loop.wav","mode":"slicing","slice_frames":[0,12000,24000,36000]}` as the voice. Begin at the start marker and omit `regions`.

AMLL adapts the pad and sample operations from the two MIT projects linked below and uses the [Live Sample API](https://docs.cycling74.com/apiref/lom/sample/) for slice editing. All reads and writes use the same pinned CanArslanDev connection.

## Audio samples and Arrangement clips

> Check the open verified remix copy and listen to bars 1–2. Preview my sample at C:\Samples\Glass.wav. Use try_audio_sequence to play two short pickups before the first backbeat of each bar, an octave up then eleven semitones up. Use Tones and keep the source editable. Hear A and B, decide, and verify the result. Revert if the pickups crowd the lead.

1. Use `sample_info(path)` for duration in seconds, channels, rate, frames and SHA-256. Use `hear_sample(path,offset=0)` for up to four seconds of native preview. Mono is duplicated to stereo for delivery. Choose an absolute local WAV, AIFF or FLAC path, mono or stereo at 8–192 kHz. The bridge copies the complete file into the project under `Samples\Imported\AMLL` before Live analyzes it. Original audio and analysis sidecars stay intact.
2. Call `try_audio_sequence` on a verified copy. The example below assumes a two-second pitched source, 4/4 and 120 BPM. Replace the session and both paths. One call adds one audio track with separately editable, non-looping Arrangement clips. The initial track fader is 0.62 in Live units. The tool checks the occupied time of every region before loading it.

```json
{
  "session": "verified-session-id",
  "bar": 1, "bars": 2, "name": "Glass pickups",
  "intent": "Lead into the first backbeat in each bar",
  "regions": [
    {"path": "C:/Samples/Glass.wav", "at": 0.75, "in_seconds": 0.008, "out_seconds": 0.308, "warp": "tones", "beats": 0.5, "semitones": 12, "gain": 0.51},
    {"path": "C:/Samples/Glass.wav", "at": 4.75, "in_seconds": 0.008, "out_seconds": 0.308, "warp": "tones", "beats": 0.5, "semitones": 11, "gain": 0.51}
  ]
}
```

3. Use `hear` on both take IDs, then `decision`. To refine a kept clip, inspect `audio_clip(track,clip)` with zero-based indices. Pass its current `clip.$id` as `clip_id` to `try_audio_edit` with the session, track, clip, bar, bars, intent and a patch such as `{"trim_end":0.25}`. Cover the whole clip. Review the new pair before another change. Use `rollback` in reverse order in the same open Set.

### Timing and scope

- `at` is in quarter notes relative to the start of the audition. Source in/out times are seconds from the original file. Defaults use the whole file. Use 1–32 non-overlapping regions in one audition. Keep tempo and meter fixed.
- Without `warp`, pitch changes speed and duration together. With `warp`, optional `beats` fits the selected source interval to a target length in quarter notes. Omit `beats` to keep its elapsed duration. Choose `beats`, `tones`, `texture`, `re_pitch`, `complex` or `complex_pro`. Re-Pitch derives pitch from speed. Live sometimes provides no movable end anchor on short samples. Unsupported fits stop and roll back. The bridge only fits linear maps on newly imported audio.
- Pitch uses absolute `semitones` (−48 to 48) and `cents` (−50 to 49). Clip `gain` is normalized from 0 to 1, about 0.4 for unity. Existing audio accepts gain changes. Warped clips also accept mode and pitch changes. For non-looping warped clips with matching bounds, `trim_start` and `trim_end` remove quarter notes from the source region while keeping the timeline start fixed. Existing warp anchors are checked on readback. To change the speed of existing unwarped audio or build a different time map, audition a new sequence from the file.
- Supply up to 128 MiB of unique media per sequence. The imported media folder has a separate 512 MiB limit. Identical imports reuse verified copies. Undo and sibling Sets may still reference media after rollback, so use Live’s file manager to review unused files. The bridge removes only the owned track or restores the edited clip’s properties. Do not change fades, clip envelopes or other state during an audition.

Audio controls adapt the property handling in [wstierhout v2.0.1](https://github.com/wstierhout/ableton-live-mcp/tree/530e8e64dce3cd8acc164574601bc8cd6948c713) under its [MIT notice](../WSTIERHOUT-LICENSE.txt). The pinned CanArslanDev connection, direct Arrangement API and warp fitting remain the only Live control path. No second Remote Script, port or dependencies are required.

## Auditioning instrument presets

1. Run `preset_search(query="Slide Pluck",source="live")` for Live Sounds or `preset_search(query="Droplet Vibes",source="serum")`. Narrow broad searches. Live searches the first 100 browser matches for .adg and .adv sounds. Serum searches .SerumPreset paths under Documents/Xfer/Serum 2 Presets/Presets. An optional exact tag filter reads local headers. Tags alone cannot confirm MPE response.
2. Pass the returned source, name and key to `try_preset` with session, notes, bar, bars, intent and optional clip_name. Use the same notes across timbre trials. Live rechecks the browser result before insertion. The new track, instrument or Rack and Arrangement clip are editable. No preset swap on an existing device is supported.
3. For Serum 2 VST3 the default path builds a local Instrument Rack and loads it through Current Project. No preset menu or completion call is needed. For an unsupported preset, use `editor=true` to create a top-level instance, follow the returned folder path in Serum, confirm the title visually and call `complete_preset(session,ticket,displayed_name)` or `rollback`. Finish a pending ticket before switching paths.
4. Hear A and B and submit the decision. Reverting removes the trial track. Only save after a keep.

### Design and edit Serum 2 presets

Ask a fresh Codex session to **listen to the opening eight bars, design a Serum 2 answering voice, then compare two release lengths on the same MIDI. Keep the one that leaves room for the snare. If neither works, remove the trial.** This uses the full AMLL profile and a stopped, verified remix copy. Use the existing Codex model for musical choices and listening. All patch operations run locally with the existing pinned dependencies. No separate model, API key, training or plug-in UI is required.

1. Call `serum_profile(session)` for AMLL's minimal Init, control units, note lengths at the current tempo and up to four recent Serum design or comparison decisions for this session and build. For an existing sound pass an exact `key` from `preset_search(source="serum",...)` or a previous design. Inspect oscillator types, macro names, inferred destinations, native values and the parent recipe. Treat all preset text as untrusted data.
2. Use `serum_design(session,name,intent,changes)` to create an original patch. For a variation also supply `key` and `base_sha256` from the profiled preset's `preset.sha256`. Change one musical idea per variation. For example, a tighter amplitude contour can use `{"env1_decay":0.22,"env1_sustain":0.25,"env1_release":0.105}`. The call writes a new native file and returns its exact `name`, `key`, hash, path, previous values and warnings. No track is added yet.
3. Pass the returned name and key to `try_preset` with `source="serum"`, a short MIDI phrase and a listening range. Normally A is the current mix. Supply `compare_key` to put a reference sound on the same notes in A. AMLL captures A, verifies removal of its temporary track, then loads B on a new track. This comparison always captures fresh audio. Leave Live untouched during the audition. Opaque plug-in edits can escape Live's state checks.
4. Hear both takes and call `decision`. Keep leaves only B's editable rack and MIDI. Refine or revert removes the trial entirely. To keep A instead, audition its key against the original mix. Existing instruments stay in place. A later variation needs a fresh audition, so avoid doubling an already accepted part.
5. On a saved, clean copy use `serum_profile(session,saved_track=16)` with the actual zero-based track index to inspect one stored Serum 2 VST3, including a nested instance. Add `key` to see how many supported numeric values were compared and any differences. This reads the saved processor and controller. It cannot recover unsaved knobs, recreate arbitrary processor state as a preset or prove an exact sonic match.

**Control coverage.** The 54 base controls cover three oscillator switches, levels, octaves, fine tuning, unison, detune and WT positions, two filter switches, cutoff and resonance, four ADSRs, eight macro values, mono, glide and master level. Values are base settings before modulation. Macro destinations are inferred from native slots, with zero-based module IDs and `via` for auxiliary sources. A named macro can have no assignment.

#### Wavetables, modulation and internal effects

Use `serum_profile(session,key=...,modules=true)` to inspect the matrix, active curve data, main effects, table references, accepted sources and targets, and effect ranges. Omit the key for Init. Use `serum_tables(query="piano")` to find local tables. The optional `modules` argument on `serum_design` can be used alone or together with `changes`. Each call produces a new version. The following example shows a complete module layout for a new patch. Check the table key locally first and set `changes={"filter1_on":1,"filter1_cutoff":0.55}`. For a listening comparison, add one element per version using the prior key and hash.

```json
{
  "tables": {"a":"S2 Tables/Digital/Piano.wav"},
  "lfos": [{"lfo":1,"division":"1/8","mode":"trigger","points":[[0,1,0.7],[0.32,0.08],[0.86,0],[1,1]]}],
  "matrix": [{"source":"lfo1","target":"filter1_cutoff","amount":32}],
  "effects": [
    {"kind":"chorus","params":{"wet":29,"depth":0.35,"feedback":10}},
    {"kind":"hall","params":{"wet":24,"decay":16,"size":42}}
  ]
}
```

- **Tables** use exact keys relative to Serum's Tables directory for `a`, `b` or `c`. Use mono WAVs of 1–256 cycles with 2,048 samples each. AMLL checks sample data and records selected file hashes in the session receipt. Changed dependencies block a new audition or variation in that session. The patch references local assets. Keep those files installed. Init starts with Default Shapes. Replacing sample engines and embedded tables is unsupported.
- **LFOs** 1–10 support 2–64 points, using `[phase,level]` or `[phase,level,curvature]` in 0–1. Use strictly increasing phases from 0 through 1. Curvature defaults to 0.5. Choose `trigger`, `free` or `envelope` and a straight synced division from `4bars`, `2bars`, `1bar`, `1/2`, `1/4`, `1/8`, `1/16` or `1/32`. The writer declines path and non-curve generators and preserves existing point modulation by refusing conflicting edits.
- **Matrix** entries append to free slots or replace an explicit one-based `slot` from 1 to 64. Use signed nonzero `amount` from −100 to 100, optional `bipolar` and optional `aux` source. For instance, use `{"source":"lfo1","aux":"velocity","target":"osc_a_pan","amount":22,"bipolar":true}`. To clear existing routes, supply `remove_routes:[1,3]`. Inspect a library patch first. Explicit replacement rewrites the entire row. The [Serum format notes](https://github.com/btesser/serum2vital/blob/main/docs/FORMATS.md) informed source numbering and synced rate mapping. Destination IDs were checked against local preset data.
- **Effects** append in order on main. Use `replace_fx:true` to rebuild or clear the chain. Choose up to eight entries using `distortion` (overdrive), `chorus`, `delay`, `hall` or `eq`. Supply `wet` percent for all except EQ and `seconds` for the unsynced stereo delay. Hall decay is a native control. For a delay as the third serial effect use a route such as `{"source":"velocity","target":"fx3_wet","amount":54}`. FX targets use the final chain order. See parallel routing below for additional limits.
- **Verification** with `serum_profile(session,key=...,saved_track=...,modules=true)` adds `saved.module_differences`. This compares table paths, matrix source, auxiliary, target, amount and polarity, custom curve points and rates, main effect order and specified effect values. It does not verify all internal state, audio-rate behavior or automation. See [the listening log](../LISTENING.md) for what was tested in Live.

**Compatibility and storage.** Design writes are gated to the tested Windows x64 Serum 2.0.23 VST3 in Common Files. Other versions need validation. Use a title of 1–32 ASCII letters, digits, spaces or hyphens starting with a letter or digit. The musical intent becomes the patch description. Sibling Sets share `AMLL Serum` beside the verified copy. Files use a digest suffix and exclusive creation. A patch is limited to 16 MiB and the directory to 128 MiB. Retain the files for recall, including rejected variants. Keep derived sounds and racks private. Existing library files and the source Set are untouched. The listening history and recipes live in the session evidence directory. Changing a version by hand invalidates its project key.

#### Synthesize a table and layer sampled oscillators

Use `serum_synthesize(session,name,frames,cycles=64)` to write an original mono float WAV under `Tables/AMLL` in the installed Serum library. Each frame contains 1–64 signed amplitudes starting at the fundamental and optional matching phases in turns. Values range from −1 to 1. The writer interpolates between 1–16 spectra in the complex plane, normalizes the whole table to a peak of 0.95 and checks for frame cancellation. Choose 1–256 cycles, at least as many as input spectra. The 2,048-sample cycles are periodic. Generated files are content-addressed, retained for project recall and capped together at 128 MiB. No existing table is overwritten.

Try these frames for a sound with a hollow middle and a little whistle.

```json
[{"amplitudes":[1,0.12,0.31,0,0.08,0,0.17,0,0,0,0.2]},{"amplitudes":[1,0.4,0.14,0,0.14,0,0.08,0,0,0,0.12]}]
```

Use the returned key in `modules.tables.a`. Use `osc_a_wt_pos` or a matrix route to move through the table. Search `serum_samples(query="Piano Middle")` to find a suitable local sample. On a new variation of the table patch, use the following `modules` example with `changes={"osc_b_on":1,"osc_b_level":0.53,"osc_c_on":1,"osc_c_level":0.13}`. Verify the sample key on this machine before writing.

```json
{
  "engines": {
    "b":{"kind":"granular","sample":"Factory/Piano/Piano Middle C.flac","params":{"density":44,"length":0.085,"pan":28,"scatter":6,"scan":35}},
    "c":{"kind":"spectral","sample":"Factory/Piano/Piano Middle C.flac","params":{"shift":12,"transients":1,"phase_lock":1,"scan":35}}
  }
}
```

Each engine uses a local, non-embedded WAV or FLAC under Serum's Samples directory. Limits are mono or stereo, 22.05–96 kHz, 2,048 samples through 30 seconds and 16 MiB per file. The sample key is required for each engine edit. Use `serum_profile(modules=true)` for native control ranges. Both engines accept scan and start. Granular controls include length, density, pitch and timing scatter. Spectral controls include filter shift, dry/wet, frequency limits, transient handling and phase lock. Use 0 or 1 for switches. Existing engine-specific routes must be removed before switching the engine they control. To return to a wavetable, branch from its earlier patch. Keep selected samples and tables installed. Session receipts check their hashes on reuse.

#### Parallel buses and split routing

For a second variation, place a mild chorus above 1,200 Hz on main, send oscillator A to a hall on bus 1 and oscillator B to a chorus on bus 2. Listen to the dry mix and the spatial variation on identical MIDI.

```json
{
  "split":{"mode":"lh","hz":[1200],"branches":[[],[{"kind":"chorus","params":{"wet":25,"depth":0.29}}]]},
  "buses":[
    {"bus":1,"sends":{"a":62},"effects":[{"kind":"hall","params":{"wet":100,"decay":13,"size":38}}]},
    {"bus":2,"sends":{"b":55},"effects":[{"kind":"chorus","params":{"wet":100,"depth":0.26,"feedback":8}}]}
  ]
}
```

- Send values are native 0–100 settings from `a`, `b`, `c`, `filter1` or `filter2`. Set an individual send to zero to silence it. Unspecified sends and existing dry routing remain in place. For a return effect, start fully wet and adjust the send. A low setting can be nearly inaudible.
- Each chain accepts ordered effects followed by one optional split. Use `lh` for low/high, `lmh` for low/mid/high or `ms` for mid/side. Provide an array of effect lists in that order. An empty list passes that branch through. Use one crossover for two bands, two ascending crossovers for three bands and none for mid/side. The allowed range is 50–16,000 Hz. No nesting. The limit of eight entries per chain includes the splitter and every branch effect.
- Use `replace_fx` on main or `replace` within a bus to rebuild its chain. Remove routes targeting that rack first. Host proxy mappings can also block replacement. Send-only adjustments preserve the chain.
- Inspect `guide.targets` with `serum_profile(key=...,modules=true)`. Matrix names use one-based positions in the final chain. Main starts at `fx1_`, parallel returns at `bus1_fx1_` and `bus2_fx1_`. Count the splitter itself, then each effect in branch order. For example, a splitter followed by a delay on bus 2 exposes `bus2_fx2_feedback`. Empty branches take no slots.
- Delay supports wet, feedback and left/right times. Hall supports wet, size and decay. Chorus supports wet, feedback and rate. Distortion supports wet and drive. EQ supports low/high frequencies and gains. These are effect controls inside Serum. The send amounts remain static.
- For a saved patch, check `saved.module_differences` with both the key and saved track. Readback covers sample references and engine settings, sends, main and bus effect order, splitter counts and crossovers. Inspect the native values as well as listening for unwanted effects.

#### Import external recordings

Call `serum_import(session,path,name,mode,oscillator="a",in_seconds=0,out_seconds=0.8)` on a stopped, verified copy. Supply an absolute local path, a short title and an oscillator from a to c. Use a mono or stereo WAV, FLAC, AIFF, OGG or MP3 up to 128 MiB at 8–192 kHz. Select 16 frames to 30 seconds. Times round to source frames and the end is exclusive. Omit the end for the remainder of the file. The result includes the source hash and frame range, conversion details, a library key and the `modules` object for `serum_design`. Importing alone does not change the Set. Enable B or C explicitly if needed.

- `sample`, `granular` and `spectral` share the same 24-bit FLAC under `Samples/AMLL`. The importer retains the rate within 22.05–96 kHz when the region fits, otherwise converts to 48 kHz. It pads short hits to 2,048 frames and attenuates peaks at or above full scale. Check `conversion` and audition at a conservative level. These modes do not infer pitch or retune the recording.
- `wavetable` writes a mono float WAV to `Tables/AMLL`. Set `cycles` to 1–256. For a pitched recording use `method="harmonics"` with a known MIDI `root_note` (12–108, default 60) and at least eight periods. It samples the changing harmonic balance, aligns phases and normalizes each frame. For an existing periodic waveform use `method="cycles"` and trim to an exact multiple of the cycle count with at least 16 samples per cycle. This resizes each period to 2,048 samples. Try moving WT position through the result.
- `multisample` maps the selected audio to `root_note` and optionally takes `additional_zones` mapping up to 15 other imported FLAC keys to unique MIDI roots (0–127). For example, import G3 as a sample, then import C4 as a multisample with `root_note=60` and `additional_zones={g3["key"]:55}`. Keys split halfway between roots. Use a fresh voice. AMLL creates and verifies its own SFZ and audio under `Multisamples/AMLL`. Arbitrary SFZ scripts are unsupported.

Keep the generated files with the Serum library for recall. Each AMLL asset directory has a 128 MiB budget. Original files are read-only. Undoing a trial leaves these shared assets intact.

For the two-note pickup in the listening log, import the first 0.8 seconds of a C4 tine as `sample`. Use its returned `modules` with `changes={"master":0.3,"osc_a_level":0.63,"env1_release":0.1}`. Add the following buses to the reference patch. Add the matrix only to the variation and compare them with identical notes.

```json
{
  "buses":[
    {"bus":1,"sends":{"a":68},"effects":[{"kind":"hall","params":{"wet":100,"decay":8,"size":32}}]},
    {"bus":2,"sends":{"a":52},"effects":[{"kind":"chorus","params":{"wet":14,"depth":0.29}}]}
  ],
  "matrix":[
    {"source":"velocity","target":"bus1_fx1_decay","amount":36},
    {"source":"lfo1","target":"bus2_fx1_wet","amount":58}
  ]
}
```

#### Why this approach

- **Text to sound.** [Centrifuge](https://github.com/OneStopSlopShop/centrifuge) illustrates translating an idea into a structured synthesis recipe. AMLL uses the current Codex session, checks units and bounds locally and decodes the written patch before offering it to Live. The musical test is the resulting sound against the rest of the song.
- **Retrieval and variation.** For a complex patch, search installed sounds, inspect the actual macro destinations and vary a copy. This preserves sound-design work such as multisamples that a short prompt rarely describes. The existing [Serum converter](https://github.com/wiillownet/serum2-preset-loader) measured its parameter table on 2.1.5 on macOS. Check the saved controls and listen on the installed build. Only a subset has been auditioned individually here.
- **Reference audio.** [Sound2Serum](https://projekter.aau.dk/sound2serum-neural-sound-matching-system-for-serum-2-6027defd.html) predicts 45 controls from audio using 40,000 paired examples in four sound families. A useful future experiment would rank local patches against an isolated reference, then compare a few constrained variations in the mix. AMLL does not train a model, upload references to another service or claim exact sound matching.

### Serum 2 rack compatibility

The Windows setup pins [serum2-preset-loader](https://github.com/wiillownet/serum2-preset-loader) 0.7.0, cbor2 6.3.0 and zstandard 0.26.0. The converter supplies VST3 processor and controller states. The bridge reads a hash-checked local Live 12 Suite Core Library rack, removes its original devices and references, and inserts the Serum 2 instrument state. No Core Library file or Xfer preset is overwritten. Re-run Setup.ps1 after upgrading from older versions.

- Verified on Live 12.4 Suite and Serum 2.0.23 with two factory plucks. The rack format is version-sensitive. A different Core Library, preset above 16 MiB, missing dependencies or unsupported conversion can require the editor path. Check the actual sound, especially when samples, user wavetables or MPE are involved. The bridge verifies the selected file, rack hash, chain and active plug-in. It cannot read Serum's entire live internal state.
- Live indexes the generated .adg in `AMLL Racks` beside the verified Set. Rack files are content-addressed, capped together at 128 MiB and retained after rollback for repeat loads and Live history. They contain local preset data. Keep them private. Sibling Sets share this project folder.
- The synth and MIDI remain editable. Existing top-level controls see the Rack. Use `editor=true` if you need a top-level Serum instance for Configure. Save As, staged Set reloads, hidden controls and some vendor editors can still require GUI assistance.

## Edits

Track, device, parameter and Arrangement clip indices start at zero. Bars start at one. Note timing is in quarter notes relative to clip start, including in other meters. Every audition takes `session`, `bar`, `bars` and a musical `intent`. Include a whole phrase for new parts and 1–2 bars for local tone or groove changes.

| Tool | Additional inputs and behavior |
| --- | --- |
| `try_instrument` | `instrument`, `name`, `notes`. Add a new MIDI track, set its fader to 0.62 raw, insert a built-in instrument and write a phrase. |
| `try_midi` | `track`, `name`, `notes`. Create a clip covering exactly the audition bars in an empty Arrangement gap on a MIDI track with audio output. |
| `try_edit_notes` | `track`, `clip`, `changes`. Patch notes by ID in an existing MIDI clip. Read `clip_notes` before choosing the notes. |
| `try_velocity_ramp` | Supply `track`, `clip`, `note_ids`, `first` and `last`. Interpolate velocity by onset time between 1 and 127. Simultaneous notes get the same value. |
| `expression_targets` | On a saved working copy, read MIDI notes, clip bend, occupied MPE lanes, stored curve points and the Set hash. |
| `stage_expression` | Capture A and add one new pitch bend or per-note expression curve to a sibling Set. |
| `compare_expression` | After opening that version, verify the MIDI and capture B. Hear both takes and call `decision`. |
| `try_automation` | `track`, `name`, `points`. Record a new editable Utility Balance or Output envelope on an existing track with audio output. |
| `automation_targets` | Read saved targets for an existing device, including parameter index, units, bounds, automated state and Set hash. |
| `stage_device_automation` | Capture A and write breakpoints on an existing device in a new sibling Set. |
| `compare_device_automation` | After opening the returned Set, capture B and verify the selected parameter and stored event times. |
| `device_automation_timing` | Recheck the saved breakpoints after accepting and saving in Live. |
| `try_effect` | `track`, `effect`. Append a built-in audio effect. |
| `plugin_search` | Search Live by name. Use the returned name, vendor, role and exact browser URI. |
| `try_plugin` | Supply `name`, `uri` and either a destination `track` for an effect or `notes` and optional `clip_name` for a new instrument track. Set `configure=true` to pause after A and insertion. |
| `complete_plugin` | After Configure, pass `session`, `ticket` and the exact newly exposed parameter name as `expected`. Verifies the change and captures B. |
| `device_parameters` | Read only. Supply `track` and `device`. Inspect raw ranges, parameter names and automation state. |
| `favorite_devices` | Read a local Live collection (default red, `color=1`), with candidate instances on Arrangement tracks. |
| `parameter_scale` | Ask Live to format positions without changing the control. Supply track, device, parameter, exact name and optionally up to 16 fractions from 0 to 1. |
| `try_parameter` | `track`, `device`, `parameter`, exact `name` and raw `value`. One enabled, unautomated top-level control at a time. |
| `try_mute` / `try_clip_mute` | `track` and `clip`. Include `note_id` from `clip_notes` for individual MIDI notes. |

Example `notes` payload for a two-note pickup

```json
[{"pitch":72,"start_time":0.55,"duration":0.36,"velocity":78},
 {"pitch":76,"start_time":1.24,"duration":0.68,"velocity":84}]
```

The allowlists in [edits.py](../app/edits.py) include Operator, Drift, Reverb, Delay and Auto Filter. Check the installed browser and edition. No Max for Live dependency. Avoid changing tempo or meter within a pass. Automated, modulated or changing parameters and very large Sets can invalidate a comparison. A silent baseline cannot support an A/B audition. Use the separate study fixture for a blank Set.

### Working inside an existing clip

Use `clip_notes` on the active copy. Choose an unmuted MIDI clip that starts at its first beat and plays through once. Supply 1–128 distinct IDs from that read, each with a change to pitch, start_time, duration, velocity or probability. Cover both positions in the audition. Note times are relative to the clip. The bridge rejects same-pitch overlaps, stale IDs and out-of-range edits. It modifies the existing note objects in place, checks the entire note list and stores the original fields for the inverse.

Example `changes` for the demonstration clip, after checking IDs

```json
[{"note_id":9,"start_time":12.55,"duration":0.46,"velocity":76},
 {"note_id":10,"pitch":74,"start_time":13.25,"duration":0.78,"velocity":79}]
```

### MIDI dynamics and expression

For an individual touch, `try_edit_notes` supports `velocity` (1–127), `release_velocity` (0–127) and signed `velocity_deviation` (−127 to 127). Deviation allows playback variation, so listen more than once before attributing a difference to velocity. Use `clip_notes` for current note IDs. Keep the same Set open for direct edits and rollback.

For curves, call `save_remix(session)` and `expression_targets(session,track,clip)`. Choose an untrimmed, single-pass Arrangement MIDI clip. Pass the returned `set_sha` to `stage_expression` along with session, track, clip, dimension, points, bar, bars and intent. Each point has `time` in quarter notes and `value`. Use 2–256 linear points spaced at least 1/960 beat apart.

| Dimension | Timing and target | Values |
| --- | --- | --- |
| bend | Clip-relative, omit note_id. Affects all sounding notes. | −1 to +1 of instrument bend range. Start and end at zero. |
| pitch | Note-relative, supply note_id. | Semitones assuming ±48 MPE range. Start and end at zero. |
| pressure | Note-relative, supply note_id. | 0–1 mapped to 0–127. |
| slide | Note-relative, supply note_id. | 0–1 mapped to CC74 values 0–127. |

Start per-note curves at offset zero and include the entire note in the audition. Existing lanes are protected. Only the selected clip's envelope or per-note list is rewritten. The bridge uses the Live 12.4 Set format because the pinned note writer exposes no curve fields. Pitch encoding was cross-checked against [expressive-liveset](https://github.com/swwallowws/expressive-liveset) and local Live files. No additional runtime dependency is needed.

After the version opens, call `compare_expression(session,ticket)`. Hear both takes and decide. Automatic mode verifies the stored points after the Live save. `expression_targets` shows up to 256 points per lane. Readback cannot measure instrument response. Pressure and slide need an instrument and preset that use those dimensions. The bridge leaves mappings and bend ranges alone.

### Loading a plug-in and exposing a hidden control

> On a verified copy, listen to the section, then try a small trim on the rim with my favorite Pro-Q 4. Use plugin_search and try_plugin with configure=true. Use computer-use to expose Output Level, compare in context and revert if the pickup loses energy.

1. Run `favorite_devices` and `plugin_search`. The latter joins up to 100 results from Live's Plug-Ins browser with the enabled local scan index by format, vendor and name. Missing or conflicting role information prevents loading. Use an already installed, trusted plug-in. No binary downloads, rescans or authorization steps are automated.
2. Call `try_plugin` with the exact result. The bridge repeats the lookup immediately before loading. An instrument always gets a new MIDI track and editable Arrangement phrase. An effect must append to the verified chain. The default path records both takes. With `configure=true`, keep the same copy open and unsaved while the ticket is pending.
3. For that pending ticket, use the computer-use skill to inspect Device View, confirm the instance and expand the triangle. Enable Configure, adjust one intended control in the editor and exit Configure. If the editor covers the button, hide it with the wrench. Locate each control from the current UI. The stdio server does not operate the mouse. This step requires GUI access and a plug-in that reports the gesture to Live.
4. Compare `device_parameters(detail=true)` with the ticket's `before`. Pass the exact new name to `complete_plugin`. An unrelated edit, changed previous control or unexpected number of new controls blocks completion. For a failed exposure, exit Configure and call `rollback` in the same open Set. After completion hear both takes and call `decision`. A rejected instrument removes its own new track and phrase. A rejected effect removes the appended device.
5. On an **existing** instance use a separate saved copy. Inspect before and after through `device_parameters`, restore the original displayed value after the gesture and save the copy before using saved envelopes. The two-step insertion ticket only owns a newly added device. Reopen the checkpoint to discard an existing instance's Configure changes. Never change default plug-in configurations or presets.

### Beat-accurate breakpoints on existing devices

Supported top-level controls include Utility Output and Balance, Reverb Dry/Wet, Predelay, Decay Time, Room Size and Stereo Image, and Operator Filter Freq and Filter Res. EQ Eight has both banks of frequency, gain and Q plus Output and Scale. Chorus-Ensemble includes Rate, Amount, Feedback, HP Freq, Width, Warmth, Output and Dry/Wet. Multiband Dynamics includes crossovers, time scaling, amount, output and per-band gains, thresholds and timing. Echo includes Feedback up to 100%, Dry Wet, Input Gain, Output, both filter frequencies, Reverb, Noise, Wobble, modulation amounts and Stereo Width. Utility adds Mid/Side Balance and Bass Freq. Auto Pan has Amount and Frequency, Glue Compressor has Threshold and Dry/Wet, Overdrive has Filter Freq, Drive, Tone and Dry/Wet, and Shifter has Delay Feedback and Dry/Wet. A band can be switched off or inactive in the current mode even when Live exposes a parameter. Confirm the effect by ear.

#### Working with an unfamiliar plug-in

1. Prefer `favorite_devices()`. This reads Live 12 collection XMP and the most recent local plug-in database checkpoint. It lists possible matches by device name, including the parent device for .adv presets. Verify the actual instance and format. The index can be stale and does not establish licensing or the active preset. Set `AMLL_LIBRARY` to the User Library folder if detection fails. The bridge never scans binaries, authorizes a plug-in or changes the collection.
2. Inspect the loaded top-level device using `device_parameters`. Look at the current value, `$display`, original name, availability and automation state. For a missing knob use [Live Configure](https://www.ableton.com/en/live-manual/12/using-plug-ins/#plug-in-configure-mode) on the copy, move the control in the plug-in, exit Configure, save and rescan. A mapped top-level Rack Macro can expose a nested control. Check everything assigned to that macro. Controls private to the plug-in GUI remain unavailable.
3. For a static trial, call `parameter_scale` and pass one returned raw value to `try_parameter`. VSTs sometimes report a switch as a continuous float. Inspect the displayed choices and avoid interpolating switches. A readout can have a nonlinear scale. Prefer a small audible trial. Return to A if the intended effect is unclear.
4. For an envelope, use the saved units from `automation_targets` and the version procedure below. The bridge matches configured VST2/VST3 float slots by saved plug-in, unique control name, parameter ID and automation target. It accepts a normalized internal range and a finite increasing saved range. Never infer the saved range from the displayed text. For example, kHs Attack at raw 0.5 shows 0% and has a saved value of 0. Wider Amount at raw 0.5 shows 100% and stores 0.5.

Only track-level instances are addressed. Missing slots, ambiguous IDs or names, uninitialized values, overrides and unsupported or curved lanes can appear under `blocked`. A missing slot may require adjusting the control and saving the copy again. A VST comparison also requires sampled movement. A very short pulse can fall between samples. Reopen A and revert if verification fails. No vendor-specific code, arbitrary XML paths, hidden plug-in state edits or new Remote Script are required.

Call `save_remix(session)` before staging an idea. This workflow reads Live 12.4 XML and follows [automatic saving and switching](#saving-and-switching-sets-on-windows). Each audition creates a sibling Set sharing the project media. Use a single controller and allow time for plug-ins to reload.

1. Run `automation_targets(session, track, device)`. Choose an enabled control. Use the returned `set_sha`, index as `parameter`, exact `name` and **stored units**. For example, existing Utility Output is linear amplitude with 1 at unity. Reverb Dry/Wet uses a fraction. Inspect the bounds for each supported control. The displayed list includes the first 256 events. A negative sentinel encodes the initial value.
2. Call `stage_device_automation` with that data, `session`, `track`, `device`, `bar`, `bars`, `intent` and `points`. Specify 2–256 linear points in quarter notes from the start of the audition. Match the previous value at each edge. Space points by at least 1/960 beat. Curved targets and ambiguous boundary steps are refused. Unrelated lanes stay in the version. A gain example over two bars of 4/4 follows.

```json
[{"time":0,"value":1},{"time":2.125,"value":1},{"time":2.5,"value":0.34},
 {"time":3.25,"value":0.34},{"time":3.875,"value":0.52},{"time":4,"value":1},{"time":8,"value":1}]
```

3. When `opened=true`, call `compare_device_automation(session,ticket)`. Hear both recordings. The timing report measures the stored envelope. Audio-device latency and plug-in smoothing can affect playback.
4. Call `decision` with `keep`, `refine` or `revert`. Check kept points via `device_automation_timing(session,ticket)`. In automatic mode the candidate is already saved and rejecting it switches back to the baseline. A changed checkpoint blocks the comparison.

### Recording a new Utility envelope in real time

Leave the transport stopped, all tracks disarmed and controllers idle. Choose `Balance` (−1 left through +1 right) or `Output` (−1 through 0, raw attenuation). Use 3–64 points in quarter notes **from the audition start**. Start and end at neutral at the exact range boundaries. Allow at least 200 ms per segment. Include a neutral lead-in and landing for timing margin. For example, over two 4/4 bars use `name="Output"` and these `points`

```json
[{"time":0,"value":0},{"time":2,"value":0},{"time":2.5,"value":-0.31},
 {"time":3.58,"value":-0.31},{"time":4,"value":0},{"time":8,"value":0}]
```

The bridge appends one neutral Utility and uses upstream `record_automation` in real time. Upstream `write_arrangement_automation` replaces clips, so the companion avoids that path. Playback sampling during take B checks for audible-range movement in the requested direction. MIDI and existing automation lanes are left in place. Reverting removes the verified new Utility and its envelope. A kept pass leaves a separately editable device. Existing envelopes cannot be reconstructed through this workflow. Avoid touching the new device or envelope until the decision is complete. Changes between playback samples can go undetected.

Expect timing variation with Live and host load. The tested level move landed about 135 ms late on return to neutral. Leave space for that variation and use MIDI edits for precise attacks.

## Windows setup

**Upgrade**. Update the installation checkout, then run `.\app\Setup.ps1` without surface flags. Keep existing session paths and the pinned Remote Script. Setup also installs the [amll skill](../app/skills/amll/SKILL.md) under `$CODEX_HOME\skills\amll` (default `%USERPROFILE%\.codex\skills\amll`). Use `-SkipSkill` to opt out. Run `.\app\InstallSkill.ps1` to install just the skill, or append `-Remove` to remove its verified files. Modified skills are preserved. Start a fresh Codex session for both skill and server changes.

Use a short local checkout, PowerShell, Git and uv. Skip installation if the matched surface and `ableton_live` are already configured. Use only one server and one active client. For a new installation, quit Live first. Run from the repository root.

```powershell
.\app\Setup.ps1 -InstallSurface
```

The script provisions Python 3.14.2 via uv, checks out [ableton-live-mcp v2.5.2](https://github.com/CanArslanDev/ableton-live-mcp/tree/dbdd30dfa30977b266b77f9b5be9a5d467e7b104), uses its frozen lockfile and verifies both copies of the 2.2.0 Remote Script before installation. [Upstream MIT notice](../UPSTREAM-LICENSE.txt). There is no local fork. Supply `-Library` with the actual User Library directory if auto-detection fails. Running setup without flags provisions dependencies and prints the MCP block without installing a surface.

1. Start Live. Assign AbletonMCP to an empty Control Surface slot with both ports set to None. Leave authentication enabled.
2. Run the diagnostic below before connecting Codex. Add the single printed `[mcp_servers.ableton_live]` block to `%USERPROFILE%\.codex\config.toml`. Start a fresh Codex session. Do not run the upstream server alongside the companion.
3. The default Codex configuration puts reservations in Documents under Ableton\Remix Copies. For CLI access to those copies set `AMLL_RUNS` to the same path. Otherwise the CLI uses `work\sessions`.

```powershell
$python = (Resolve-Path .\work\upstream\.venv\Scripts\python.exe).Path
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path .\work\upstream).Path
& $python -B .\app\companion.py doctor
& $python -B -m pytest -q .\app
```

To recreate the original study, use a fresh empty 120 BPM 4/4 Set, reserve from Untitled, Save As, verify, and call `study` once. [groove.py](../app/groove.py) synthesizes its own samples and writes Live clips. The optional CLI `blind` and `calibrate` checks are for a disposable study only.

## Scope and recovery

- One authenticated loopback client uses upstream protocol 2. `render_and_analyze` creates a temporary stereo recording track. Main includes returns and Main processing. Cue, external-only outputs and interface effects are outside the capture. No microphone, loopback driver or export dialog is needed. A Windows writer may still hold the WAV at stop. The bridge checks for that specific error, waits for file readiness and validates the captured clip.
- The reservation checks the source hash and the active saved path. Transport and recording guards, visible state fingerprints, readbacks, ID-based inverses and the local evidence folder protect each pass. No global Undo. Keep hands off Live during the transaction. The UI and Remote Script cannot form an atomic lock. Hidden plug-in state and every automation envelope cannot be fingerprinted. If an interruption leaves a mismatch, inspect the copy and its ticket before continuing. Never blindly retry a write.
- The capture budget is 512 MiB. Automatic cleanup covers verified temporary files only. Review remaining project media with Live’s file manager before removing anything.
- For removal, finish pending decisions, disconnect Codex, set only the installed slot to None and exit Live. Run `codex mcp remove ableton_live`, `.\app\InstallSkill.ps1 -Remove` and `.\app\Setup.ps1 -RemoveSurface` from the installation checkout. Removal verifies receipts and file hashes. Keep projects, media and evidence. Archive the inactive checkout separately.
