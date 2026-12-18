# Porcelain • listening log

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
