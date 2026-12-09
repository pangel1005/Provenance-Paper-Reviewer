"""Assemble the Provenance video: 10 voice clips (or one long recording, split at its pauses) over the 10 scenes.

    python assemble.py <voice folder> <out.mp4>
"""
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).parent
FF = shutil.which("ffmpeg") or "ffmpeg"
FP = shutil.which("ffprobe") or "ffprobe"
SCENES = ["v01", "c02", "v03", "v04", "v05", "c06", "v07", "c08", "c09", "c10"]
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".ogg", ".opus", ".aac", ".flac", ".wma", ".webm", ".mp4", ".3gp", ".amr"}
LEAD, TAIL, FADE = 0.35, 0.65, 0.3


def dur(path) -> float:
    r = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                       capture_output=True, text=True, check=True)
    return float(json.loads(r.stdout)["format"]["duration"])


def clean(src, dst):
    """Voice: mono 48 kHz, low rumble cut, light denoise, silence trimmed at both ends, loudness -16 LUFS."""
    trim = ("silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,"
            "areverse,silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.05,areverse")
    af = f"highpass=f=80,afftdn=nf=-25,{trim},loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000"
    subprocess.run([FF, "-loglevel", "error", "-y", "-i", str(src), "-ac", "1", "-af", af, str(dst)], check=True)


def split_long(src, tmp) -> list:
    """One long recording -> the speech parts between pauses of 1.2 s or more."""
    r = subprocess.run([FF, "-hide_banner", "-i", str(src), "-af", "silencedetect=noise=-38dB:d=1.2", "-f", "null", "-"],
                       capture_output=True, text=True)
    starts = [float(x) for x in re.findall(r"silence_start: ([\d.]+)", r.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)]
    total = dur(src)
    cuts, t = [], 0.0
    for s, e in zip(starts, ends + [total]):
        if s - t > 0.6:
            cuts.append((t, s))
        t = e
    if total - t > 0.6:
        cuts.append((t, total))
    out = []
    for i, (a, b) in enumerate(cuts):
        f = tmp / f"part{i:02d}.wav"
        subprocess.run([FF, "-loglevel", "error", "-y", "-ss", f"{max(0, a - 0.1):.2f}", "-to", f"{b + 0.1:.2f}",
                        "-i", str(src), str(f)], check=True)
        out.append(f)
    return out


def voices(folder: pathlib.Path, tmp) -> list:
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in AUDIO_EXT)
    numbered = {}
    for p in files:
        m = re.search(r"(\d{1,2})", p.stem)
        if m and 1 <= int(m.group(1)) <= 10:
            numbered[int(m.group(1))] = p  # the last take of a number wins (sorted by name)
    if len(numbered) == 10:
        return [numbered[i] for i in range(1, 11)]
    if len(files) == 1:
        parts = split_long(files[0], tmp)
        print(f"one recording split at its pauses into {len(parts)} parts")
        if len(parts) != 10:
            print("  part lengths:", [round(dur(p), 1) for p in parts])
            raise SystemExit("expected 10 parts: leave a 2-second pause between clips (or send one file per clip)")
        return parts
    raise SystemExit(f"found {len(files)} audio files, numbers {sorted(numbered)}: expected clip01..clip10 or one file")


def segment(scene, voice, tmp, i):
    """Scene video fitted to the voice: held on its last frame if short, cut if long; fades in and out."""
    a = tmp / f"v{i:02d}.wav"
    clean(voice, a)
    d = LEAD + dur(a) + TAIL
    v = HERE / "clips" / f"{scene}.mp4"
    out = tmp / f"s{i:02d}.mp4"
    vf = (f"tpad=stop_mode=clone:stop_duration={max(0, d - dur(v)) + 1:.2f},trim=duration={d:.3f},setpts=PTS-STARTPTS,"
          f"fade=t=in:st=0:d={FADE},fade=t=out:st={d - FADE:.3f}:d={FADE},fps=30,format=yuv420p")
    af = f"adelay={int(LEAD * 1000)}:all=1,apad,atrim=duration={d:.3f}"
    subprocess.run([FF, "-loglevel", "error", "-y", "-i", str(v), "-i", str(a), "-filter_complex",
                    f"[0:v]{vf}[v];[1:a]{af}[a]", "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "17",
                    "-preset", "medium", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(out)], check=True)
    return out, d


def main():
    folder, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="assemble_"))
    vs = voices(folder, tmp)
    segs = []
    for i, (scene, voice) in enumerate(zip(SCENES, vs), 1):
        s, d = segment(scene, voice, tmp, i)
        print(f"clip{i:02d} -> {scene}: {d:.1f}s")
        segs.append(s)
    lst = tmp / "list.txt"
    lst.write_text("\n".join(f"file '{s.as_posix()}'" for s in segs), encoding="utf-8")
    subprocess.run([FF, "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy",
                    "-movflags", "+faststart", str(out)], check=True)
    print(f"{out}: {dur(out):.1f}s")
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
