# Contributing

The most useful contribution is a report of output you think is wrong.

## Report a problem

- Wrong or misleading output: use the [wrong output form](https://github.com/0xCydral/xq/issues/new?template=wrong-output.yml). Include the command, the post id or URL and the footer line.
- A crash or a traceback: use the [bug report form](https://github.com/0xCydral/xq/issues/new?template=bug-report.yml).

Check the [troubleshooting section](README.md#troubleshooting-and-faq) first. Upstream 503s and rate limits are common, and the footer's `hint` says what to do.

## Change the code

1. Keep a pull request to one change.
2. Add or update a test in `test_xq.py`. A change to the footer, a status or an exit code needs a test that shows the new line.
3. Run `python test_xq.py` and expect it to pass. It is offline and needs no third-party packages. CI runs the same command on Python 3.9 and 3.12, then runs it again without `rich`.
4. Tests do not use the network. Put recorded upstream responses in `fixtures/`.
5. Use [Conventional Commits](https://www.conventionalcommits.org/), for example `fix: report a syndication 404 as not_found`.

The agent format and the status footer are the contract for tools that parse them. Keep a change to either one backward compatible, or say in the pull request that it is not.

## Set up

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python test_xq.py
```

The layout of the repository is described in the [README](README.md#repository-layout).
