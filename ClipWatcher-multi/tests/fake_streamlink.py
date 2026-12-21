#!/usr/bin/env python3
"""Stand-in for streamlink in offline tests: streams a live-paced 1080p test
picture with the current UTC clock burned in, to stdout, for FAKE_SECONDS."""
import os, subprocess, sys
secs = os.environ.get("FAKE_SECONDS", "25")
clock = "drawtext=text='%{gmtime\\:%H\\\\\\:%M\\\\\\:%S}':fontsize=160:fontcolor=white:box=1:boxcolor=black:x=(w-tw)/2:y=(h-th)/2"
cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-re",
       "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30",
       "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
       "-t", secs, "-vf", clock, "-c:v", "libx264", "-preset", "ultrafast", "-g", "60",
       "-c:a", "aac", "-f", "mpegts", "pipe:1"]
sys.exit(subprocess.call(cmd))
