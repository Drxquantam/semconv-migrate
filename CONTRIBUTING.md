# Contributing to semconv-migrate

Thanks for helping! This guide covers how to propose a change and the rules every change
must follow. By taking part you agree to our [Code of Conduct](CODE_OF_CONDUCT.md).

## How contributions work

You can't push to this repository directly, and that's normal. Every change, including
maintainers' own, goes through a pull request (PR) that a maintainer reviews and CI must
pass before it merges into `main`.

1. **Open an issue first** for anything bigger than a typo or a small bug fix, so we can
   agree on the approach before you spend time on it. Issues labelled
   [`good first issue`](https://github.com/Drxquantam/semconv-migrate/labels/good%20first%20issue)
   are a good place to start.
2. **Fork** the repository (button at the top right on GitHub) and clone your fork.
3. **Create a branch** from `main`: `git switch -c fix/label-replace-args`.
4. Make your change, with tests (see below).
5. **Push to your fork** and open a PR against `Drxquantam/semconv-migrate:main`.
   Fill in the PR template.
6. A maintainer reviews it. Push more commits to the same branch to address feedback;
   don't open a new PR.

## Development setup

You need Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy
```

All four must pass; CI runs them on Linux, Windows and macOS.

## Rules for changes

These rules keep the tool trustworthy. PRs that break them will be asked to change.

- **Never invent rename data.** Every rename, unit change or Prometheus translation rule
  must come from an official source (an OpenTelemetry semantic-conventions release, a
  migration guide, Prometheus docs or source) and must record that source (URL and, where
  possible, the line). "I think it was renamed" is not a source.
- **No regex-only PromQL rewriting.** Rewrites go through the lexer and are checked against
  the parsed AST. See [docs/decisions/0001-promql-spans.md](docs/decisions/0001-promql-spans.md).
- **Stay offline.** No network calls during `scan` or `fix`, and no telemetry or analytics
  of any kind.
- **No LLM in the decision path.** The optional `explain` command may describe findings; it
  must never change what gets rewritten.
- **Edits must be surgical and idempotent.** Preserve the user's formatting, comments and
  key order, and running `fix` twice must change nothing the second time.
- **Tests first** for the translator, engine and rewriter. Bug fixes need a test that
  fails without the fix.
- **Real-world fixtures** go in `tests/fixtures/` with a note of where they came from and
  its licence. Don't add anything containing secrets or internal hostnames.
- **Typed code.** `mypy --strict` must pass. Public functions get a short docstring; keep
  inline comments minimal.
- **Benchmark numbers** in docs must come from a script in `bench/` that anyone can rerun.

## Commits and PRs

- Keep PRs small and focused: one fix or feature each.
- Write commit messages in the imperative: "Handle label_replace string arguments".
- Line endings are LF (enforced by `.gitattributes`); character offsets in tests depend
  on it.
- Don't bump the version or edit `CHANGELOG` release headings; maintainers do that when
  releasing.

## Adding a new file format or rename set

Formats (for example Loki rules or Datadog monitors) and rename sets plug into registries.
Open an issue describing the format, with a real, anonymised sample file, before starting.

## Reporting security issues

Please don't open a public issue. See [SECURITY.md](SECURITY.md).

## Licence

This project is licensed under [Apache-2.0](LICENSE). By submitting a PR, you agree that
your contribution is licensed under the same terms (section 5 of the licence).
