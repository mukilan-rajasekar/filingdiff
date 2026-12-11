"""Re-voices the v2 demo video with a free neural voice (edge-tts) instead of Windows SAPI 'David'.
Cuts v2 at its original segment boundaries (SAPI durations + tail), retimes each piece to the new
narration length, and muxes the new audio. Usage: python revoice_v3.py <v2.mp4> <out.mp4>
"""
import asyncio, json, subprocess, sys, wave, re
from pathlib import Path
import importlib.util

VB = Path(__file__).resolve().parent
FF = VB.parent / "tools" / "node_modules" / "ffmpeg-static" / "ffmpeg.exe"
src = (VB / "build_v2.py").read_text(encoding="utf-8")
m = re.search(r"SEGMENTS = \[.*?\n\]\n", src, re.S)
ns = {}
exec(m.group(0), ns)
SEGMENTS = ns["SEGMENTS"]
TAIL = 0.6
VOICE_OLD = "Microsoft David Desktop"
VOICE_NEW = "en-US-AndrewMultilingualNeural"
V2, OUT = Path(sys.argv[1]), Path(sys.argv[2])
WORK = VB / "_v3"
WORK.mkdir(exist_ok=True)


def sapi_dur(text, wav):
    wav.with_suffix(".txt").write_text(text, encoding="utf-8")
    ps = (f"Add-Type -AssemblyName System.Speech; $s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          f"$s.SelectVoice('{VOICE_OLD}'); $s.Rate = 1; $s.SetOutputToWaveFile('{wav}'); "
          f"$s.Speak([IO.File]::ReadAllText('{wav.with_suffix('.txt')}')); $s.Dispose()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    with wave.open(str(wav)) as w:
        return w.getnframes() / w.getframerate()


def probe(p):
    r = subprocess.run([str(FF), "-i", str(p)], capture_output=True, text=True)
    h, mi, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", r.stderr).groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


async def neural(text, mp3):
    import edge_tts
    for attempt in range(6):
        try:
            await edge_tts.Communicate(text, VOICE_NEW).save(str(mp3))
            return
        except Exception as e:  # transient service closes
            print(f"  tts retry {attempt + 1}: {type(e).__name__}")
            await asyncio.sleep(3 * (attempt + 1))
    raise RuntimeError("edge-tts failed")

start = 0.0
parts = []
for seg, text in SEGMENTS:
    old = sapi_dur(text, WORK / f"{seg}_old.wav") + TAIL
    mp3 = WORK / f"{seg}.mp3"
    asyncio.run(neural(text, mp3))
    new = probe(mp3) + TAIL
    factor = new / old
    out = WORK / f"{seg}.mp4"
    subprocess.run([str(FF), "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-t", f"{old:.3f}", "-i", str(V2),
                    "-i", str(mp3), "-filter_complex",
                    f"[0:v]setpts={factor:.5f}*(PTS-STARTPTS),fps=30,format=yuv420p[v];[1:a]apad=pad_dur={TAIL}[a]",
                    "-map", "[v]", "-map", "[a]", "-t", f"{new:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2", str(out)], check=True)
    print(f"{seg}: old {old:.1f}s new {new:.1f}s x{factor:.2f}")
    parts.append(out)
    start += old
cl = WORK / "concat.txt"
cl.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts))
subprocess.run([str(FF), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(cl), "-c", "copy",
                "-movflags", "+faststart", str(OUT)], check=True)
print(f"v2 length {probe(V2):.1f}s, cut total {start:.1f}s -> {OUT} {probe(OUT):.1f}s")
