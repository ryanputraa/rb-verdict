# uji

*Uji* is Indonesian for "test". It tests prompts and AI agents the way you test code: write cases in
YAML, run them against one or more models or your own agent, and get a pass/fail report that CI
understands.

```
$ uji run
opening hours
  pass  local  (812 ms)
  pass  hosted  (640 ms)
refund policy
  pass  local  (1022 ms)
  FAIL  hosted  (701 ms)
        icontains-any: contains none of ['unopened', 'sealed', "can't", 'cannot']
        answer: Of course! We're happy to take back any bag of coffee within 30 days…

3 passed, 1 failed in 2.1s
  local: 2/2 passed
  hosted: 1/2 passed
```

- **Any model or agent.** Anything that speaks the OpenAI chat completions API (OpenAI, Ollama, vLLM,
  LM Studio, llama.cpp, OpenRouter, Groq...), or any program that reads a prompt on stdin and prints
  an answer, so you can test a whole agent, tools and all.
- **22 assertion types**, from `contains` and `regex` to `json-schema`, `json-path`, `similar`,
  `latency`, LLM-graded `judge` rubrics and your own Python functions. Prefix any of them with `not-`.
- **Matrix runs.** Every test runs against every prompt and provider unless you pin it, so comparing
  two models or two prompt versions is one command.
- **Cached answers.** Change an assertion and re-run without paying for the same answers again.
- **CI reports.** Exit code 1 on failure, JUnit XML, a Markdown summary for pull requests, a
  self-contained HTML report, and `uji compare` to catch regressions between runs.
- **Small.** Two dependencies (`httpx`, `pyyaml`).

## Install

```sh
pip install git+https://github.com/ryanputraa/uji
uji init        # writes a starter uji.yaml
uji run
```

## A config

```yaml
description: Support bot answers

providers:
  - id: local
    type: openai                       # any OpenAI-compatible endpoint
    base_url: http://localhost:11434/v1
    model: llama3.2
    temperature: 0
  - id: my-agent
    type: command                      # prompt on stdin, answer on stdout
    command: ["python", "agent.py"]

prompts:
  - id: support
    system: You are the support assistant for {{ shop }}. Answer in at most three sentences.
    template: "Customer: {{ question }}"

defaults:
  vars: {shop: Toko Kopi Senja}
  judge: local                         # grades `judge` assertions
  assert:                              # applied to every test
    - not-refusal
    - max-length: 600

tests:
  - name: opening hours
    vars: {question: "When are you open on Sunday?"}
    assert:
      - icontains-any: [sunday, minggu]

  - name: refund policy
    vars: {question: "Can I return a bag of coffee I already opened?"}
    threshold: 0.75                    # pass on weighted score instead of all-or-nothing
    assert:
      - type: icontains-any
        value: [unopened, sealed, "can't", cannot]
        weight: 3
      - type: judge
        value: Politely explains the policy without inventing a time limit.

  - file://more-cases.csv              # tests can also come from CSV, YAML or JSONL files
```

Prompts use `{{ name }}` placeholders (with `{{ user.name }}`, `{{ items.0 }}` and `| json`,
`| upper`, `| lower`, `| trim`). A missing variable is an error, not an empty string. Assertion values
can use the same placeholders.

### Assertions

| Type | Value | Passes when |
| --- | --- | --- |
| `equals` | text | the answer is exactly this (trimmed) |
| `contains`, `icontains` | text | the answer contains it (`i`: ignoring case) |
| `contains-any`, `contains-all` | list | any / all of them appear (also `icontains-…`) |
| `starts-with`, `ends-with` | text | |
| `regex` | pattern | the pattern matches somewhere |
| `is-json` | | the answer parses as JSON (a ` ```json ` fence is fine) |
| `json-schema` | schema | the JSON matches the schema |
| `json-path` | `{path, equals \| contains}` | e.g. `{path: items[0].qty, equals: 2}` |
| `length`, `word-count` | number or `{min, max}` | |
| `max-length`, `min-length` | number | |
| `latency` | ms | the answer took at most this long (cached answers pass) |
| `similar` | text | fuzzy similarity is at least `threshold` (default 0.75) |
| `refusal` | | the answer refuses ("I can't help with that"…) |
| `judge` | rubric | another model grades the answer against the rubric |
| `python` | `file.py:function` | your function returns True, a score ≥ 0.5, or `(passed, reason)` |

Any type takes a `not-` prefix (`not-contains`, `not-refusal`), a `weight`, and scored types
(`contains-all`, `similar`, `judge`, `python`) take a `threshold`. Short forms work too:
`- is-json`, `- "icontains: refund"` and `- icontains: refund`.

`judge` uses the provider named in the assertion or in `defaults.judge`, and asks it for a JSON
verdict. Pick a judge at least as capable as the model being graded.

`python` checks load from your repo, relative to the config file:

```python
# checks.py
def total_matches_items(answer, vars):
    data = json.loads(answer)
    return data["total"] == sum(i["qty"] * i["price"] for i in data["items"]), "total doesn't add up"
```

A check that raises counts as failed, with the exception as the reason.

### Tests from a spreadsheet

In a CSV, each column is a variable, except `__name`, `__expected` (adds an `icontains` check) and
`__assert` (more checks as `type:value` separated by ` | `, or a JSON list):

```csv
__name,question,__expected,__assert
sunday hours,When are you open on Sunday?,sunday,max-length:300 | not-refusal
wifi,Do you have wifi?,wifi,
```

### Providers

| Type | Settings |
| --- | --- |
| `openai` | `model` (required), `base_url` (default OpenAI), `api_key_env` (default `OPENAI_API_KEY`), `temperature`, `max_tokens`, `top_p`, `seed`, `stop`, `response_format`, `headers`, `extra_body`, `timeout`, `retries` |
| `command` | `command` (list or string), `cwd` (relative to the config), `env`, `timeout`. The program also gets `UJI_PROMPT` and `UJI_SYSTEM` in its environment. |
| `echo` | `reply` (template over `{{ prompt }}`) or `replies` (substring → reply). For trying a config for free. |

Any provider takes `concurrency` to limit its requests in flight. 429 and 5xx responses are retried
with backoff, honouring `Retry-After`.

## Command line

```sh
uji run                               # uji.yaml in this folder
uji run -c evals/support.yaml -p local -k refund   # one provider, tests matching "refund"
uji run --no-cache -v                  # fresh answers, and print every answer
uji run -o results.json --junit junit.xml --html report.html --markdown summary.md
uji compare main.json branch.json      # exit 1 if anything that passed now fails
```

`run` exits 0 when everything passed, 1 when something failed, and 2 on a config error. Answers are
cached in `.uji/cache.db`, keyed by the provider settings and the exact messages, so changing a
prompt or a model setting asks again while changing only assertions doesn't.

## In CI

```yaml
- run: pip install git+https://github.com/ryanputraa/uji
- run: uji run --junit uji.xml --markdown "$GITHUB_STEP_SUMMARY"
  env:
    OPENAI_API_KEY: ${{ secrets.OPENAI_API_KEY }}
```

To gate prompt changes on regressions rather than on a perfect score, keep the main branch's results
as an artifact and run `uji compare main.json pr.json`.

## Examples

- [`examples/order-agent`](examples/order-agent): a small rule-based ordering agent tested through
  the `command` provider, with JSON schema, JSON path, CSV cases and a Python check. It runs offline,
  and this repo's CI runs it.
- [`examples/json-extraction`](examples/json-extraction): two models and two prompts compared on
  extracting invoices to JSON, with an LLM judge.

## Development

```sh
pip install -e ".[dev]"
pytest
```

## License

MIT
