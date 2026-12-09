# Project context

Where Provenance stands, so work can resume from any machine. Kaggle AI Robotix Hackathon, deadline Dec 9 2026,
11:59 PM (Dominican Republic time).

## State

- Code: complete and tested (`python tests/test_offline.py`, 40 tests, no key and no cost).
- Providers: Claude (default, Haiku 5.5), GPT (`--provider openai`, default gpt-6-luna) and Gemini
  (`--provider gemini`, default gemini-3.5-flash).
- Check a run without a key: `--audit <run folder>` re-checks every citation; `--replay <run folder>` repeats a
  recorded review from its `model_responses.json.gz`.

## Measured results

| Test | Result |
|---|---|
| Starter collection, Haiku (showcase run) | 5 papers, 120 s, $0.225; 28 claims: 15 verified, 7 contradicted, 6 not assessable; 358 citations |
| 8 planted errors (4 papers) | 8/8 with Haiku $0.22, GPT-6 Luna $0.15, Gemini 3.5 Flash $1.20, Sonnet 5.5 $2.88, Opus 5.5 $6.51 |
| Audit of the showcase run | 366 / 366 citations found again |
| Recorded GPT-6 Luna run, replayed | 61 / 61 replies matched, 5 dossiers + summary identical, 40 s, $0 |

Model choice: every model finds 8/8, so the cheapest that does stays the default. Bigger models cost 13-30x more
for no measured gain; `--preset max` is there for anyone who wants them.

## Submission checklist

- Write-up: `docs/WRITEUP.md` (English) / `docs/WRITEUP_es.md`.
- Attach the recorded run (`model_responses.json.gz` + `run_report.json` of a recorded run) to the submission,
  not to this repository: it quotes the competition papers, which must not be redistributed.
- Never commit competition data, run outputs, recordings, voice files or keys (see `.gitignore`).

## Video (`tools/video/`)

1. Copy a finished run's viewer (the run's output folder) to `tools/video/site/`.
2. `python rec.py scene v01 v03 v04 v05 v07 c02 c06 c08 c09 c10` records the viewer scenes (headless Edge, real
   time, 1920x1080, needs `websockets` and ffmpeg) and the animated cards in `cards/card.html` into `clips/`.
3. Put the 10 voice clips (`clip01`..`clip10`, any audio format) in a folder and run
   `python assemble.py <voice folder> provenance.mp4`: each scene is fitted to its clip (held or cut), the voice is
   cleaned and normalised to -16 LUFS, and the parts are joined.

Scene order: v01 intro, c02 how it works, v03 collection summary, v04 PDF citation, v05 script output, c06 planted
errors, v07 claims, c08 for the judges, c09 rules, c10 end card.
