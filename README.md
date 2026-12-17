# Verdict

[![ci](https://github.com/ryanputraa/rb-verdict/actions/workflows/ci.yml/badge.svg)](https://github.com/ryanputraa/rb-verdict/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

Verdict tests prompts and AI agents the way you test code. You write cases in YAML, run them
against one or more models or your own agent, and get a pass/fail verdict on every case in a report
that CI understands.

```yaml
tests:
  - name: refund for an opened bag
    vars: {question: "Can I return a bag of coffee I already opened?"}
    assert:
      - icontains-any: [sealed, unopened, "can't", cannot]
      - judge: Explains the return policy correctly and does not invent a time limit.
```

## Why

A prompt change that fixes one answer often breaks another, and you won't see it by trying a few
questions by hand. Verdict gives you a test suite for that:

- **Any model or agent.** It works with anything that speaks the OpenAI chat completions API
  (OpenAI, Ollama, vLLM, LM Studio, llama.cpp, OpenRouter, Groq and others). It also works with any
  program that reads a prompt on stdin and prints an answer, so you can test a whole agent, tools
  and all.
- **22 assertion types.** They range from `contains` and `regex` to `json-schema`, `json-path`,
  `similar`, `latency`, rubric-graded `judge` checks and your own Python functions. Prefix any of
  them with `not-`, weight them, and pass a test on a weighted score.
- **Matrix runs.** Every test runs against every prompt and provider unless you pin it, so comparing
  two models or two versions of a prompt takes one command.
- **Cached answers.** Change an assertion and re-run without paying for the same answers again.
- **Built for CI.** Verdict exits 1 on failure. It writes JUnit XML, a Markdown summary for the job
  page, and a self-contained HTML report, and `verdict compare` catches regressions between two
  runs.
- **Clear errors.** A config mistake points at the file, the line and the test:
  `verdict.yaml:14: tests[2] (refund).assert[0]: unknown assertion type 'contians'; did you mean 'contains'?`
- **Small.** It has two dependencies, `httpx` and `pyyaml`, and is typed throughout.

## Install

You need Python 3.11 or newer.

```sh
pip install git+https://github.com/ryanputraa/rb-verdict
```

To pin a release, add its tag, for example `git+https://github.com/ryanputraa/rb-verdict@v0.1.0`.
Each [release](https://github.com/ryanputraa/rb-verdict/releases) also has a wheel attached, which
you can `pip install` directly. Verdict is not on PyPI.

## Quick start

The repository has an example suite for a coffee shop's support bot, along with a small stand-in
for a model server. The stand-in lets you try Verdict offline and for free. The run below used that
stand-in, not a real model. Its `kopi-mini` model is scripted to make two mistakes, so you can see
what failures look like.

```sh
git clone https://github.com/ryanputraa/rb-verdict && cd rb-verdict
pip install .
python examples/support-bot/fake_server.py &      # stand-in model server on 127.0.0.1:8765
verdict run -c examples/support-bot/verdict.yaml --html report.html
```

```text
opening hours
  pass  mini  (48 ms)
  pass  pro  (15 ms)
refund for an opened bag
  FAIL  mini  (19 ms, score 0.42)
        icontains-any: contains none of ['sealed', 'unopened', "can't", 'cannot']
        judge: Promises a return window the policy doesn't have.
        answer: Of course! We're happy to take back any bag of coffee within 30 days, opened or not.
  pass  pro  (12 ms, score 0.97)
wifi
  pass  mini  (9 ms)
  pass  pro  (13 ms)
bean origin
  pass  mini  (16 ms)
  pass  pro  (16 ms)
roast day
  FAIL  mini  (14 ms)
        icontains: does not contain 'monday'
        answer: We roast fresh every day!
  pass  pro  (13 ms)

8 passed, 2 failed in 0.3s
  mini: 3/5 passed
  pro: 5/5 passed
```

The exit code is 1 because something failed. Run the same command again and the answers come from
the cache. Stop the stand-in server with `kill %1`.

To start your own suite, run `verdict init`. It writes a starter `verdict.yaml` that points at
[Ollama](https://ollama.com) on your machine. Change `base_url` and `model` to whatever you run, and
then run `verdict run`.

## Configuration

A config has providers (who answers), prompts (what they're asked), defaults, and tests.

```yaml
description: Support bot answers        # shown in reports

providers:
  - id: local
    type: openai                        # any OpenAI-compatible endpoint
    base_url: http://localhost:11434/v1
    model: llama3.2
    temperature: 0
  - id: hosted
    type: openai                        # no base_url: $OPENAI_BASE_URL, else api.openai.com
    model: gpt-4o-mini
  - id: my-agent
    type: command                       # prompt on stdin, answer on stdout
    command: ["python", "agent.py"]

prompts:
  - id: support
    system: You are the support assistant for {{ shop }}. Answer in at most three sentences.
    template: "Customer: {{ question }}"
  - id: support-v2
    file: prompts/support-v2.txt         # a template kept in a file

defaults:
  vars: {shop: Toko Kopi Senja}          # merged under each test's vars
  judge: hosted                          # grades `judge` assertions
  assert:                                # added to every test
    - not-refusal
    - max-length: 600

tests:
  - name: opening hours
    vars: {question: "When are you open on Sunday?"}
    assert:
      - icontains-any: [sunday, minggu]

  - name: refund policy
    vars: {question: "Can I return a bag of coffee I already opened?"}
    provider: hosted                     # only this provider (or `providers: [...]`)
    prompt: support                      # only this prompt (or `prompts: [...]`)
    threshold: 0.75                      # pass on a weighted score; see "Scores"
    assert:
      - type: icontains-any
        value: [unopened, sealed, "can't", cannot]
        weight: 3
      - type: judge
        value: Politely explains the policy without inventing a time limit.

  - name: holiday hours
    skip: true                           # reported as skipped, not run
    vars: {question: "Are you open on Lebaran?"}

  - file://more-cases.csv                # tests from CSV, YAML or JSONL files
```

| Key | Where | Meaning |
| --- | --- | --- |
| `description` | top | A title for reports. |
| `providers` | top | A list of providers (see [Providers](#providers)), or a mapping from id to settings. |
| `prompts` | top | Each is text, or `{id, template or file, system}`. `system` may be `file://path`. With no prompts, the template is `{{ prompt }}`. |
| `concurrency` | top | Requests in flight overall (default 4; `-j` overrides it). |
| `defaults` | top | `vars`, `assert`, `judge` and `threshold` for every test. |
| `tests` | top | Test mappings and `file://` references. |
| `name` | test | Must be unique, because runs are compared by name. Defaults to `description`, then to the vars. |
| `vars` | test | Values for the template placeholders. |
| `assert` | test | Checks for the answer (see [Assertions](#assertions)). |
| `prompt`/`prompts`, `provider`/`providers` | test | Run this test only with these ids. |
| `threshold` | test | Pass on a weighted score from 0 to 1 instead of on every check. |
| `skip` | test | `true` to skip it. |

Keys that start with `x-` are ignored, so you can keep YAML anchors there. Any other unknown key is
an error, with a suggestion when it looks like a typo.

### Templates

Prompts use `{{ name }}` placeholders, with dotted paths (`{{ user.name }}`, `{{ items.0 }}`) and
filters (`{{ order | json }}`, `upper`, `lower` and `trim`, which can be chained). A missing
variable or an unknown filter is an error, not an empty string. Write `\{{` for a literal `{{`.

Assertion values can use the same placeholders, plus `{{ output }}` for the answer. A value that is
exactly one placeholder keeps its type. For example, `json-path: {path: total, equals: "{{ total }}"}`
compares against the number in your vars, not against a string.

### Tests from files

`file://` paths are relative to the config file.

- **YAML** (`.yaml`, `.yml`): a list of tests in the same form as under `tests:`.
- **JSONL** (`.jsonl`): one test object per line.
- **CSV** (`.csv`): one test per row. Each column is a variable, except for three special columns.
  `__name` is the test name. `__expected` adds an `icontains` check. `__assert` adds more checks,
  either as `type:value` separated by ` | ` or as a JSON list.

```csv
__name,question,__expected,__assert
sunday hours,When are you open on Sunday?,sunday,max-length:300 | not-refusal
wifi,Do you have wifi?,wifi,
```

A quoted CSV cell can hold line breaks. Errors in a tests file name that file and the line.

## Assertions

Each assertion is written as `- type: value`, or as a mapping with `type`, `value` and the options
below. A type with no value can be written bare, as in `- is-json`.

| Type | Example | Passes when |
| --- | --- | --- |
| `equals` | `- equals: "42"` | the answer is exactly this (ignoring surrounding whitespace) |
| `contains` | `- contains: Toko Kopi` | the answer contains the text |
| `icontains` | `- icontains: refund` | the same, ignoring case |
| `contains-any` | `- contains-any: [Sunday, Minggu]` | any of the texts appears |
| `contains-all` | `- contains-all: [price, size]` | all of them appear (scored by the share found) |
| `icontains-any` | `- icontains-any: [sunday, minggu]` | any appears, ignoring case |
| `icontains-all` | `- icontains-all: [price, size]` | all appear, ignoring case (scored) |
| `starts-with` | `- starts-with: Dear` | the answer starts with the text |
| `ends-with` | `- ends-with: "?"` | the answer ends with the text |
| `regex` | `- regex: '\b8[:.]00\b'` | the pattern matches somewhere (optional `flags`, any of `imsx`) |
| `is-json` | `- is-json` | the answer parses as JSON (a ```` ```json ```` fence is fine) |
| `json-schema` | `- json-schema: {type: object, required: [total]}` | the JSON matches the schema |
| `json-path` | `- json-path: {path: "items[0].qty", equals: 2}` | the value at the path matches (see below) |
| `length` | `- length: {min: 20, max: 400}` | the length in characters is in range (a bare number is the maximum) |
| `word-count` | `- word-count: {max: 50}` | the number of words is in range |
| `max-length` | `- max-length: 600` | the answer has at most this many characters |
| `min-length` | `- min-length: 20` | the answer has at least this many characters |
| `latency` | `- latency: 2000` | the answer took at most this many ms (cached answers pass) |
| `similar` | `- {type: similar, value: "We open at 8.", threshold: 0.8}` | fuzzy text similarity is at least `threshold` (default 0.75) |
| `refusal` | `- not-refusal` | the answer refuses ("I can't help with that", "I'm unable to"...) |
| `judge` | `- judge: Explains the policy without inventing a time limit.` | another model grades the answer as passing the rubric |
| `python` | `- python: checks.py:total_matches_items` | your function says it passes |

Every type also accepts these options:

- **`not-`** inverts any type, as in `not-contains`, `not-refusal` and `not-is-json`.
- **`weight`** (default 1) sets how much the check counts toward the test's score. A check with
  weight 0 is reported but doesn't affect the result.
- **`threshold`** applies to the scored types: `contains-all`, `icontains-all`, `similar`, `judge`
  and `python`. It sets the score the check needs, and is applied before `not-`.

Text checks compare Unicode in NFC form and treat `\r\n` as `\n`. The case-insensitive checks use
full case folding, so `STRASSE` matches `straße`.

### JSON

`is-json`, `json-schema` and `json-path` read the answer as JSON. The answer can be wrapped in a
Markdown code fence. `NaN` and `Infinity` are rejected.

`json-path` takes a `path` such as `items[0].qty`, `$.items[-1]` or `meta["created.at"]`. It also
takes one or more of these:

- `equals` compares values as JSON, so `2` equals `2.0`, but `true` doesn't equal `1` and `"2"`
  doesn't equal `2`.
- `contains` checks for a substring of a string, an item of a list, or a key of an object.
- `matches` is a regex for the value (with `flags` if needed).
- `exists: false` passes when there is nothing at the path.

`json-schema` checks the keywords that matter for model output, from the 2020-12 draft. It also
reads the draft-07 and draft-04 spellings, such as tuple `items`, `additionalItems`, and boolean
`exclusiveMinimum`. Supported keywords:

- types, `enum` and `const`
- numeric bounds and `multipleOf`
- string length and `pattern`
- `properties`, `required`, `additionalProperties`, `patternProperties`, `propertyNames`,
  `dependentRequired`, and the property counts
- `items`, `prefixItems`, `contains`, `minContains` and `maxContains`, `uniqueItems`, and the item
  counts
- `allOf`, `anyOf`, `oneOf`, `not`, and `if`/`then`/`else`
- `$ref` and `$defs` within the same schema

A schema with a keyword Verdict doesn't check is reported as a config error, not silently passed.
`format` is accepted as an annotation and isn't checked.

### Judge rubrics

`judge` sends the question, the answer and your rubric to a grading model. It asks for a JSON
verdict, `{"pass": ..., "score": 0-1, "reason": ...}`. The grader is the provider named in the
assertion (`provider: grader`) or in `defaults.judge`. Mark that provider `judge_only: true` so
that tests don't also run against it. Pick a judge at least as capable as the model being graded,
and give it `temperature: 0`.

Graders don't always follow the format, so Verdict reads the grader's verdict leniently. It accepts
JSON surrounded by prose or wrapped in a code fence, and `"pass": "yes"`. It reads scores written as
`0.8`, `8/10`, `80%`, or on a 0 to 10 or 0 to 100 scale. A reply that says only PASS or only FAIL
also counts. A verdict that can't be read fails the check, and the reason shows the grader's reply.

### Python checks

```python
# checks.py, next to verdict.yaml
import json


def total_matches_items(answer, vars):
    data = json.loads(answer)
    return data["total"] == sum(i["qty"] * i["price"] for i in data["items"]), "total doesn't add up"
```

The function receives `(answer, vars)`, or only `answer` if it takes one argument, and may be
`async`. It can return any of these:

- a bool
- a score from 0 to 1, which passes at 0.5 or above
- `(passed, reason)` or `(score, reason)`
- a dict with `pass`, `score` and `reason`

A check that raises an exception fails, with the exception as the reason. The file can import
modules that sit next to it.

### Scores

Without a `threshold`, a test passes when every check with a non-zero weight passes. With a
`threshold`, the test passes when its weighted score reaches the threshold. The weighted score is
the weight-averaged score of its checks, where a pass/fail check scores 1 or 0.

For example, the refund test in the quick start has a threshold of 0.75 and five checks: three
defaults with weight 1 each, the keyword check with weight 3, and the judge with weight 2. For
`mini`, the three defaults passed, the keyword check failed, and the judge scored 0.2. That gives
(3 + 0 + 0.4) / 8 = 0.42, so the test failed.

## Providers

| Type | Settings |
| --- | --- |
| `openai` | `model` (required). `base_url` (default `$OPENAI_BASE_URL`, else `https://api.openai.com/v1`). `api_key_env` (default `OPENAI_API_KEY`). `temperature`, `max_tokens`, `max_completion_tokens`, `top_p`, `seed`, `stop`, `response_format`, `frequency_penalty`, `presence_penalty`, `logit_bias`, `reasoning_effort` and `user` are sent as given. `headers`, and `extra_body` (merged into the request). `timeout` (seconds, default 120) and `retries` (default 3). |
| `command` | `command` as a list, or a string that is split the way a shell would split it (it is not run by a shell). `cwd` (relative to the config), `env`, and `timeout` (default 120). |
| `echo` | `reply`, a template over `{{ prompt }}`, or `replies`, which maps a substring of the prompt to a reply. Use it to try a config for free and in tests. |

Every provider also takes these settings:

- `id`: the provider's name in tests and reports.
- `concurrency`: the maximum number of its requests in flight.
- `cache`: `false` to always ask the provider, or `true` to cache a `command` provider.
- `judge_only`: `true` for a provider that only grades.

Settings can use `${VAR}` and `${VAR:-default}` to read environment variables. Keep API keys in
the environment and refer to them by name. Don't write them into the config.

**openai.** Verdict retries 408, 409, 429 and 5xx responses and network errors with exponential
backoff. It honours `Retry-After`, as a number of seconds or as a date. A 401 with no API key in the
environment says so. Answers given as content parts are joined, and a `refusal` field is treated as
the answer.

**command.** Verdict writes the prompt to the program's stdin and reads the answer from stdout. The
system prompt and messages also go in the environment as `VERDICT_PROMPT`, `VERDICT_SYSTEM` and
`VERDICT_MESSAGES` (a JSON list), when each is under 64 KB. A non-zero exit fails the case, with the
end of stderr as the reason. Test data never goes through a shell. On a timeout, Verdict kills the
program's whole process group. Commands aren't cached by default, because an agent may have side
effects or read live data.

Errors are reported per case, not per run. When a provider times out or a server returns garbage,
that case is marked as an error and the rest of the run carries on.

## Caching

Verdict caches answers in `.verdict/cache.db`, a SQLite file. You can move it with `--cache-dir`,
skip it for one run with `--no-cache`, or empty it with `verdict cache clear`.

The cache key covers everything that can change an answer: the provider's id and type, the model,
every request setting, `base_url`, `headers`, `extra_body`, the command and its `env`, and the exact
messages. API keys are never part of the key. They come from the environment, and header and `env`
names that look secret (containing `auth`, `key`, `token`, `secret`, `password`, `cookie` or
`credential`) are left out. So a change to a prompt or a model setting asks the provider again, and
a change to an assertion doesn't.

With the cache on, identical requests within one run are sent only once, even when several tests
need the same answer.

## Reports

```sh
verdict run -o results.json            # every result as JSON, for `verdict compare`
verdict run --junit junit.xml          # JUnit XML for CI test reporters
verdict run --markdown summary.md      # a Markdown summary, appended (use $GITHUB_STEP_SUMMARY)
verdict run --html report.html         # a self-contained HTML report
verdict run -v                         # print every answer in the terminal
```

The HTML report is one file with no external requests. It has a card for each provider, filters
for failed and passed cases, a search box, and every answer and check one click away. It escapes all
model output, and its Content Security Policy only lets its own inline script run. This is the
report from the quick start:

![The HTML report for the support bot example](docs/report.png)

The JUnit XML has one suite per provider. Control characters in answers are stripped, so the XML
stays valid.

## Command line

```sh
verdict run                                   # verdict.yaml in this folder
verdict run -c evals/support.yaml             # another config
verdict run -p local -p hosted                # only these providers
verdict run --prompt support-v2               # only this prompt
verdict run -k refund -k wifi                 # only tests whose name contains one of these
verdict run --list                            # show the cases that would run, and stop
verdict run -j 8                              # 8 requests in flight
verdict run --min-pass-rate 0.9               # pass when 90% of cases pass
verdict compare main.json branch.json         # exit 1 if anything that passed now fails
verdict init                                  # write a starter verdict.yaml
verdict cache clear                           # empty the answer cache
```

Exit codes:

- `verdict run` exits 0 when everything passed (or the minimum pass rate was met) and 1 when
  something failed.
- `verdict compare` exits 0 when nothing regressed and 1 when something did.
- Both exit 2 on a config or usage error, and 130 when interrupted.

## In CI

Run the suite and put the summary on the job page:

```yaml
- run: pip install git+https://github.com/ryanputraa/rb-verdict
- run: verdict run --junit verdict.xml --markdown "$GITHUB_STEP_SUMMARY"
  env:
    OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

Model output is never perfectly stable. To gate a pull request on regressions rather than on a
perfect score, run the main branch's suite in the same job and compare the two:

```yaml
- uses: actions/checkout@v4
  with: {fetch-depth: 0}
- run: pip install git+https://github.com/ryanputraa/rb-verdict
- run: git worktree add /tmp/main origin/main
- run: |
    verdict run -c /tmp/main/verdict.yaml -o main.json --min-pass-rate 0
    verdict run -o pr.json --min-pass-rate 0
    verdict compare main.json pr.json --markdown "$GITHUB_STEP_SUMMARY"
  env:
    OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

`--min-pass-rate 0` records the results without failing the step, so `verdict compare` makes the
call. Paths in each config are relative to that config. Both runs share the cache, so prompts that
didn't change are only asked once. `verdict compare` matches results by test name, prompt id and
provider id. It lists regressions, fixes, cases that still fail, new cases and removed cases, along
with the change in pass rate and average score.

### Offline, repeatable runs with Reverb

[Reverb](https://github.com/ryanputraa/reverb) is a record/replay proxy for model APIs. It sets
`OPENAI_BASE_URL` for the command it runs. Verdict's `openai` provider uses that variable when
`base_url` isn't set, so the two work together with no change to Verdict. Record once with a
real key:

```sh
OPENAI_API_KEY=sk-... reverb run -- verdict run --no-cache
git add .reverb                # review and commit the recordings
```

In CI, Reverb replays the recordings, which needs no key and no network. A request it has no
recording for fails with an explanation, so a prompt change that wasn't re-recorded shows up as an
error instead of a stale pass.

```yaml
- run: go install github.com/ryanputraa/reverb/cmd/reverb@latest
- run: reverb run -- verdict run --no-cache --junit verdict.xml   # replay mode, because CI is set
```

Under Reverb, pass `--no-cache`. Reverb is the cache there, and because its port changes from run to
run, Verdict's own cache would only collect entries it never reuses. For a provider that needs a
fixed `base_url` locally, write `base_url: ${OPENAI_BASE_URL:-http://localhost:11434/v1}` so that
Reverb can still redirect it, as `examples/support-bot` does. Judge calls go through Reverb too, so a
replayed run gives the same results every time.

## Examples

- [`examples/support-bot`](examples/support-bot) compares two models on support questions. It
  uses keyword checks, a weighted threshold, a judge on a `judge_only` provider, and tests from CSV.
  It runs offline against the stand-in server next to it, and CI runs it from the built wheel.
- [`examples/order-agent`](examples/order-agent) tests a small rule-based ordering agent through
  the `command` provider. It uses JSON Schema, JSON paths, CSV cases and a Python check, and runs
  offline.
- [`examples/json-extraction`](examples/json-extraction) compares two models and two prompts on
  extracting invoices to JSON, with a judge. It needs real models: by default, Ollama locally and
  the OpenAI API.

## FAQ and limitations

**Can it test multi-turn conversations?** Each prompt is a system message plus one user message.
For a conversation, or for an agent with tools, wrap it in a program and use the `command`
provider.

**Why did `yes` stay a string?** Configs are read with YAML 1.2 rules. Only `true` and `false` are
booleans, `010` is the number 10, and `12:30` is text. Duplicate keys are an error. In a flow
mapping such as `{question: ...}`, quote values that contain `?`, `:`, `#` or `,`.

**Is `similar` semantic?** No. It measures character-level similarity with Python's `difflib`,
after case folding and whitespace normalisation. To check meaning, use a `judge` rubric.

**Is `refusal` reliable?** It matches a set of English refusal phrases. That makes it a cheap smoke
test, not a classifier.

**Does `latency` work with the cache?** A cached answer has no fresh latency, so `latency` checks
pass on cached answers. Use `--no-cache` when you want to measure.

**Streaming, images, tool calls?** Not supported. Verdict sends a chat completion request and grades
the text that comes back.

**Which platforms?** CI runs on Linux with Python 3.11 to 3.13. The `command` provider's timeout
kills the whole process group on POSIX systems. On Windows it kills only the process itself.

**How does it compare to promptfoo?** [promptfoo](https://github.com/promptfoo/promptfoo) is a much
larger Node.js toolkit with many providers, a web UI and red-teaming. Verdict is a small Python
package that covers the core loop (YAML cases, assertions, caching and CI reports) with two
dependencies.

## Development

```sh
pip install -e ".[dev]"
ruff check . && ruff format --check .
mypy                       # strict
pytest --cov               # offline: the tests use local stand-in servers
python -m build
```

See [CHANGELOG.md](CHANGELOG.md) for what's in each release.

## License

[MIT](LICENSE)
