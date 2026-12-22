# Ableton MCP Live Listen (AMLL)

Lets an AI agent work in your open Ableton Live Set and hear the result. The agent writes editable MIDI, clips and devices in a copy of your song, records the output through a resampling track, compares versions and keeps what sounds better. Your original Set is never edited.

Works on Windows with Live 12.4. Setup is currently written for Codex.

## Set up

You need PowerShell, Git and [uv](https://docs.astral.sh/uv/). Choose a permanent folder, because Codex will run AMLL from there.

```powershell
git clone https://github.com/Alex-Roch/AbletonMCPLiveListen "$env:LOCALAPPDATA\AbletonMCPLiveListen"
```

Quit Live, open PowerShell in that folder and run:

```powershell
.\app\Setup.ps1 -InstallSurface
```

1. Start Live. In Settings, under Link, Tempo & MIDI, choose **AbletonMCP** in an empty Control Surface slot with both ports set to None.
2. Add the block that Setup printed to `%USERPROFILE%\.codex\config.toml`.
3. Start a new Codex session.

Upgrading, removal and problems are covered in the [setup reference](docs/REFERENCE.md#windows-setup).

## Try it

Open a saved song, stop playback and ask for what you want:

> Remix the open song. Keep the main hook, add a four-bar answer with sounds already in the project, and build a longer intro.

> Improve this mixdown. Measure it first, change one thing at a time and let me know what you heard.

> Add a sparse drum part under bars 9-16. Keep the MIDI editable.

The agent makes a sibling copy such as `Song Remix-8c4d9012.als` and opens it. Opening another Set clears Live's Undo history, so save first.

## Teach it your style

Tell the agent what you always want, such as "always call the sub Sub" or "bass lands on beat 1 in my songs", and ask it to remember. AMLL keeps these lines in `style.md`, beside your remix copies in `Documents\Ableton\Remix Copies`, and the agent reads them at the start of each session. You can also edit the file in Notepad.

The file stays out of this repository. Its contents are sent to your AI agent, so leave out anything private.

## While it works

- Keep your hands off Live while it records or writes. It stops if it notices a change it did not make.
- Playback is in real time. Comparing two versions of a passage plays it twice.
- To undo, say **"roll back the last change"**. This works until you close or reload the Set.
- Say **"save the remix"** to keep the copy.
- If Live shows a dialog, answer it yourself. The agent will not.

## More

- [Reference](docs/REFERENCE.md): every tool, limits, samplers, Serum 2, automation, plug-ins and recovery
- [Listening log](LISTENING.md): what has been tested in Live, with timings
- [Improvement plan](IMPROVEMENT_PLAN.md) and [the next one](IMPROVEMENT_PLAN_2.md): what is changing and why

Built on [ableton-live-mcp](https://github.com/CanArslanDev/ableton-live-mcp) and parts of [wstierhout/ableton-live-mcp](https://github.com/wstierhout/ableton-live-mcp). See the [upstream](UPSTREAM-LICENSE.txt) and [wstierhout](WSTIERHOUT-LICENSE.txt) notices.
