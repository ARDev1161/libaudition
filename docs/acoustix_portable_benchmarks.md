# Portable spatial benchmark (SSL, SST, SSS)

This is a test-only foundation, not a change to the runtime or its defaults.
The paired comparator and incomplete-evidence contracts are portable Python
standard-library code. The Linux native replay runner builds the same
LibAudition code against two independently built ODAS libraries. It checks
dynamic linkage, hashes the binaries, input WAV, ground-truth oracle, native
trace, native summary and configuration, and fails on incomplete trace clocks
or dropped records. Backend differences cannot be attributed to different
input files. A missing quality result is not a passing comparison.

## First measured native comparison

- LibAudition runtime: `ebe5b11a687d44587f7a0e1af8da7716a0f068f5`.
- Upstream ODAS: `bcb845434495e293df3d48f1203b7a86e1852449`.
- ODAS dev: `4c8e3bfcb56124ee340477a2443ea2ebe11ee712`.
- Four deterministic analytic far-field fixtures (silence, static, moving,
  overlapping two sources), 16 kHz, six input channels, four microphones on
  a 32 mm radius, 128-sample hops, 256-sample frames, 343 m/s.
- Two profiles, three repeats per arm; alternating arm order, 48 native
  replays on Linux x86-64. No forced ODAS random seed; all three trace hashes
  per case/profile/arm matched in this run.
- Default profile is the existing upward-facing ReSpeaker angular response.
  An explicit near-plane prior is a diagnostic profile for these horizontal
  fixtures only; it is **not** a change to production or a general 3-D solution.

| Profile | Fixture | SSL recall both | SST recall upstream/dev | IDF1 upstream/dev | CPU seconds upstream/dev | Peak RSS MiB upstream/dev |
|---|---|---:|---:|---:|---:|---:|
| Default | silence | n/a | n/a | n/a | .13/.13 | 11.56/11.54 |
| Default | static | 37.6% | 0/0% | 0/0 | .14/.15 | 11.77/11.74 |
| Default | moving | 60.5% | 0/0% | 0/0 | .16/.15 | 12.16/12.16 |
| Default | two | 33.8% | 0/0% | 0/0 | .15/.17 | 12.18/12.16 |
| Near-plane | silence | n/a | n/a | n/a | .12/.13 | 11.19/11.18 |
| Near-plane | static | 100% | 97.2/90.8% | .927/.893 | .14/.14 | 11.51/11.54 |
| Near-plane | moving | 99.8% | 98.6/98.6% | .297/.297 | .16/.15 | 11.88/11.88 |
| Near-plane | two | 88.2% | 74.6/74.6% | .776/.776 | .15/.14 | 11.91/11.90 |

CPU is user + system time of the entire offline native replay process,
including startup and output, not a real-time per-hop budget. GNU time
reports it with 0.01 s resolution; peak RSS is its maximum resident set
size, not allocated heap. Values are medians of three local repetitions.
Timing differences this small do not establish a performance win.

The default-profile tracks did not match the horizontal ground truth under a
45-degree spherical gate, despite raw track and separated-frame counts
increasing on dev. Near-plane static acquisition worsened from 112 to
368 ms on dev; moving and two-source results matched upstream. Moving IDF1
remained low and two-source acquisition took 1080 ms in both arms. Silence
produced no candidates or tracks. This evidence does not justify promoting
the dev backend. [Machine-readable measured evidence](evidence/spatial_native_ab_2026-12-29.json)
contains all repeats and the exact comparison identities.

## Interpretation

The independent trace scorer uses maximum-cardinality, minimum spherical
angular-cost one-to-one matching per hop (45-degree diagnostic gate).
Candidate recall and precision count matched proposals against active
source-hops and all proposal observations, respectively. SST recall and
precision apply the same association to tracks. IDF1 uses global one-to-one
source/track identity association. Azimuth errors are conditional on a
matched proposal, not a substitute for spherical coverage. False tracks are
distinct IDs never associated with a reference; false proposal counts include
silent intervals. Birth latency is measured from the oracle source start to
the first matched hop midpoint, and is missing if any source is never
acquired. No retirement latency is inferred without an explicit expiry trace.

SSS metrics are deliberately empty: output frame counts do not measure
separation quality. The current offline runner does not establish a
per-source, sample-aligned reference/output relationship across inactive
chunks. Future work must establish that mapping, account for algorithmic
latency and measure independent separation metrics (SI-SDR improvement,
interference/leakage and retained source energy). These analytic voice-like
signals are not real recordings, real speech, hardware, or an ASR benchmark.
The measured comparison is incomplete and cannot pass the full SSL/SST/SSS
acceptance contract.

## Reproduce

Install CMake, Ninja, GNU time, pkg-config, a C++ compiler, Python 3,
FFTW, ALSA, libconfig and PulseAudio development headers. Run the contract
suite from the repository root:

```sh
python3 -m unittest discover -s tests/integration -p 'test_acoustix*.py' -v
python3 tests/integration/generate_spatial_fixtures.py --output /tmp/spatial-fixtures
```

The workflow `acoustix-portable-benchmarks.yml` contains the pinned source
checkout, separate CMake builds and full paired replay command. For local
reproduction follow those commands with a local temporary directory in
place of RUNNER_TEMP and set `--repeat 3`. No private corpus, credentials, or
audio device are required. Use `--time-tool` if GNU time is installed outside
/usr/bin. CI's single repetition checks reproducibility of the measurement
pipeline, not quality improvement.

Next: freeze a licensed real corpus and compare the two native arms using
the exact same recorded input, independent oracle and timestamp contract;
record sample-aligned separated outputs before enabling SSS acceptance.
Keep experimental backend changes isolated from the stable library API.
