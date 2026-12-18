# Glass Steps

A Windows Python companion for Codex and Ableton Live 12.4. Listen to the stereo Arrangement, audition one musical change on a saved copy, then keep it or restore the earlier version. MIDI clips and devices stay editable in Live. The repository contains code and [listening notes](LISTENING.md). Music, recordings, local settings and decision files stay on the workstation.

## First session

> Use ableton_live to remix the open Set. Check remix_status and inspect_set first. Reserve a copy, use Live Save As and verify its identity. Listen to eight bars in context. Find space for a short answering phrase on a stock instrument. Compare the actual A/B recordings in the mix and decide whether to keep it. Check the whole section again, save only the verified copy and tell me what you heard.

1. Leave Live stopped with the source open. Use `remix_status` and `inspect_set(devices=true)`. Call `new_destination`. Save As in Live to the returned path, including the filename. Live can create its own Project directory under the reservation. Check `remix_status` again. Require the exact session and `protected=false`. Start a new reservation for each new version.
2. `listen(session,bar=1,bars=8,pre=1,tail=0)` captures Main via Resampling. Use `hear` with the take ID immediately above the `audio` directory, at offsets 0, 4, 8 … seconds. Each reply carries up to four seconds of stereo PCM at 24 kHz. If the client presents only text, use a short manual attachment or report measurements only. No extra audio service or paid API adapter is enabled.
3. Use one `try_*` operation. Each produces fresh A/B recordings, exact ranges, signal checks and a ticket. Use `hear` for both, including any relevant approach and landing. Use raw `range.wav` to judge dynamics. For tone, both `matched-A.wav` and `matched-B.wav` live in take B. These use equal RMS and preserve the raw levels separately.
4. Submit `decision(session,ticket,choice,heard,confidence)`. Choose `keep`, `refine` or `revert`. The last two restore the earlier version. Replay ambiguous comparisons or retain A. A pending pair blocks further auditions. `rollback` can recover a verified edit while the same Set and object IDs are still live. Stay in the same open Set except when following the saved-version workflow below.
5. After several changes hear 8–16 bars again. Review longer arrangements in sections. Save only the verified copy. Keep original media available or use Collect All and Save on the copy for a portable project.

## Edits

Track, device, parameter and Arrangement clip indices start at zero. Bars start at one. Note timing is in quarter notes relative to clip start, including in other meters. Every audition takes `session`, `bar`, `bars` and a musical `intent`. Include a whole phrase for new parts and 1–2 bars for local tone or groove changes.

| Tool | Additional inputs and behavior |
| --- | --- |
| `try_instrument` | `instrument`, `name`, `notes`. Add a new MIDI track, set its fader to 0.62 raw, insert a built-in instrument and write a phrase. |
| `try_midi` | `track`, `name`, `notes`. Create a clip covering exactly the audition bars in an empty Arrangement gap on a MIDI track with audio output. |
| `try_edit_notes` | `track`, `clip`, `changes`. Patch notes by ID in an existing MIDI clip. Read `clip_notes` before choosing the notes. |
| `try_automation` | `track`, `name`, `points`. Record a new editable Utility Balance or Output envelope on an existing track with audio output. |
| `automation_targets` | Read saved targets for an existing device, including parameter index, units, bounds, automated state and Set hash. |
| `stage_device_automation` | Capture A and write breakpoints on an existing device in a new sibling Set. |
| `compare_device_automation` | After opening the returned Set, capture B and verify the selected parameter and stored event times. |
| `device_automation_timing` | Recheck the saved breakpoints after accepting and saving in Live. |
| `try_effect` | `track`, `effect`. Append a built-in audio effect. |
| `device_parameters` | Read only. Supply `track` and `device`. Inspect raw ranges, parameter names and automation state. |
| `try_parameter` | `track`, `device`, `parameter`, exact `name` and raw `value`. One enabled, unautomated top-level control at a time. |
| `try_mute` / `try_clip_mute` | `track` and `clip`. Include `note_id` from `clip_notes` for individual MIDI notes. |

Example `notes` payload for a two-note pickup

```json
[{"pitch":72,"start_time":0.55,"duration":0.36,"velocity":78},
 {"pitch":76,"start_time":1.24,"duration":0.68,"velocity":84}]
```

The allowlists in [edits.py](app/edits.py) include Operator, Drift, Reverb, Delay and Auto Filter. Check the installed browser and edition. No Max for Live dependency. Avoid changing tempo or meter within a pass. Automated, modulated or changing parameters and very large Sets can invalidate a comparison. A silent baseline cannot support an A/B audition. Use the separate study fixture for a blank Set.

### Working inside an existing clip

Use `clip_notes` on the active copy. Choose an unmuted MIDI clip that starts at its first beat and plays through once. Supply 1–128 distinct IDs from that read, each with a change to pitch, start_time, duration, velocity or probability. Cover both positions in the audition. Note times are relative to the clip. The bridge rejects same-pitch overlaps, stale IDs and out-of-range edits. It modifies the existing note objects in place, checks the entire note list and stores the original fields for the inverse.

Example `changes` for the demonstration clip, after checking IDs

```json
[{"note_id":9,"start_time":12.55,"duration":0.46,"velocity":76},
 {"note_id":10,"pitch":74,"start_time":13.25,"duration":0.78,"velocity":79}]
```

### Beat-accurate breakpoints on existing devices

Supported top-level controls include Utility Output and Balance, Reverb Dry/Wet, Predelay, Decay Time, Room Size and Stereo Image, and Operator Filter Freq and Filter Res. The bridge uses an explicit mapping to saved XML fields. It does not guess mappings for other devices or third-party plug-ins.

Save the verified working copy in Live before staging an idea. This path reads the saved Live 12.4 XML. Unsaved changes cannot be inferred from it. Each audition creates a new `Automation-…als` beside the saved working copy, sharing its project media. The original and baseline files are never rewritten by the companion. Keep a single controller active and allow time for the Set and plug-ins to reload. Opening a version clears Live’s undo history.

1. Run `automation_targets(session, track, device)`. Choose an enabled control. Use the returned `set_sha`, index as `parameter`, exact `name` and **stored units**. For example, existing Utility Output is linear amplitude with 1 at unity. Reverb Dry/Wet uses a fraction. Inspect the bounds for each supported control. The displayed list includes the first 256 events. A negative sentinel encodes the initial value.
2. Call `stage_device_automation` with that data, `session`, `track`, `device`, `bar`, `bars`, `intent` and `points`. Specify 2–256 linear points in quarter notes from the start of the audition. Match the previous value at each edge. Space points by at least 1/960 beat. Curved targets and ambiguous boundary steps are refused. Unrelated lanes stay in the version. A gain example over two bars of 4/4 follows.

```json
[{"time":0,"value":1},{"time":2.125,"value":1},{"time":2.5,"value":0.34},
 {"time":3.25,"value":0.34},{"time":3.875,"value":0.52},{"time":4,"value":1},{"time":8,"value":1}]
```

3. Open the exact `open_in_live` file in Live. This file switch is a GUI step. The temporary recorder may mark the Set dirty. Preserve unrelated work and never discard unknown edits. Verify `remix_status` and run `compare_device_automation(session,ticket)`. Listen to both recordings via `hear`. The timing report describes the stored envelope. It cannot establish audio-device latency or plug-in smoothing.
4. To keep B, call `decision` while B is open, then save B in Live and check `device_automation_timing(session,ticket)`. To reject B, reopen the returned `baseline` file and call `decision` with `revert` or `refine`. A result with `complete=false` needs the specified file switch and a retry. Rollback verifies the complete baseline file, its envelope data and the active parameter. The rejected file stays local. A changed baseline invalidates the comparison.

### Recording a new Utility envelope in real time

Leave the transport stopped, all tracks disarmed and controllers idle. Choose `Balance` (−1 left through +1 right) or `Output` (−1 through 0, raw attenuation). Use 3–64 points in quarter notes **from the audition start**. Start and end at neutral at the exact range boundaries. Allow at least 200 ms per segment. Include a neutral lead-in and landing for timing margin. For example, over two 4/4 bars use `name="Output"` and these `points`

```json
[{"time":0,"value":0},{"time":2,"value":0},{"time":2.5,"value":-0.31},
 {"time":3.58,"value":-0.31},{"time":4,"value":0},{"time":8,"value":0}]
```

The bridge appends one neutral Utility and uses upstream `record_automation` in real time. Upstream `write_arrangement_automation` replaces clips, so the companion avoids that path. Playback sampling during take B checks for audible-range movement in the requested direction. MIDI and existing automation lanes are left in place. Reverting removes the verified new Utility and its envelope. A kept pass leaves a separately editable device. Existing envelopes cannot be reconstructed through this workflow. Avoid touching the new device or envelope until the decision is complete. Changes between playback samples can go undetected.

Expect timing variation with Live and host load. The tested level move landed about 135 ms late on return to neutral. Leave space for that variation and use MIDI edits for precise attacks.

## Windows setup

Use a short local checkout, PowerShell, Git and uv. Skip installation if the matched surface and `ableton_live` are already configured. Use only one server and one active client. For a new installation, quit Live first. Run from the repository root.

```powershell
.\app\Setup.ps1 -InstallSurface
```

The script provisions Python 3.14.2 via uv, checks out [ableton-live-mcp v2.5.2](https://github.com/CanArslanDev/ableton-live-mcp/tree/dbdd30dfa30977b266b77f9b5be9a5d467e7b104), uses its frozen lockfile and verifies both copies of the 2.2.0 Remote Script before installation. [Upstream MIT notice](UPSTREAM-LICENSE.txt). There is no local fork. Supply `-Library` with the actual User Library directory if auto-detection fails. Running setup without flags provisions dependencies and prints the MCP block without installing a surface.

1. Start Live. Assign AbletonMCP to an empty Control Surface slot with both ports set to None. Leave authentication enabled.
2. Run the diagnostic below before connecting Codex. Add the single printed `[mcp_servers.ableton_live]` block to `%USERPROFILE%\.codex\config.toml`. Start a fresh Codex session. Do not run the upstream server alongside the companion.
3. The default Codex configuration puts reservations in Documents under Ableton\Remix Copies. For CLI access to those copies set `GLASS_STEPS_RUNS` to the same path. Otherwise the CLI uses `work\sessions`.

```powershell
$python = (Resolve-Path .\work\upstream\.venv\Scripts\python.exe).Path
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = (Resolve-Path .\work\upstream).Path
& $python -B .\app\companion.py doctor
& $python -B -m pytest -q .\app
```

To recreate the original study, use a fresh empty 120 BPM 4/4 Set, reserve from Untitled, Save As, verify, and call `study` once. [groove.py](app/groove.py) synthesizes its own samples and writes Live clips. The optional CLI `blind` and `calibrate` checks are for a disposable study only.

## Scope and recovery

- One authenticated loopback client uses upstream protocol 2. `render_and_analyze` creates a temporary stereo recording track. Main includes returns and Main processing. Cue, external-only outputs and interface effects are outside the capture. No microphone, loopback driver or export dialog is needed. A Windows writer may still hold the WAV at stop. The bridge checks for that specific error, waits for file readiness and validates the captured clip.
- The reservation checks the source hash and the active saved path. Transport and recording guards, visible state fingerprints, readbacks, ID-based inverses and the local evidence folder protect each pass. No global Undo. Keep hands off Live during the transaction. The UI and Remote Script cannot form an atomic lock. Hidden plug-in state and every automation envelope cannot be fingerprinted. If an interruption leaves a mismatch, inspect the copy and its ticket before continuing. Never blindly retry a write.
- Captures stop at a conservative storage budget. Preserve Samples\Recorded and evidence files. Use Live's file manager before removing any media. No automated recording deletion.
- For removal, finish pending decisions, disconnect Codex, set only the installed slot to None and exit Live. Run `codex mcp remove ableton_live` and `.\app\Setup.ps1 -RemoveSurface` from the installation checkout. Removal verifies its receipt and file hash. Keep projects, media and evidence. Archive the inactive checkout separately.
