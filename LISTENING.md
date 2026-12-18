# Glass Steps • listening log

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
