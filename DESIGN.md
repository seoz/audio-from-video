# DESIGN.md — extract-audio

System design notes for `extract_audio.py`. The README says *how to use* the tool;
this file says *why it is built the way it is*, what the trade-offs were, and where
the known weaknesses are.

Keep this file current: any change that alters the module layout, the data flow, an
invariant, or a listed trade-off should update the relevant section in the same commit.

- Status: working single-file CLI, no automated tests (see [Testing](#8-testing))
- Last reviewed against: `extract_audio.py` @ `292b181`

---

## 1. Problem and scope

Pull the audio track out of one or many video files, either byte-for-byte or
transcoded, from a terminal, on a laptop.

**In scope**

- Single file, many files, or directory trees (optionally recursive)
- Stream copy (default) and transcode to a fixed set of formats
- Selecting among multiple audio tracks; time-range clipping
- Batch runs where one bad file must not abort the rest

**Explicitly out of scope**

- Video processing of any kind, subtitle/chapter extraction
- A GUI, a daemon, a server, a job queue
- Bundling or managing an `ffmpeg` binary
- Extracting *all* tracks in one invocation (one run = one track per input)

**Non-functional targets**

| Concern | Target |
| --- | --- |
| Install | Clone and run. Standard library only, Python 3.9+ |
| Startup | No import cost beyond stdlib; copy of a 2 h file is I/O-bound, ~seconds |
| Memory | Constant. Media never enters the Python process |
| Failure | Never a traceback for an expected error; actionable message on stderr |
| Safety | Never silently overwrite anything |

---

## 2. Architecture

One module, ~280 lines, layered by dependency direction. Nothing below imports
anything above it.

```
                 argv
                  │
      ┌───────────▼────────────┐
      │ parse_args             │  argparse + cheap validation
      └───────────┬────────────┘
                  │ Namespace
      ┌───────────▼────────────┐
      │ main                   │  orchestration, exit codes, batch policy
      └─┬────────┬───────────┬─┘
        │        │           │
   ┌────▼────┐ ┌─▼────────┐ ┌▼──────────────┐
   │ collect │ │ list_    │ │ extract_one   │  per-file decision logic
   │ _inputs │ │ streams  │ └─┬───────────┬─┘
   └─────────┘ └─┬────────┘   │           │
                 │      ┌─────▼──────┐ ┌──▼───────────┐
                 └──────► probe_     │ │ build_command│  pure: args → argv list
                        │ audio_     │ └──┬───────────┘
                        │ streams    │    │
                        └─────┬──────┘    │
                              │           │
                        ┌─────▼───────────▼─────┐
                        │ subprocess (ffprobe /  │
                        │ ffmpeg)                │
                        └────────────────────────┘
```

**Responsibilities**

| Unit | Role | Purity |
| --- | --- | --- |
| `parse_args` | Surface syntax, `choices=`, range checks | pure |
| `collect_inputs` | Path expansion, extension allowlist, sorting | filesystem read |
| `probe_audio_streams` | ffprobe JSON → `list[dict]` | subprocess |
| `extract_one` | Format/suffix decision, destination safety, dispatch | orchestration |
| `build_command` | Options → `ffmpeg` argv | **pure** |
| `list_streams` | `--list` rendering | I/O |
| `main` | Batch loop, error accounting, exit status | orchestration |
| `ExtractError` | The single expected-failure type | — |

The one structural rule worth defending in review: **`build_command` is pure and
takes keyword-only options rather than the `argparse.Namespace`.** Everything
interesting about the tool — codec choice, seek placement, the `-vn -sn -dn`
mapping, the lossless-bitrate exception — is expressed there, and that function can
be tested with no filesystem, no ffmpeg, and no CLI. `extract_one` deliberately
absorbs the `Namespace` unpacking so the core stays decoupled from argparse.

---

## 3. Data flow

```
inputs ──► collect_inputs ──► [Path, ...]        (sorted, deduped by nothing — see §9)
                                  │
                                  ▼  per file
                       probe_audio_streams ──► [{index, codec_name, channels, ...}]
                                  │
                    ┌─────────────┴─────────────┐
                    │ --format given?           │
                    ├── yes ► ENCODERS[fmt]      → (encoder, suffix)
                    └── no  ► COPY_SUFFIXES[src] → suffix, encoder = "copy"
                                  │
                            output_path()  →  dest
                                  │
                    guards: exists && !force  → error
                            dest == source    → error
                                  │
                            build_command()  →  argv
                                  │
                    --dry-run ? print : subprocess.run
```

Three lookup tables carry the domain knowledge, and each one exists for a distinct
reason:

- **`VIDEO_SUFFIXES`** — only used to decide what counts as a video *when walking a
  directory*. An explicitly named file bypasses it, so the allowlist never blocks a
  deliberate request.
- **`ENCODERS`** — maps a user-facing format name to `(ffmpeg encoder, suffix)`. It
  doubles as the `choices=` for `--format`, so an unsupported value fails at parse
  time with a generated help message rather than deep inside ffmpeg. `aac` and `m4a`
  are intentional aliases for the same `(aac, .m4a)` pair.
- **`COPY_SUFFIXES`** — maps a *source* codec to a container that can legally hold
  it. This is the table that makes the default mode work.

---

## 4. Key design decisions

### 4.1 Shell out to ffmpeg rather than bind a library

`ffmpeg` is the correct implementation of this problem and already exists on the
machine. A PyAV/ffmpeg-python binding would add a build dependency and a wheel
matrix in exchange for an API surface this tool would use for about ten calls.

*Cost accepted:* we depend on an external binary's CLI contract and parse its
stderr for messages. Mitigated by pinning to long-stable flags only and by
`require_tools()` failing early with an install hint instead of a `FileNotFoundError`.

### 4.2 Stream copy is the default; transcode is opt-in

Extraction should not degrade audio. Copying is lossless, near-instant, and is what
the user almost always wants; re-encoding is a separate intent and should be
requested explicitly with `-f`.

The consequence is that **the output extension is derived from the source codec**,
not chosen by the user, which is why `COPY_SUFFIXES` exists. When the source codec
is not in that table the tool refuses rather than guessing a container:

```
cannot copy codec 'truehd' into a known container;
re-run with --format mp3 (or another format) to transcode
```

*Rejected alternative:* default everything into `.mka`, which can hold nearly any
codec. Rejected because a `.mka` file that half the user's players won't open is a
worse outcome than an error message that names the fix.

### 4.3 One error type, two failure policies

`ExtractError` is the only expected-failure signal, and `main` catches it in two
distinct places with different semantics:

| Phase | Failure | Policy |
| --- | --- | --- |
| Preconditions (`require_tools`, `collect_inputs`, `--list`) | Global | Abort, exit 1 |
| Per-file (`extract_one`) | Local | Report, count, continue |

A missing `ffmpeg` or a typo'd path invalidates the whole run, so failing fast is
honest. A corrupt file in a folder of 400 does not, and aborting there would waste
the work already done. Exit status is `1` if *anything* failed, so the tool stays
usable in a shell `&&` chain; the `n/m succeeded` summary is suppressed for
single-file runs where it would only restate the error.

Unexpected exceptions are deliberately *not* caught — a `JSONDecodeError` from
ffprobe is a bug in this tool, and a traceback is the right output for a bug.
`KeyboardInterrupt` is handled at the entry point and exits `130` per convention.

### 4.4 Destination safety

Three independent guards, in order:

1. `dest.exists() and not args.force` → error before any work.
2. `dest.resolve() == video.resolve()` → refuse to overwrite the input. Reachable
   because an explicitly named file skips the `VIDEO_SUFFIXES` filter, so
   `extract_audio.py song.wav -f wav` is a real path into this check.
3. `-y` / `-n` is passed to ffmpeg to match `--force`, so ffmpeg *also* refuses.

Guard 3 is not redundant: it closes the TOCTOU window between the `exists()` check
and the write, where a concurrent run could create the file.

### 4.5 `-ss` before `-i`, `-t` after

Input seeking is dramatically faster than decoding and discarding, and `-t` placed
after `-i` is measured from the seek point, which is the intuitive reading of
`--start 60 --duration 30`.

*Cost accepted:* input seek lands on the nearest keyframe, so `--start` is
approximate in copy mode. For an audio-only extraction the error is small (audio
frames are short), and correctness-critical trimming is not this tool's job. If it
ever becomes one, the fix is output seeking (`-ss` after `-i`) when `--format` is
given, and it belongs behind an explicit flag.

### 4.6 Sequential batch

Files are processed one at a time. ffmpeg already saturates the disk for copy mode
and multiple cores for transcode, so a worker pool would mostly contend, and
sequential execution keeps stdout/stderr interleaving readable and the code trivial.
See §9 for when this stops being true.

### 4.7 No shell

Every subprocess call passes an argv **list** with `shell=False` (the default), so
filenames containing spaces, quotes, `$`, or `;` are inert. This is the single most
important security property of the tool and should not be traded away for
convenience in logging or dry-run output.

---

## 5. Interface contract

- **stdout** — results (`clip.mp4 -> clip.m4a (4.2 MiB)`), `--list` output, and
  `--dry-run` commands. Machine-readable enough to pipe.
- **stderr** — every error, prefixed `error: `, plus the batch summary.
- **Exit codes** — `0` success; `1` any failure (precondition or per-file);
  `2` argparse usage error; `130` SIGINT.

`--dry-run` is the tool's introspection seam: it prints the exact argv that would
run, which makes ffmpeg behaviour arguable without executing anything.

---

## 6. Resource model

Media is never read by Python. `subprocess.run` hands file paths to ffmpeg, which
streams; peak Python memory is a few hundred kilobytes of ffprobe JSON regardless of
whether the input is 3 MB or 30 GB. Runtime is I/O-bound in copy mode and CPU-bound
in transcode mode, in both cases entirely inside ffmpeg.

---

## 7. Security considerations

| Vector | Handling |
| --- | --- |
| Command injection via filename | argv list, no shell. Not exploitable |
| Path traversal | Out of scope — a local CLI acting as the invoking user |
| Malicious media file | Delegated to ffmpeg; the parsing attack surface is theirs |
| Untrusted `PATH` | `shutil.which` resolves normally; a hostile `PATH` already owns the session |
| ffprobe output | Parsed as JSON, never `eval`'d; `or "{}"` guards an empty response |

---

## 8. Testing

**There are currently no automated tests. This is the largest gap in the project.**

The code was structured to make them cheap, and the intended shape is:

| Layer | Approach | Needs ffmpeg? |
| --- | --- | --- |
| `build_command` | Table-driven assertions on the argv list — copy vs transcode, lossless bitrate suppression, `-ss`/`-t` placement, `-y`/`-n` | no |
| `output_path`, suffix selection | Pure lookups over both tables, including the unknown-codec error | no |
| `collect_inputs` | `tmp_path` trees: recursion, extension filter, sort order, missing path | no |
| `parse_args` | Rejected values exit `2` | no |
| `extract_one` | Monkeypatch `probe_audio_streams` and `subprocess.run`; assert on the guards | no |
| End-to-end | One ~1 s generated clip via `ffmpeg -f lavfi`, marked `skipif(shutil.which("ffmpeg") is None)` | yes, optional |

Only the last row needs the binary, so the suite stays runnable in a bare CI
container.

---

## 9. Known limitations

1. **`-stats` output is swallowed.** `build_command` asks ffmpeg for progress stats
   on stderr, but `subprocess.run(capture_output=True)` captures stderr to build
   error messages, so no progress is ever displayed. Either drop `-stats`, or stream
   stderr through while retaining a tail for error reporting. Currently the flag is
   dead weight and misleading to a reader.
2. **`--dry-run` output is not shell-quoted.** `" ".join(cmd)` produces a line that
   is unsafe to paste when any path contains a space. `shlex.join` is the fix.
3. **No deduplication of inputs.** Passing an overlapping file and directory
   processes the same file twice; the second pass then fails the `exists()` guard.
4. **One track per run.** Extracting all tracks means N invocations. A `--stream all`
   mode would map each stream to its own output in a single ffmpeg pass.
5. **No parallelism.** Justified today (§4.6), but a large tree of transcodes on a
   many-core machine would benefit from a small `ThreadPoolExecutor`, given ordered,
   buffered per-file output.
6. **Bitrate suppression checks encoder names literally** (`"flac"`, `"pcm_s16le"`).
   Adding another lossless encoder means remembering to extend that tuple; a
   `lossless: bool` column in `ENCODERS` would make it structural.
7. **`--start` is keyframe-approximate in copy mode** (§4.5).
8. **Language tags are displayed but not selectable.** `--stream` takes an index
   only; `--language jpn` is the obvious ergonomic follow-up and the data is already
   probed.

## 10. Extension points

Adding an output format is a one-line change to `ENCODERS` — the `--format` choices,
help text, and suffix selection all derive from it. Adding a copyable source codec
is one line in `COPY_SUFFIXES`. Anything that needs to change the *shape* of the
ffmpeg invocation belongs in `build_command`, which is the only place that knows
ffmpeg's flag grammar and should stay that way.
