"""Builds the v2 demo video from browser-captured frames (screen recording at ~3-6 fps with a drawn cursor)
plus rendered slides, narrated with Windows built-in speech, stitched with ffmpeg.

Usage: python video_build/build_v2.py <frames_dir> <out.mp4>
Each segment folder holds NNNN.jpg frames and times.json (capture time of each frame in seconds).
"""
import json
import subprocess
import sys
import wave
from pathlib import Path

VB = Path(__file__).resolve().parent
FF = VB.parent / "tools" / "node_modules" / "ffmpeg-static" / "ffmpeg.exe"
FRAMES = Path(sys.argv[1])
OUT = Path(sys.argv[2])
WORK = FRAMES / "_build"
WORK.mkdir(exist_ok=True)
VOICE = "Microsoft David Desktop"
TAIL = 0.6

SEGMENTS = [
    ("s1_hook", "In its latest annual report, NVIDIA added a sentence its prior report did not have: as of the end of fiscal "
                "2026, it was effectively foreclosed from competing in China's data center market. FilingDiff finds changes like "
                "that between a company's last two ten-K filings, shows the exact source text, and tells you how much it checked "
                "and what it threw away."),
    ("slide_arch", "Instead of asking a model to read two long filings, FilingDiff compares them deterministically first. Three "
                   "tools fetch the filings from SEC EDGAR, extract the risk factors and the management discussion, and align them "
                   "paragraph by paragraph. Small edits that flip the meaning, like may becoming will, a deleted not, a changed "
                   "capex number, or a deadline that moved, are promoted even when only one word changed. The Analyst, a Gemini "
                   "agent with a strict JSON schema, classifies the top forty-two edits. A deterministic Verifier rejects any "
                   "quote that is not in the changed text, and a second Gemini agent, the Checker, judges whether the evidence "
                   "actually supports each takeaway."),
    ("s3_live", "Here is a fresh run on Costco, sped up. The agent timeline fills in as each stage finishes, with timings, token "
                "counts, and any model retries or fallbacks. This run took sixteen seconds end to end."),
    ("s4_cards", "Each finding has a category, a review priority, the likely financial impact, and the exact quote, marked as "
                 "matched in the changed filing text. For Tesla, the forward-looking number trigger caught the capex guidance "
                 "change, now in excess of twenty billion dollars for 2026, and show diff opens the word-level redline. For "
                 "escalations, the prior wording sits next to the new wording, like China's antitrust finding against NVIDIA."),
    ("s5_audit", "Nothing is hidden. The coverage line says how many detected edits were analyzed, and the audit list shows every "
                 "claim that was dropped and why. Here, two quotes the model could not ground in Alphabet's filing, plus the "
                 "detected edits that did not make the budget."),
    ("slide_eval", "To measure the Differ, I planted a hundred and twenty-one known edits into real filing pairs from eight "
                   "companies. The first version caught none of the one-word or number-only edits. The current version detects "
                   "all of them, and sends seventy-eight to the Analyst under the same budget. End to end on nine companies, every "
                   "run completed, with a median of about twenty seconds and forty-three thousand tokens, and the Verifier and "
                   "Checker removed eleven unsupported claims."),
    ("slide_close", "FilingDiff is live at filing diff dot vercel dot app, and the code, tests and benchmarks are on GitHub. Next "
                    "up: quarterly ten-Q updates, and a hand-labeled precision benchmark. Thanks for watching."),
]


def tts(text: str, wav: Path) -> float:
    ps = (f"Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SelectVoice('{VOICE}'); $s.Rate = 1; $s.SetOutputToWaveFile('{wav}'); "
          f"$s.Speak([IO.File]::ReadAllText('{wav.with_suffix('.txt')}')); $s.Dispose()")
    wav.with_suffix(".txt").write_text(text, encoding="utf-8")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(wav)) as w:
        return w.getnframes() / w.getframerate()


parts = []
total = 0.0
for seg, text in SEGMENTS:
    d = FRAMES / seg
    frames = sorted(d.glob("*.jpg"))
    times = json.loads((d / "times.json").read_text())[:len(frames)]
    wav = WORK / f"{seg}.wav"
    audio = tts(text, wav)
    dur = audio + TAIL
    natural = (times[-1] + 0.5) if len(times) > 1 else dur
    # Fit the recording to the narration: speed it up if longer, hold the last frame if shorter.
    scale = min(1.0, dur / natural) if natural > 0 else 1.0
    lines = []
    for i, f in enumerate(frames):
        nxt = times[i + 1] if i + 1 < len(times) else natural
        lines += [f"file '{f.as_posix()}'", f"duration {max(0.02, (nxt - times[i]) * scale):.3f}"]
    used = natural * scale
    if used < dur:
        lines += [f"file '{frames[-1].as_posix()}'", f"duration {dur - used:.3f}"]
    lines.append(f"file '{frames[-1].as_posix()}'")
    lst = WORK / f"{seg}.txt.list"
    lst.write_text("\n".join(lines))
    out = WORK / f"{seg}.mp4"
    subprocess.run([str(FF), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-i", str(wav),
                    "-vf", "scale=1920:1080:flags=lanczos,fps=30,format=yuv420p", "-af", f"apad=pad_dur={TAIL}",
                    "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
                    "-ar", "44100", "-ac", "2", str(out)], check=True)
    parts.append(out)
    total += dur
    print(f"{seg}: narration {audio:.1f}s, recording {natural:.1f}s, speed x{1 / scale:.2f}")
cl = WORK / "concat.txt"
cl.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts))
subprocess.run([str(FF), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(cl), "-c", "copy",
                "-movflags", "+faststart", str(OUT)], check=True)
print(f"total {total:.1f}s -> {OUT} ({OUT.stat().st_size // 1024} KB)")
