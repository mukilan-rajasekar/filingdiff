import json
import subprocess
import wave
from pathlib import Path

VB = Path(__file__).resolve().parent
FF = VB.parent / "tools" / "node_modules" / "ffmpeg-static" / "ffmpeg.exe"
PAD = 0.7
segs = json.loads((VB / "segments.json").read_text())
parts = []
total = 0.0
for sg in segs:
    with wave.open(str(VB / f"{sg['id']}.wav")) as w:
        dur = w.getnframes() / w.getframerate() + PAD
    total += dur
    each = dur / len(sg["images"])
    lst = VB / f"{sg['id']}_imgs.txt"
    lines = []
    for im in sg["images"]:
        lines += [f"file '{(VB / (im + '.png')).as_posix()}'", f"duration {each:.3f}"]
    lines.append(f"file '{(VB / (sg['images'][-1] + '.png')).as_posix()}'")
    lst.write_text("\n".join(lines))
    out = VB / f"{sg['id']}.mp4"
    subprocess.run([str(FF), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-i", str(VB / f"{sg['id']}.wav"),
                    "-vf", "scale=1920:1080:flags=lanczos,fps=30,format=yuv420p",
                    "-af", f"apad=pad_dur={PAD}", "-t", f"{dur:.3f}",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
                    "-ar", "44100", "-ac", "2", str(out)], check=True)
    parts.append(out)
cl = VB / "concat.txt"
cl.write_text("\n".join(f"file '{p.as_posix()}'" for p in parts))
final = VB / "filingdiff_demo.mp4"
subprocess.run([str(FF), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(cl), "-c", "copy",
                "-movflags", "+faststart", str(final)], check=True)
print(f"total {total:.1f}s -> {final} ({final.stat().st_size // 1024} KB)")
