#!/usr/bin/env python3
"""Extract audio tracks from video files using ffmpeg."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

VIDEO_SUFFIXES = {
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv",
    ".m4v", ".mpg", ".mpeg", ".ts", ".m2ts", ".3gp", ".ogv",
}

# Target format -> (encoder, file suffix)
ENCODERS = {
    "mp3": ("libmp3lame", ".mp3"),
    "aac": ("aac", ".m4a"),
    "m4a": ("aac", ".m4a"),
    "opus": ("libopus", ".opus"),
    "vorbis": ("libvorbis", ".ogg"),
    "flac": ("flac", ".flac"),
    "wav": ("pcm_s16le", ".wav"),
}

# Audio codec name reported by ffprobe -> suffix that can hold it as-is
COPY_SUFFIXES = {
    "aac": ".m4a",
    "alac": ".m4a",
    "mp3": ".mp3",
    "opus": ".opus",
    "vorbis": ".ogg",
    "flac": ".flac",
    "ac3": ".ac3",
    "eac3": ".eac3",
    "dts": ".dts",
    "pcm_s16le": ".wav",
    "pcm_s24le": ".wav",
    "pcm_f32le": ".wav",
}


class ExtractError(Exception):
    """A failure that should be reported to the user without a traceback."""


def require_tools() -> None:
    missing = [t for t in ("ffmpeg", "ffprobe") if shutil.which(t) is None]
    if missing:
        raise ExtractError(
            f"{' and '.join(missing)} not found on PATH. Install with: brew install ffmpeg"
        )


def probe_audio_streams(video: Path) -> list[dict]:
    """Return ffprobe's audio stream entries for `video`, in file order."""
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "a",
        "-show_entries", "stream=index,codec_name,channels,sample_rate:stream_tags=language",
        "-of", "json", str(video),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        lines = proc.stderr.strip().splitlines()
        raise ExtractError(f"cannot read {video.name}: {lines[-1] if lines else 'unknown error'}")
    return json.loads(proc.stdout or "{}").get("streams", [])


def output_path(video: Path, suffix: str, outdir: Path | None) -> Path:
    directory = outdir if outdir is not None else video.parent
    return directory / (video.stem + suffix)


def build_command(
    video: Path,
    dest: Path,
    *,
    fmt: str | None,
    stream_index: int,
    bitrate: str | None,
    sample_rate: int | None,
    channels: int | None,
    start: str | None,
    duration: str | None,
    overwrite: bool,
) -> list[str]:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-stats"]
    cmd.append("-y" if overwrite else "-n")

    # -ss before -i seeks fast (keyframe-accurate input seek).
    if start:
        cmd += ["-ss", start]
    cmd += ["-i", str(video)]
    if duration:
        cmd += ["-t", duration]

    # Map the Nth audio stream of the first input, and nothing else.
    cmd += ["-map", f"0:a:{stream_index}", "-vn", "-sn", "-dn"]

    if fmt is None:
        cmd += ["-c:a", "copy"]
    else:
        encoder = ENCODERS[fmt][0]
        cmd += ["-c:a", encoder]
        if bitrate and encoder not in ("flac", "pcm_s16le"):
            cmd += ["-b:a", bitrate]
        if sample_rate:
            cmd += ["-ar", str(sample_rate)]
        if channels:
            cmd += ["-ac", str(channels)]

    cmd.append(str(dest))
    return cmd


def extract_one(video: Path, args: argparse.Namespace) -> Path:
    streams = probe_audio_streams(video)
    if not streams:
        raise ExtractError(f"{video.name} has no audio stream")
    if args.stream >= len(streams):
        raise ExtractError(
            f"{video.name} has {len(streams)} audio stream(s); index {args.stream} is out of range"
        )

    source_codec = streams[args.stream].get("codec_name", "")
    fmt = args.format
    if fmt is None:
        # Copy mode: the container must be able to hold the source codec.
        suffix = COPY_SUFFIXES.get(source_codec)
        if suffix is None:
            raise ExtractError(
                f"{video.name}: cannot copy codec '{source_codec}' into a known container; "
                f"re-run with --format mp3 (or another format) to transcode"
            )
    else:
        suffix = ENCODERS[fmt][1]

    dest = output_path(video, suffix, args.outdir)
    if dest.exists() and not args.force:
        raise ExtractError(f"{dest} already exists (use --force to overwrite)")
    if dest.resolve() == video.resolve():
        raise ExtractError(f"{dest} would overwrite the input file")

    cmd = build_command(
        video, dest,
        fmt=fmt,
        stream_index=args.stream,
        bitrate=args.bitrate,
        sample_rate=args.sample_rate,
        channels=args.channels,
        start=args.start,
        duration=args.duration,
        overwrite=args.force,
    )

    if args.dry_run:
        print(" ".join(cmd))
        return dest

    if args.outdir is not None:
        args.outdir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        detail = proc.stderr.strip() or "ffmpeg failed"
        raise ExtractError(f"{video.name}: {detail}")
    return dest


def collect_inputs(paths: list[Path], recursive: bool) -> list[Path]:
    """Expand directories into the video files they contain."""
    files: list[Path] = []
    for path in paths:
        if path.is_dir():
            walk = path.rglob("*") if recursive else path.glob("*")
            files += sorted(
                p for p in walk if p.is_file() and p.suffix.lower() in VIDEO_SUFFIXES
            )
        elif path.exists():
            files.append(path)
        else:
            raise ExtractError(f"no such file or directory: {path}")
    return files


def list_streams(videos: list[Path]) -> None:
    for video in videos:
        print(video)
        streams = probe_audio_streams(video)
        if not streams:
            print("  (no audio streams)")
        for i, s in enumerate(streams):
            lang = (s.get("tags") or {}).get("language", "und")
            print(
                f"  [{i}] {s.get('codec_name', '?')}  "
                f"{s.get('channels', '?')}ch  {s.get('sample_rate', '?')}Hz  lang={lang}"
            )


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="extract-audio",
        description="Extract the audio track from video files.",
        epilog=(
            "examples:\n"
            "  extract_audio.py clip.mp4                     # copy audio as-is (no re-encode)\n"
            "  extract_audio.py clip.mp4 -f mp3 -b 192k      # transcode to MP3\n"
            "  extract_audio.py videos/ -r -f mp3 -o out/    # batch a directory tree\n"
            "  extract_audio.py clip.mkv --list              # show available audio streams\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("inputs", nargs="+", type=Path, help="video files or directories")
    parser.add_argument(
        "-f", "--format", choices=sorted(ENCODERS),
        help="output format; omit to copy the original audio stream without re-encoding",
    )
    parser.add_argument("-o", "--outdir", type=Path, help="output directory (default: next to each input)")
    parser.add_argument("-b", "--bitrate", help="target bitrate for lossy formats, e.g. 192k")
    parser.add_argument("--sample-rate", type=int, help="resample to this rate in Hz, e.g. 44100")
    parser.add_argument("--channels", type=int, help="output channel count (1=mono, 2=stereo)")
    parser.add_argument("--stream", type=int, default=0, help="audio stream index to extract (default: 0)")
    parser.add_argument("--start", help="start offset, e.g. 00:01:30 or 90")
    parser.add_argument("--duration", help="length to extract, e.g. 00:00:30 or 30")
    parser.add_argument("-r", "--recursive", action="store_true", help="recurse into input directories")
    parser.add_argument("--force", action="store_true", help="overwrite existing output files")
    parser.add_argument("--list", action="store_true", help="list audio streams and exit")
    parser.add_argument("--dry-run", action="store_true", help="print the ffmpeg command without running it")

    args = parser.parse_args(argv)
    for name in ("start", "duration"):
        if getattr(args, name) is not None and not getattr(args, name).strip():
            parser.error(f"--{name} cannot be empty")
    if args.channels is not None and args.channels < 1:
        parser.error("--channels must be at least 1")
    if args.stream < 0:
        parser.error("--stream must be non-negative")
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    try:
        require_tools()
        videos = collect_inputs(args.inputs, args.recursive)
        if not videos:
            raise ExtractError("no video files found")
        if args.list:
            list_streams(videos)
            return 0
    except ExtractError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    failures = 0
    for video in videos:
        try:
            dest = extract_one(video, args)
            if not args.dry_run:
                size = dest.stat().st_size / 1_048_576
                print(f"{video.name} -> {dest} ({size:.1f} MiB)", flush=True)
        except ExtractError as e:
            sys.stdout.flush()
            print(f"error: {e}", file=sys.stderr, flush=True)
            failures += 1

    # A per-file error already says everything when there is only one file.
    if failures and len(videos) > 1:
        print(f"{len(videos) - failures}/{len(videos)} succeeded", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
