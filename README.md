# extract-audio

Extract audio tracks from video files. A single-file Python CLI over `ffmpeg` — no
Python dependencies beyond the standard library.

## Requirements

- Python 3.9+
- `ffmpeg` and `ffprobe` on `PATH` (`brew install ffmpeg`)

## Usage

```bash
./extract_audio.py clip.mp4                    # copy audio as-is, no re-encode
./extract_audio.py clip.mp4 -f mp3 -b 192k     # transcode to MP3
./extract_audio.py videos/ -r -f mp3 -o out/   # batch a whole directory tree
./extract_audio.py clip.mkv --list             # show the available audio streams
```

By default the audio stream is **copied**, not re-encoded: it is bit-identical to
the source, runs near-instantly, and the extension is chosen from the source codec
(AAC → `.m4a`, Opus → `.opus`, and so on). Pass `-f/--format` to transcode instead.

Outputs are written next to each input unless `-o/--outdir` is given, and existing
files are never overwritten without `--force`.

## Options

| Option | Meaning |
| --- | --- |
| `-f, --format` | `mp3`, `aac`/`m4a`, `opus`, `vorbis`, `flac`, `wav`. Omit to copy. |
| `-o, --outdir` | Output directory (created if needed). Default: alongside the input. |
| `-b, --bitrate` | Bitrate for lossy formats, e.g. `192k`. Ignored when copying. |
| `--sample-rate` | Resample, e.g. `44100`. |
| `--channels` | `1` for mono, `2` for stereo. |
| `--stream` | Which audio stream to take, `0`-based. Default `0`. |
| `--start` / `--duration` | Extract a clip, e.g. `--start 00:01:30 --duration 30`. |
| `-r, --recursive` | Recurse into input directories. |
| `--force` | Overwrite existing outputs. |
| `--list` | Print each file's audio streams and exit. |
| `--dry-run` | Print the `ffmpeg` command instead of running it. |

## Multiple audio tracks

Files such as MKVs often carry several tracks. List them, then select by index:

```console
$ ./extract_audio.py movie.mkv --list
movie.mkv
  [0] aac  2ch  48000Hz  lang=eng
  [1] ac3  6ch  48000Hz  lang=jpn

$ ./extract_audio.py movie.mkv --stream 1 -f flac
```

## Batch behaviour

When a directory is given, files with a known video extension are processed in
sorted order. One failure does not stop the run: each error is reported on stderr,
the remaining files are still processed, and the exit status is `1` if anything
failed.
