# Improvement plan 2: from working edits to better music

Status: Phases 1, 2 and 3, the mix report (4.1), the clearer errors (3.3), the small fixes (4.4) and the stale-version warning are built. Phase 0 is answered below. The rest is a proposal. This follows `IMPROVEMENT_PLAN.md`, which made editing a large song possible.

It draws on three sources: the agent's notes from a full remix, the owner's listening review, and a read-only comparison of the saved remix with its original. Song, track and sample names are left out.

## 1. Summary

The editing tools worked: once the new version was running, no write failed after it had started. The remaining problems are musical. AMLL held information that would have exposed most of them, and never showed it to the agent.

Five changes matter most:

1. **A style file** that carries the owner's preferences into every session.
2. **A song map** showing what plays where, what is muted, and which track drives the sidechain.
3. **Groove tools** with real velocity range. Rules that depend on genre, such as bass landing on beat 1, live in the style file.
4. **A mix report** that measures each track, because current audio models judge level poorly.
5. **A handover check** that finds loose ends before the agent says it is finished.

## 2. What the saved remix shows

| Review point | What the file shows | Where the fix belongs |
| --- | --- | --- |
| Bass is off time | All 12 bass clips start 0.15 to 0.25 beats late (56 to 94 ms). 115 of 164 bass notes are off the 16th grid. Every drum note is on it. The original bass is fully on the grid and starts on beat 1. | The agent did this on purpose to clear the kick. Style file. Many genres place bass off the beat, so AMLL should not judge it. |
| Sidechain left off | The ducker is off. Its trigger, the original kick track, is muted, though Phase 0 showed that this alone would not stop it. **The new bass tracks also sit outside the group that the ducker processes**, so turning it on would not have ducked them. | AMLL. It creates tracks at the end of the Set and says nothing about ducking. |
| Hats lack movement | The grid offers only three velocities: 55, 90 and 115. Every ghost shaker hit in the song is exactly 55. | AMLL. The tool limited the result. |
| Shaker is loud and sharp | Its pad was raised by 4 dB after a two-bar comparison in the second drop. The original shaker was not playing there, but it is stacked with the new one in the first drop. | AMLL needs per-track levels and a comparison between sections. |
| Unclear leftovers | Five source tracks and two groups are muted but still present. Four audible source layers from the first drop, including the shaker, never return in the second. | AMLL should list both. |
| Opaque names | New tracks were named by mood. | Skill and style file. |
| Weak Reese, plain sub | One preset was tried, against silence. It was not compared with other sounds or the song's own bass. | AMLL makes comparing several sounds slow. The skill does not ask for it. |
| Half-time detour, weak bar 8 | Hats suggest full time, then the drums go half time for four bars, then return. | Skill, helped by the song map. |

The 2 kHz point needs care. The dry shaker sample is strongest from 5 to 10 kHz and about 11 dB lower around 2 kHz. The harshness is real to the listener, but it may come from several layers together. A solo measurement cannot settle that, which is a reason to build the mix report.

### Friction the agent reported

- Hearing all 88 bars took three "Bad range" errors, six recordings and five extra `hear` calls. There was no loudness figure for the whole song.
- A six-second recording takes about 10.6 s. An A/B takes 24 to 41 s.
- "Invalid, overlapping or out-of-clip note" did not say which note, which cost three failed attempts.
- `inspect_set` on a track does not return its volume. The wrong guess cost a rollback and another A/B.
- `tail` records extra beats, but does not deliver them or count them.
- Nothing revealed that the running server was older than the installed one.
- Playback could not be returned to bar 1.

## 3. Plan

### Phase 0: Test four Live behaviours first

These decide the sidechain design. They ran on a scratch Set in Live 12.4, not a song.

| Question | Answer |
| --- | --- |
| Does a muted track still feed a sidechain? | **Yes** with the Pre FX and Post FX taps. Muting stops only Post Mixer. Muting the group around the trigger stops neither. Measured with Live's Compressor, not a plug-in. |
| Does a track created inside a group join it? | **Yes**, if it is inserted before the group's last track. Right after the last track it stays outside. |
| Does a clone of a grouped track stay in the group? | **Yes.** |
| Can several tracks be recorded in one pass? | **Yes.** Eight tracks and Main recorded together. Main differed from a normal recording no more than two normal recordings differ from each other. Live still holds the files when upstream reads them, so AMLL has to wait, as it does for Main. |

So a new kick can use a muted old kick track as a silent trigger, and a new bass can join the ducked group.

### Phase 1: Style file and handover check

**1.1 `style.md`.** One plain text file next to the remix copies, outside this repository.

- Sections: Names, Devices I rely on, Mix, Groove, Avoid.
- Limit of 3,000 characters. It is sent with `remix_status(overview=true)`, the first call of a session.
- The owner edits it freely. The agent adds a line only when the owner states a lasting preference, and says what it added.
- It guides musical choices. It cannot loosen the safety rules.

**1.2 `finish_check`.** One read-only call before the final save. It lists:

- source devices that were on and are now off, with ducking devices first
- muted leftovers, and layers in one drop but missing from its repeat
- new tracks that bypass the group processing their role had before
- any line in the style file that the agent has not met or explained
- names with no recognisable role
- whole-song loudness and true peak (waits for 4.2)

It reports and never blocks, because each item may be deliberate. The agent fixes or explains each one, then returns playback to bar 1 and saves.

**1.3 Tidying.** Add a `retire` operation for replaced tracks.

- During work it mutes, greys and labels the track, which can be rolled back.
- At handover it can delete retired tracks. AMLL first saves a complete version beside the clean one, because deleting plug-ins cannot be undone reliably.
- It refuses to delete a track that still feeds a sidechain or another track.

**1.4 Skill.** Name tracks by role first, such as "Sub", "Reese" or "Drums / two-step". Replace "Mute only the old rhythm voices" with the retire step.

### Phase 2: Song map and sidechain (built)

**2.1 `song_map`.** A compact table of sections against tracks, showing what is audible in each. It also gives volume, group, probable role, and drum feel per section (half time or full time). It replaces several `inspect_set` calls.

**2.2 Sidechain links.** The Live API does not expose the trigger of a third-party plug-in. The saved file does, and I read it there for this review. AMLL will report it in plain terms: "this group ducks from the kick track".

**2.3 Keep ducking alive.**

- Add `group` to new parts, so a new bass can join the group that is ducked.
- A plug-in's trigger cannot be changed by script. It keeps following its own track, even muted, so its ducking keeps the old kick's rhythm.
- For a kick with another rhythm, add Live's Compressor to the new tracks. It can be keyed from one Drum Rack pad, which leaves out hats and snares.
- Confirm with a ducker on/off A/B that the level dips on the new kick.
- Simplest of all for an audio kick: clear the old hits and place the new pattern on the same track (`clear` and `hits`). Every ducker keeps following it.

### Phase 3: Groove and sound (built)

**3.1 More expressive grids.** Accept digits 1 to 9 as velocity levels, keeping `x`, `X` and `o`. Add an optional repeating accent pattern and small, repeatable velocity variation per row. Default output does not change.

**3.2 Timing stays a preference.** Bass that avoids beat 1 is normal in house, dubstep and other styles, so AMLL gives no general warning about it. An owner who wants bass on the beat says so in the style file. If the agent still misses it, a measured check can follow, off by default and switched on from that file.

**3.3 Precise note errors.** Name the pitch, the beat and the note it collides with, and list every problem at once.

**3.4 Compare several sounds.** Audition up to four options for one part, matched in loudness. The song's own instrument playing the new notes is always one of them. Return each option's starting level, and flag a bass that is close to a pure sine.

**3.5 Skill.** Follow the style file for bass placement. If the song has a ducker, let it clear the kick before moving notes. Do not switch between half time and full time without a section to develop it. Lead into a drop with a fill that uses the main kit. Audition the source bass first.

### Phase 4: Mix and listening

**4.1 `mix_report`.** Record the main tracks or groups in one pass, then return per track:

- loudness, peak and stereo width in the low end
- which tracks dominate each frequency range, including 2 to 5 kHz
- the pairs that mask each other most
- the change between two sections, such as drop 1 and drop 2

**Built.** Parts add up to Main within 0.4 dB in every band on a scratch Set without Main effects. A bass in a ducked group reads 8.5 dB lower than its own output, as it should. A section with more than 23 parts takes a second pass.

The pinned upstream project already has masking and band analysis to reuse. If one-pass recording fails in Phase 0, this falls back to a few groups at a time.

**4.2 Whole-song listening.** Allow one recording of the full song, up to about six minutes. Return integrated loudness and one row per section. `hear` can then open any part of it without another recording.

**4.3 Faster comparisons.** Roughly 3 s of each recording is neither music nor lead-in. Find out where it goes and remove what is safe. Real-time playback sets the floor.

**4.4 Small fixes.** Deliver the tail. State the allowed range in errors. Return track volume. Add a way to set the playback position.

### Phase 5: Reliability

- `remix_status` reports the running version and says "restart the agent app" when the installed files are newer.
- Look into the 20 s spent in `prepare_remix`.
- Check in Live the 25 automation controls added in the last update.

## 4. Order and acceptance

Order: Phase 0, then 1, 2, 3, 4, 5. The version check from Phase 5 and the small fixes in 3.3 and 4.4 go in with Phase 1.

| Check | Target |
| --- | --- |
| `finish_check` on the finished remix | Finds the disabled ducker, muted trigger, bypassed group, muted leftovers and four missing layers |
| `finish_check` on the untouched original | No false alarm about ducking |
| Song map of the 37-track remix | Under about 1,500 tokens |
| New kick with the owner's ducker | Level dips on every new kick, shown by measurement |
| Existing grids | Produce exactly the same notes as today |
| Full 88-bar listen | One recording, no range errors |
| Tool descriptions | No net growth in tokens. Fold or shorten existing tools to pay for new ones |
| Safety | All current tests pass, and every new write rolls back to an identical scan |

The final test is musical: the same kind of remix prompt, with no extra coaching, followed by the owner's listen.

## 5. What I will not do

- Hard-code one person's taste. Preferences go in the style file.
- Block unusual timing or arrangement choices.
- Promise that the agent will mix by ear. In SonicBench, most audio models scored near chance on basic properties such as loudness and duration, and lacked the human advantage at comparing two sounds. AMLL should measure level and tone, and leave the agent's listening for musical judgement.
- Change the upstream project, the Remote Script or any original Set.

## 6. Risks

- **Role guesses can be wrong.** The map labels them as guesses and uses the existing names first.
- **Too much advice gets ignored.** Notes are short, appear once, and are limited to checks that would have caught a real problem.
- **Deleting tracks is final in that file.** A complete version is always saved first.
- **Reading the saved file misses unsaved changes.** Sidechain links come from the last save, and the report says so.

## Sources

- [SonicBench: physical perception in audio language models](https://arxiv.org/html/2601.11039v1)
- Live Object Model: [PluginDevice](https://docs.cycling74.com/apiref/lom/plugindevice/), [CompressorDevice](https://docs.cycling74.com/apiref/lom/compressordevice/), [Track](https://docs.cycling74.com/apiref/lom/track/), [Song](https://docs.cycling74.com/apiref/lom/song/)
- [MusicRadar on feeding a sidechain from an unheard kick](https://www.musicradar.com/tuition/tech/how-to-create-a-punchy-pumping-bassline-550533)
- [Unison on drum and bass patterns and hat velocity](https://unison.audio/dnb-drum-patterns/)
