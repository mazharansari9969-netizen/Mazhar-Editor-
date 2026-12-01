#!/usr/bin/env python3
"""Generate a short film with Seedance 3.0 (via MuAPI) from a shot list.

Each shot in shots.json is rendered as its own clip with
`seedance-3-text-to-video`, downloaded, then joined into one MP4 with ffmpeg.

Usage:
    export MUAPI_API_KEY=...        # from https://muapi.ai/access-keys
    python3 make_film.py shots.json             # render every shot + stitch
    python3 make_film.py shots.json --only s1_eyes   # render one shot
    python3 make_film.py shots.json --dry-run   # print the requests, spend nothing

Clips already in the output folder are reused, so a re-run after a failure
only pays for the shots that are missing.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = "https://api.muapi.ai/api/v1"
MODEL = "seedance-3-text-to-video"
POLL_SECONDS = 5
TIMEOUT_SECONDS = 15 * 60


def submit(session, payload):
    r = session.post(f"{BASE}/{MODEL}", json=payload, timeout=60)
    r.raise_for_status()
    data = r.json()
    request_id = data.get("request_id") or data.get("id")
    if not request_id:
        raise RuntimeError(f"No request_id in response: {data}")
    return request_id


def wait_for(session, request_id):
    deadline = time.time() + TIMEOUT_SECONDS
    while time.time() < deadline:
        r = session.get(f"{BASE}/predictions/{request_id}/result", timeout=60)
        r.raise_for_status()
        res = r.json()
        status = res.get("status")
        if status == "completed":
            outputs = res.get("outputs") or []
            if not outputs:
                raise RuntimeError(f"Completed without outputs: {res}")
            return outputs[0]
        if status == "failed":
            raise RuntimeError(f"Generation failed: {res.get('error') or res}")
        print(f"    … {status}", flush=True)
        time.sleep(POLL_SECONDS)
    raise TimeoutError(f"Request {request_id} did not finish in {TIMEOUT_SECONDS}s")


def download(url, dest):
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        tmp = dest.with_suffix(".part")
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
        tmp.rename(dest)


def stitch(clips, out_file):
    if not shutil.which("ffmpeg"):
        print("ffmpeg not found; clips are left unjoined.")
        return False
    list_file = out_file.with_suffix(".txt")
    list_file.write_text("".join(f"file '{c.resolve()}'\n" for c in clips))
    # Re-encode so clips with slightly different encodings still join cleanly.
    cmd = [
        "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(list_file),
        "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out_file),
    ]
    subprocess.run(cmd, check=True)
    list_file.unlink()
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("shots", type=Path, help="shot list JSON (see shots.json)")
    ap.add_argument("--out", type=Path, default=Path("film_output"), help="output folder")
    ap.add_argument("--only", action="append", help="render only these shot ids (repeatable)")
    ap.add_argument("--dry-run", action="store_true", help="print requests without calling the API")
    args = ap.parse_args()

    plan = json.loads(args.shots.read_text())
    shots = [s for s in plan["shots"] if not args.only or s["id"] in args.only]
    style = plan.get("style", "")

    payloads = []
    for s in shots:
        payloads.append((s["id"], {
            "prompt": f"{s['prompt']} {style}".strip(),
            "resolution": s.get("resolution", plan.get("resolution", "1080p")),
            "duration": s.get("duration", 5),
            "aspect_ratio": s.get("aspect_ratio", plan.get("aspect_ratio", "16:9")),
        }))

    if args.dry_run:
        for sid, p in payloads:
            print(f"POST {BASE}/{MODEL}  [{sid}]\n{json.dumps(p, indent=2)}\n")
        return

    key = os.environ.get("MUAPI_API_KEY")
    if not key:
        sys.exit("Set MUAPI_API_KEY first (create one at https://muapi.ai/access-keys).")

    args.out.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers.update({"x-api-key": key, "Content-Type": "application/json"})

    clips = []
    for i, (sid, payload) in enumerate(payloads, 1):
        clip = args.out / f"{i:02d}_{sid}.mp4"
        if clip.exists():
            print(f"[{i}/{len(payloads)}] {sid}: already rendered, reusing {clip}")
        else:
            print(f"[{i}/{len(payloads)}] {sid}: submitting…", flush=True)
            request_id = submit(session, payload)
            url = wait_for(session, request_id)
            download(url, clip)
            print(f"    saved {clip}")
        clips.append(clip)

    if len(clips) > 1:
        title = plan.get("title", "film").lower().replace(" ", "_")
        film = args.out / f"{title}.mp4"
        if stitch(clips, film):
            print(f"\nFilm ready: {film}")
    else:
        print(f"\nClip ready: {clips[0]}")


if __name__ == "__main__":
    main()
