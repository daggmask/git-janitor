# git-janitor

[![CI](https://github.com/daggmask/git-janitor/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/daggmask/git-janitor/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/daggmask/git-janitor)](https://github.com/daggmask/git-janitor/releases/latest)

Find old git worktrees and tell you which ones are safe to delete, and why.

Working ticket by ticket leaves a trail of `repo-FP-314`, `repo-perf` and friends. After a few
months nobody remembers which are merged, which have uncommitted work and which have commits that
never got pushed. Deleting by hand is slow and risky, so the folders pile up and eat disk.
`git janitor` answers one question per folder: is it safe to delete, and if not, why not.

```text
$ git janitor scan C:/Repo
Path       | Branch | Status | Last commit | Reason
-----------+--------+--------+-------------+-----------------------------------------
app        | main   | keep   |           - | main working tree
app-FP-314 | FP-314 | safe   |     40d ago | merged into origin/main
app-FP-843 | FP-843 | keep   |     12d ago | 2 commits not pushed
app-old    | old    | zombie |           - | folder is gone, prune the worktree entry
app-perf   | perf   | keep   |      5d ago | uncommitted changes in 3 files
Dry run. 1 safe to remove, 1 zombies to prune. Add --delete to do it.
```

## Requirements

- Python 3.11 or newer
- git 2.31 or newer on the PATH
- Windows, macOS or Linux

No network access, no accounts, no configuration files. It reads what your local git already knows.

## Install

From the latest [GitHub release](https://github.com/daggmask/git-janitor/releases/latest):

```bash
pipx install https://github.com/daggmask/git-janitor/releases/download/v0.1.1/git_janitor-0.1.1-py3-none-any.whl
```

or with uv:

```bash
uv tool install https://github.com/daggmask/git-janitor/releases/download/v0.1.1/git_janitor-0.1.1-py3-none-any.whl
```

Once it is on PyPI, `pipx install git-janitor` or `uv tool install git-janitor` does the same.

Git picks up any `git-*` executable on the PATH, so it runs as `git janitor`. Check with:

```bash
git janitor --version
```

## Usage

```bash
git janitor scan C:/Repo                                   # dry run, nothing is touched
git janitor scan C:/Repo --target origin/main --target origin/dev
git janitor scan C:/Repo --delete                          # remove what is safe
git janitor scan C:/Repo --delete --force C:/Repo/app-FP-314
git janitor scan C:/Repo --json                            # for scripts
```

Run `git fetch --prune` in your repositories first. Remote branches are compared as your local git
last saw them.

| Option | Default | What it does |
|---|---|---|
| `ROOT` | current folder | Folder to search for repositories |
| `--max-depth` | 3 | How many folder levels below ROOT to search |
| `--target` | `origin/HEAD` | Branch a worktree must be merged into. Repeat for more than one |
| `--idle-days` | 3 | Keep worktrees used within this many days. 0 turns it off |
| `--delete` | off | Remove safe worktrees and prune zombies |
| `--force PATH` | none | Treat one folder as safe even if it is not. Repeat per folder |
| `--json` | off | Print the result as JSON instead of a table |

### Statuses

| Status | Meaning |
|---|---|
| `safe` | Proven merged, nothing uncommitted, nothing unpushed. Removed with `--delete`. |
| `keep` | Not safe to delete. The reason column says why. |
| `zombie` | git still has a worktree entry but the folder is gone. Cleaned with `git worktree prune`. |

### When is a worktree safe?

All of this has to hold:

- no uncommitted changes or untracked files, whatever `status.showUntrackedFiles` says
- no other repository hidden in an ignored folder, such as a clone in `vendor/`
- no stash made on its branch
- every commit exists on a remote
- every change is in a target branch, checked with `git cherry` for merges and rebases and with
  patch-id for squash merges
- not used in the last `--idle-days` days
- not the folder you are standing in
- not locked, and not the main working tree of a repository

The age of the last commit is shown as a hint and is never a reason to delete.

### How deletion works

- Dry run is the default. Nothing is deleted without `--delete`.
- Worktrees are removed with `git worktree remove`, so the main repository stays consistent.
- Right before removal the folder is renamed and renamed back. If a program holds a file open in
  it (this check works on Windows) the folder is skipped instead of being half deleted.
- `--force` takes one folder at a time. It never applies to locked worktrees, the main working
  tree or a folder where git failed.
- The exit code is 1 if any removal failed, 2 if `--force` names a folder the scan did not find.

### JSON output

```json
{
  "worktrees": [
    {
      "path": "C:\\Repo\\app-FP-314",
      "main_worktree": "C:\\Repo\\app",
      "branch": "FP-314",
      "status": "safe",
      "reason": "merged into origin/main",
      "last_commit_at": "2026-10-19T08:12:44+00:00",
      "forced": false
    }
  ],
  "removals": []
}
```

`removals` lists each removed or pruned path with `error: null`, or the reason it failed. It is
empty in a dry run.

## Limitations

- Ignored files (build output, `node_modules`, a local `.env`) do not block removal, and `git
  worktree remove` deletes them with the folder. Keep anything you need outside ignored folders.
- Separate clones are listed but always kept. Only linked worktrees are removed.
- The open-file check before removal only works on Windows. On macOS and Linux `git worktree
  remove` is the only guard.
- Scanned repositories run with `core.fsmonitor`, textconv and signature checks turned off, but
  clean/smudge filters from a repository's own config still run on `git status`. Only scan folders
  you trust.

## Development

```bash
python -m venv .venv
.venv/Scripts/activate        # source .venv/bin/activate on macOS/Linux
pip install -e ".[dev]"
pytest
ruff check . && ruff format --check .
mypy src
python -m build               # sdist and wheel in dist/
```

Integration tests build throwaway repositories in a temp folder. Nothing touches repositories on
your machine.

### Releases

Every push to `main` runs CI (lint, mypy, tests on Windows, macOS and Linux). When CI passes, the
release workflow builds the wheel and sdist and creates a GitHub release `v<version>` if that tag
does not exist yet. To ship a new version, bump `__version__` in `src/git_janitor/__init__.py` and
merge to `main`.

Publishing to PyPI uses trusted publishing, so no token is stored anywhere. It runs only when the
repository variable `PUBLISH_TO_PYPI` is `true` and a `pypi` environment exists.

## License

MIT
