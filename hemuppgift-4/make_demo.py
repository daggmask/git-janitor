import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path

DAY = 24 * 60 * 60


def git(cwd: Path, *args: str, days_ago: int = 0) -> None:
    stamp = f"{int(time.time()) - days_ago * DAY} +0000"
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Demo",
        "GIT_AUTHOR_EMAIL": "demo@example.com",
        "GIT_COMMITTER_NAME": "Demo",
        "GIT_COMMITTER_EMAIL": "demo@example.com",
        "GIT_AUTHOR_DATE": stamp,
        "GIT_COMMITTER_DATE": stamp,
    }
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


def commit(repo: Path, name: str, days_ago: int) -> None:
    (repo / name).write_text(f"{name}\n", encoding="utf-8")
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", f"add {name}", days_ago=days_ago)


def add_worktree(app: Path, name: str) -> Path:
    path = app.parent / f"app-{name}"
    git(app, "worktree", "add", "-q", "-b", name, str(path), "origin/main")
    return path


def look_unused_for(worktree: Path, days: int) -> None:
    git_dir = Path(
        subprocess.run(
            ["git", "rev-parse", "--absolute-git-dir"],
            cwd=worktree,
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
    )
    stamp = time.time() - days * DAY
    for name in ("HEAD", "index", "logs/HEAD", "ORIG_HEAD"):
        if (git_dir / name).exists():
            os.utime(git_dir / name, (stamp, stamp))


def make_writable_and_retry(remove: Callable[[str], None], path: str, _: object) -> None:
    os.chmod(path, stat.S_IWRITE)
    remove(path)


def build(root: Path) -> None:
    if root.exists():
        shutil.rmtree(root, onerror=make_writable_and_retry)
    root.mkdir(parents=True)
    remote = root / "remote.git"
    git(root, "init", "-q", "--bare", "-b", "main", str(remote))
    app = root / "app"
    app.mkdir()
    git(app, "init", "-q", "-b", "main")
    git(app, "remote", "add", "origin", str(remote))
    commit(app, "README.md", days_ago=60)
    git(app, "push", "-q", "-u", "origin", "main")
    git(app, "remote", "set-head", "origin", "main")

    squashed = add_worktree(app, "FP-314")
    commit(squashed, "login.txt", days_ago=41)
    commit(squashed, "login-tests.txt", days_ago=40)
    git(squashed, "push", "-q", "-u", "origin", "FP-314")
    git(app, "merge", "-q", "--squash", "FP-314")
    git(app, "commit", "-q", "-m", "Login (#12)", days_ago=39)
    git(app, "push", "-q", "origin", "main")

    unpushed = add_worktree(app, "FP-843")
    commit(unpushed, "report.txt", days_ago=13)
    commit(unpushed, "report-pdf.txt", days_ago=12)

    dirty = add_worktree(app, "perf")
    commit(dirty, "cache.txt", days_ago=5)
    git(dirty, "push", "-q", "-u", "origin", "perf")
    for name in ("a.txt", "b.txt", "c.txt"):
        (dirty / name).write_text("wip\n", encoding="utf-8")

    zombie = add_worktree(app, "old")
    shutil.rmtree(zombie)

    git(app, "fetch", "-q", "origin")
    for worktree in (squashed, unpushed, dirty):
        look_unused_for(worktree, days=10)


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "janitor-demo").resolve()
    build(target)
    print(f"Demo folder ready: {target}")
    print(f"Try: git janitor scan {target}")
