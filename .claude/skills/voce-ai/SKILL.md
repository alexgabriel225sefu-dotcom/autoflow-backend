---
name: voce-ai
description: Cleans raw voice recordings (removes stumbles, retakes, long pauses, breaths, normalises volume) and optionally prepares an editing kit of black 1080x1920 frames with each sentence and its duration, plus an SRT. Use when the owner sends raw voice audio (.m4a, .mp3, .wav) for a video, says "curata vocea", "voce curata", "kit de montaj" or "workflow voce". Not for generating a voice.
---

# voce-ai

Workflow shared by the owner as `WORKFLOW VOCE AI.zip`. Read `PROMPT.md` in this
folder and follow it: it interviews the owner (7 questions), checks and installs
ffmpeg / whisper.cpp / Pillow only after approval, runs `scripts/`, and checks the result.
`START-AICI.md` is the owner's own quick-start. Both are in Romanian; so are the answers.

Rules for this repo:
- Work in a folder outside the repository (recordings, models and outputs are not
  committed). Run the scripts from `.claude/skills/voce-ai/scripts/`, do not copy them elsewhere.
- Transcription: AssemblyAI uploads the audio to assemblyai.com, so ask first and offer
  the 100% local whisper.cpp variant. Never send audio the owner did not hand over for this.
- The AssemblyAI key goes only in an untracked `.assemblyai-key` (chmod 600, already in
  `.gitignore`) or the environment. Never ask for it in chat, never print it, never commit it.
- Voice only: nothing here touches `web/`, the engine or any deploy. Scripts only run
  ffmpeg, ffprobe, whisper-cli and (optionally) the AssemblyAI API.
- Provenance: shared by the owner; no LICENSE file shipped.
