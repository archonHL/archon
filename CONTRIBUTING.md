# Help make the judge better

The best thing you can send us is a case the judge gets wrong: a strategy that should fail and passes, one that
should pass and fails, or a doctored record it accepts.

[Open an issue](https://github.com/archonHL/archon/issues/new) with:

1. The command you ran, or a few lines of Python.
2. The smallest file that shows it. Made-up returns are fine.
3. What you expected, and why. A formula or a source helps.

Questions about the rules are welcome there too. For help with your bot or your account, write to
[support@archon.quest](mailto:support@archon.quest). For a security problem, [write to us privately](SECURITY.md).

## Run the tests

With [uv](https://github.com/astral-sh/uv), from a copy of this repository:

```sh
uvx pytest
```

With pip:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -e '.[test]'
pytest
```

They run offline in under a minute. Keep the commands usable with Python's standard library alone.
The optional [numerical replay](docs/calibrate.md) uses NumPy for the same array calculations as the desk.

## How a change gets in

This repository is published from Archon's own source, and each release replaces what's here. So we make the change
there, with a test that would have caught the mistake, and it appears here with the next release. If you've
already written a fix, a pull request is a good way to show it.
