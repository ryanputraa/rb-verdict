# Changelog

All notable changes to Verdict are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Renamed the project from uji to Verdict. The repository is now `ryanputraa/rb-verdict`, the
  distribution is `rb-verdict`, the import package is `rb_verdict` and the command is `verdict`. The
  default config is `verdict.yaml`, the cache lives in `.verdict/`, and the `command` provider sets
  `VERDICT_PROMPT`, `VERDICT_SYSTEM` and `VERDICT_MESSAGES`.

### Fixed

- A Python check that returns a dict with both `pass` and `score` keeps its score. The score used to
  be replaced by 1 or 0, which skewed weighted scores and made a check's `threshold` meaningless.
- A run no longer hangs when writing an answer to the cache fails while other cases wait for the same
  request. Every case that shares the request now reports the error.
- `--min-pass-rate` compares the exact share of passing cases. It used the rate rounded to four
  decimals, so 1808 passes out of 2009 (89.995%) met a minimum of 0.9.
- A JSON Schema whose `type` holds something other than a type name, such as a mapping, is reported
  as a config error instead of stopping Verdict with a traceback.
- Provider settings of the wrong kind (`headers`, `extra_body`, `env` or `replies` that aren't a mapping,
  a `cwd` that isn't text, a negative `retries`) are config errors with the file and line. They used
  to crash with a traceback or fail every case with an unrelated error.

## [0.1.0] - 2026-12-16

The first release.

### Added

- `verdict run`: runs every test against every prompt and provider (or the ones a test pins), with
  `-p/--provider`, `--prompt` and `-k/--filter` to narrow the matrix, `--list` to preview it, and
  `--min-pass-rate` to gate on a share of passing cases.
- YAML configs with defaults, shorthand assertions, and tests from CSV, YAML or JSONL files. Config
  errors name the file, the line and the path, such as
  `verdict.yaml:14: tests[2] (refund).assert[0]: unknown assertion type 'contians'; did you mean 'contains'?`.
- Prompt templates with `{{ var }}`, dotted paths, the `json`, `upper`, `lower` and `trim` filters,
  and `\{{` for a literal brace. A missing variable or unknown filter is an error.
- 22 assertion types: `equals`, `contains`, `icontains`, `contains-any`, `contains-all`,
  `icontains-any`, `icontains-all`, `starts-with`, `ends-with`, `regex`, `is-json`, `json-schema`,
  `json-path`, `length`, `word-count`, `max-length`, `min-length`, `latency`, `similar`, `refusal`,
  `judge` and `python`. Any type can be negated with `not-`, weighted, and scored types take a
  threshold.
- A built-in JSON Schema validator covering the keywords used for model output (2020-12, with the
  draft-07 and draft-04 spellings), with `$ref` inside the schema. Unsupported keywords are
  reported, not ignored.
- Weighted scores and per-test thresholds.
- Providers: `openai` for any OpenAI-compatible chat completions endpoint, `command` for any program
  that reads a prompt on stdin, and `echo` for trying a config for free. `${VAR}` and
  `${VAR:-default}` expand in provider settings, and a provider marked `judge_only` only grades.
- Retries with backoff on 408, 409, 429 and 5xx responses, honouring `Retry-After`; per-provider and
  overall concurrency limits.
- A SQLite answer cache keyed by everything that changes an answer (model, parameters, messages,
  endpoint and provider settings) and never by API keys or other secrets. Identical requests in one
  run are sent once.
- Reports: terminal, JSON (`-o`), JUnit XML, Markdown (for `$GITHUB_STEP_SUMMARY`) and a
  self-contained HTML report with filters, a search box and a strict Content Security Policy.
- `verdict compare` to find regressions between two runs, with `--markdown` for pull request summaries.
- `verdict init` to write a starter config and `verdict cache clear` to empty the cache.
- Examples: a support bot that runs offline against a small stand-in server, an order agent tested
  through the `command` provider, and a JSON extraction suite comparing two models and two prompts.
- Type hints throughout, checked with `mypy --strict`, and a `py.typed` marker.

[Unreleased]: https://github.com/ryanputraa/rb-verdict/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/ryanputraa/rb-verdict/releases/tag/v0.1.0
