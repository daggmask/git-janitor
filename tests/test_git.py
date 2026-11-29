import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from conftest import add_worktree, commit_file, git
from typer.testing import CliRunner

from git_janitor import git as janitor_git
from git_janitor.cli import app
from git_janitor.models import Status, Verdict
from git_janitor.scan import ScanOptions, scan_worktrees

PORCELAIN = """worktree C:/Repo/app
HEAD 1111111111111111111111111111111111111111
branch refs/heads/main

worktree C:/Repo/app-FP-1
HEAD 2222222222222222222222222222222222222222
branch refs/heads/feature/FP-1
locked

worktree C:/Repo/app-detached
HEAD 3333333333333333333333333333333333333333
detached

worktree C:/Repo/app-gone
HEAD 4444444444444444444444444444444444444444
branch refs/heads/old
prunable gitdir file points to non-existent location

"""

IGNORE_RECENT_USE = ScanOptions(idle_days=0)


def verdicts_by_path(root: Path, options: ScanOptions = IGNORE_RECENT_USE) -> dict[Path, Verdict]:
    return {
        verdict.path.resolve(): verdict
        for verdict in scan_worktrees(root, max_depth=2, options=options)
    }


def command_that_leaves_marker(tmp_path: Path) -> tuple[str, Path]:
    marker = tmp_path / "command-ran"
    script = tmp_path / "leave_marker.py"
    script.write_text(f"open({str(marker)!r}, 'w').close()\n", encoding="utf-8")
    return f'"{Path(sys.executable).as_posix()}" "{script.as_posix()}"', marker


def commit_with_signature_block(worktree: Path) -> None:
    tree = git(worktree, "write-tree").strip()
    parent = git(worktree, "rev-parse", "HEAD").strip()
    commit_lines = [
        f"tree {tree}",
        f"parent {parent}",
        "author Test <test@example.com> 1700000000 +0000",
        "committer Test <test@example.com> 1700000000 +0000",
        "gpgsig -----BEGIN PGP SIGNATURE-----",
        " ",
        " abc",
        " -----END PGP SIGNATURE-----",
        "",
        "signed",
        "",
    ]
    commit_file_path = worktree.parent / "signed-commit.txt"
    commit_file_path.write_bytes("\n".join(commit_lines).encode("utf-8"))
    commit = git(worktree, "hash-object", "-t", "commit", "-w", str(commit_file_path)).strip()
    git(worktree, "reset", "-q", "--hard", commit)


def run_scan_command(*args: str) -> str:
    result = CliRunner().invoke(app, ["scan", *args])
    assert result.exit_code == 0, result.output
    return result.output


def test_parse_worktree_list_reads_every_field() -> None:
    main, locked, detached, gone = janitor_git.parse_worktree_list(PORCELAIN)

    assert main.is_main
    assert main.branch == "main"
    assert locked.main_worktree_path == Path("C:/Repo/app")
    assert locked.branch == "feature/FP-1"
    assert locked.is_locked
    assert detached.is_detached
    assert detached.branch is None
    assert gone.is_prunable


def test_git_error_last_line_skips_warnings() -> None:
    error = janitor_git.GitError(["status"], Path("."), 128, "warning: x\nfatal: y\n")

    assert error.last_line == "fatal: y"


def test_git_error_last_line_skips_hints_after_the_error() -> None:
    stderr = (
        "fatal: detected dubious ownership in repository at 'C:/x'\n"
        "To add an exception for this directory, call:\n"
        "\n"
        "\tgit config --global --add safe.directory C:/x\n"
    )
    error = janitor_git.GitError(["status"], Path("."), 128, stderr)

    assert error.last_line == "fatal: detected dubious ownership in repository at 'C:/x'"


def test_parse_ignored_folders_keeps_only_folders() -> None:
    output = "? new.txt\n! local.env\n! vendor/\n! build/out/\n"

    assert janitor_git.parse_ignored_folders(output) == [Path("vendor"), Path("build/out")]


def test_parse_stash_branch_names_handles_both_subject_forms() -> None:
    output = "WIP on main: abc123 msg\nOn feature/x: my stash\nOn (no branch): wip\n"

    assert janitor_git.parse_stash_branch_names(output) == ["main", "feature/x", "(no branch)"]


def test_list_worktrees_includes_linked_worktree(repo: Path) -> None:
    linked = repo.parent / "app-FP-1"
    git(repo, "worktree", "add", "-q", "-b", "feature/FP-1", str(linked))

    entries = janitor_git.list_worktrees(repo)

    assert [worktree.path.resolve() for worktree in entries] == [repo.resolve(), linked.resolve()]
    assert entries[1].main_worktree_path.resolve() == repo.resolve()


def test_changed_file_count_sees_modified_and_untracked(repo: Path) -> None:
    (repo / "README.md").write_text("changed\n", encoding="utf-8")
    (repo / "new.txt").write_text("new\n", encoding="utf-8")

    assert janitor_git.changed_file_count(repo) == 2


def test_last_commit_time_is_none_in_empty_repo(tmp_path: Path) -> None:
    git(tmp_path, "init", "-q")

    assert janitor_git.last_commit_time(tmp_path) is None


def test_origin_default_branch_follows_origin_head(repo_with_remote: Path) -> None:
    assert janitor_git.origin_default_branch(repo_with_remote) == "origin/main"


def test_fresh_worktree_has_nothing_beyond_target(repo_with_remote: Path) -> None:
    fresh = add_worktree(repo_with_remote, "fresh")

    verdict = verdicts_by_path(repo_with_remote.parent)[fresh.resolve()]

    assert verdict.status is Status.SAFE
    assert verdict.reason == "already in origin/main"


def test_regular_merge_is_safe(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "merged")
    commit_file(branch, "a.txt")
    git(branch, "push", "-q", "origin", "merged")
    git(repo_with_remote, "merge", "-q", "--no-ff", "-m", "merge", "merged")
    git(repo_with_remote, "push", "-q", "origin", "main")

    verdict = verdicts_by_path(repo_with_remote.parent)[branch.resolve()]

    assert verdict.status is Status.SAFE
    assert verdict.reason == "already in origin/main"


def test_squash_merge_is_proven_by_patch_id(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "squashed")
    commit_file(branch, "a.txt")
    commit_file(branch, "b.txt")
    git(branch, "push", "-q", "origin", "squashed")
    git(repo_with_remote, "merge", "-q", "--squash", "squashed")
    git(repo_with_remote, "commit", "-q", "-m", "squash")
    git(repo_with_remote, "push", "-q", "origin", "main")

    verdict = verdicts_by_path(repo_with_remote.parent)[branch.resolve()]

    assert verdict.status is Status.SAFE
    assert verdict.reason == "merged into origin/main"


def test_squash_with_extra_changes_is_not_proven(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "squashed")
    commit_file(branch, "a.txt")
    git(branch, "push", "-q", "origin", "squashed")
    git(repo_with_remote, "merge", "-q", "--squash", "squashed")
    (repo_with_remote / "a.txt").write_text("edited during merge\n", encoding="utf-8")
    git(repo_with_remote, "add", "a.txt")
    git(repo_with_remote, "commit", "-q", "-m", "squash with edits")
    git(repo_with_remote, "push", "-q", "origin", "main")

    verdict = verdicts_by_path(repo_with_remote.parent)[branch.resolve()]

    assert verdict.status is Status.KEEP
    assert verdict.reason == "1 commit not in origin/main"


def test_rebased_commits_are_found_by_cherry(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "rebased")
    commit_file(branch, "a.txt")
    git(branch, "push", "-q", "origin", "rebased")
    commit_file(repo_with_remote, "other.txt")
    git(repo_with_remote, "cherry-pick", "rebased")
    git(repo_with_remote, "push", "-q", "origin", "main")

    assert verdicts_by_path(repo_with_remote.parent)[branch.resolve()].status is Status.SAFE


def test_pushed_but_unmerged_is_kept(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "open-pr")
    commit_file(branch, "a.txt")
    git(branch, "push", "-q", "origin", "open-pr")

    verdict = verdicts_by_path(repo_with_remote.parent)[branch.resolve()]

    assert verdict.status is Status.KEEP
    assert verdict.reason == "1 commit not in origin/main"


def test_unpushed_commit_is_kept(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "local")
    commit_file(branch, "a.txt")

    assert (
        verdicts_by_path(repo_with_remote.parent)[branch.resolve()].reason == "1 commit not pushed"
    )


def test_stash_on_branch_is_kept(repo_with_remote: Path) -> None:
    branch = add_worktree(repo_with_remote, "stashed")
    (branch / "README.md").write_text("wip\n", encoding="utf-8")
    git(branch, "stash", "-q")

    verdict = verdicts_by_path(repo_with_remote.parent)[branch.resolve()]

    assert verdict.reason == "1 stash on this branch"


def test_recently_used_worktree_is_kept_by_default(repo_with_remote: Path) -> None:
    fresh = add_worktree(repo_with_remote, "fresh")

    verdict = verdicts_by_path(repo_with_remote.parent, ScanOptions())[fresh.resolve()]

    assert verdict.status is Status.KEEP
    assert verdict.reason == "used today, may still be in use"


def test_extra_target_can_prove_merge(repo_with_remote: Path) -> None:
    git(repo_with_remote, "push", "-q", "origin", "main:dev")
    branch = add_worktree(repo_with_remote, "into-dev")
    commit_file(branch, "a.txt")
    git(branch, "push", "-q", "origin", "into-dev:dev", "into-dev")
    git(repo_with_remote, "fetch", "-q", "origin")

    options = ScanOptions(target_branches=("origin/main", "origin/dev"), idle_days=0)
    verdict = verdicts_by_path(repo_with_remote.parent, options)[branch.resolve()]

    assert verdict.reason == "already in origin/dev"


def test_scan_keeps_worktree_list_order(repo_with_remote: Path) -> None:
    worktree_names = [f"app-{number}" for number in range(6)]
    worktree_paths = [add_worktree(repo_with_remote, name).resolve() for name in worktree_names]

    scanned_paths = [
        verdict.path.resolve()
        for verdict in scan_worktrees(
            repo_with_remote.parent, max_depth=1, options=IGNORE_RECENT_USE
        )
    ]

    assert scanned_paths == [repo_with_remote.resolve(), *worktree_paths]


def test_scan_finds_repositories_nested_in_a_repository(tmp_path: Path) -> None:
    outer = tmp_path / "Repo"
    inner = outer / "app"
    inner.mkdir(parents=True)
    git(outer, "init", "-q", "-b", "main")
    git(inner, "init", "-q", "-b", "main")
    commit_file(inner, "README.md")

    assert set(verdicts_by_path(outer)) == {outer.resolve(), inner.resolve()}


def test_broken_folder_does_not_stop_the_scan(repo_with_remote: Path) -> None:
    fresh = add_worktree(repo_with_remote, "fresh")
    orphan = repo_with_remote.parent / "orphan"
    orphan.mkdir()
    (orphan / ".git").write_text("gitdir: ../moved-away/.git\n", encoding="utf-8")

    verdicts = verdicts_by_path(repo_with_remote.parent)

    assert verdicts[fresh.resolve()].status is Status.SAFE
    assert verdicts[orphan.resolve()].status is Status.KEEP
    assert verdicts[orphan.resolve()].reason.startswith("git failed: ")


def test_scan_does_not_run_fsmonitor_from_scanned_repo(
    repo_with_remote: Path, tmp_path: Path
) -> None:
    add_worktree(repo_with_remote, "fresh")
    command, marker = command_that_leaves_marker(tmp_path)
    git(repo_with_remote, "config", "core.fsmonitor", command)

    verdicts_by_path(repo_with_remote.parent)

    assert not marker.exists()


def test_scan_does_not_run_textconv_from_scanned_repo(
    repo_with_remote: Path, tmp_path: Path
) -> None:
    branch = add_worktree(repo_with_remote, "open-pr")
    commit_file(branch, ".gitattributes", "*.txt diff=marker\n")
    commit_file(branch, "a.txt")
    git(branch, "push", "-q", "origin", "open-pr")
    command, marker = command_that_leaves_marker(tmp_path)
    git(repo_with_remote, "config", "diff.marker.textconv", command)

    verdict = verdicts_by_path(repo_with_remote.parent)[branch.resolve()]

    assert verdict.reason == "2 commits not in origin/main"
    assert not marker.exists()


def test_scan_does_not_run_gpg_from_scanned_repo(repo_with_remote: Path, tmp_path: Path) -> None:
    signed = add_worktree(repo_with_remote, "signed")
    commit_with_signature_block(signed)
    marker = tmp_path / "gpg-ran"
    fake_gpg = tmp_path / "fake-gpg.sh"
    fake_gpg.write_bytes(f"#!/bin/sh\ntouch '{marker.as_posix()}'\nexit 1\n".encode())
    fake_gpg.chmod(0o755)
    git(repo_with_remote, "config", "log.showSignature", "true")
    git(repo_with_remote, "config", "gpg.program", fake_gpg.as_posix())

    verdicts_by_path(repo_with_remote.parent)

    assert not marker.exists()


def test_missing_git_gives_keep_rows_not_a_crash(
    repo_with_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_worktree(repo_with_remote, "fresh")
    monkeypatch.setenv("PATH", "")

    verdicts = verdicts_by_path(repo_with_remote.parent)

    assert verdicts
    assert all(verdict.status is Status.KEEP for verdict in verdicts.values())
    assert all(verdict.reason.startswith("git failed: ") for verdict in verdicts.values())


def test_delete_leaves_locked_worktree_with_missing_folder(repo_with_remote: Path) -> None:
    unplugged = add_worktree(repo_with_remote, "unplugged")
    git(repo_with_remote, "worktree", "lock", str(unplugged))
    shutil.rmtree(unplugged)

    output = run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--delete")

    assert "removed" not in output
    assert "worktree is locked" in output
    assert len(janitor_git.list_worktrees(repo_with_remote)) == 2


def test_dry_run_changes_nothing(repo_with_remote: Path) -> None:
    fresh = add_worktree(repo_with_remote, "fresh")
    gone = add_worktree(repo_with_remote, "gone")
    shutil.rmtree(gone)
    worktrees_before = git(repo_with_remote, "worktree", "list", "--porcelain")

    output = run_scan_command(str(repo_with_remote.parent), "--idle-days", "0")

    assert "Dry run. 1 safe to remove, 1 zombies to prune" in output
    assert fresh.exists()
    assert git(repo_with_remote, "worktree", "list", "--porcelain") == worktrees_before


def test_delete_removes_only_safe_and_prunes_zombies(repo_with_remote: Path) -> None:
    (repo_with_remote / ".gitignore").write_text("bin/\n", encoding="utf-8")
    git(repo_with_remote, "add", ".gitignore")
    git(repo_with_remote, "commit", "-q", "-m", "ignore bin")
    git(repo_with_remote, "push", "-q", "origin", "main")
    safe = add_worktree(repo_with_remote, "safe")
    (safe / "bin").mkdir()
    (safe / "bin" / "app.dll").write_text("build output\n", encoding="utf-8")
    dirty = add_worktree(repo_with_remote, "dirty")
    (dirty / "notes.txt").write_text("keep me\n", encoding="utf-8")
    gone = add_worktree(repo_with_remote, "gone")
    shutil.rmtree(gone)

    output = run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--delete")

    assert "removed" in output
    assert not safe.exists()
    assert (dirty / "notes.txt").exists()
    assert repo_with_remote.exists()
    remaining_worktrees = [
        worktree.path.resolve() for worktree in janitor_git.list_worktrees(repo_with_remote)
    ]
    assert remaining_worktrees == [repo_with_remote.resolve(), dirty.resolve()]


def test_delete_runs_many_removals(repo_with_remote: Path) -> None:
    worktrees = [add_worktree(repo_with_remote, f"done-{number}") for number in range(8)]

    run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--delete")

    assert not any(path.exists() for path in worktrees)
    assert len(janitor_git.list_worktrees(repo_with_remote)) == 1


def test_force_is_per_folder(repo_with_remote: Path) -> None:
    first = add_worktree(repo_with_remote, "first")
    second = add_worktree(repo_with_remote, "second")
    for path in (first, second):
        (path / "scratch.txt").write_text("wip\n", encoding="utf-8")

    run_scan_command(
        str(repo_with_remote.parent), "--idle-days", "0", "--delete", "--force", str(first)
    )

    assert not first.exists()
    assert (second / "scratch.txt").exists()


def test_force_with_unknown_folder_fails(repo_with_remote: Path, tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app, ["scan", str(repo_with_remote.parent), "--force", str(tmp_path / "x")]
    )

    assert result.exit_code == 2


def test_delete_skips_worktree_holding_current_directory(
    repo_with_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current_worktree = add_worktree(repo_with_remote, "here")
    monkeypatch.chdir(current_worktree)

    output = run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--delete")

    assert current_worktree.exists()
    assert "you are standing in it" in output


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows refuses to rename open folders")
def test_delete_skips_worktree_with_open_file(repo_with_remote: Path) -> None:
    worktree_in_use = add_worktree(repo_with_remote, "busy")

    with (worktree_in_use / "README.md").open(encoding="utf-8"):
        result = CliRunner().invoke(
            app, ["scan", str(repo_with_remote.parent), "--idle-days", "0", "--delete"]
        )

    assert result.exit_code == 1
    assert "in use by another program, skipped" in result.output
    assert (worktree_in_use / "README.md").exists()


def test_delete_reports_folder_that_could_not_be_renamed_back(
    repo_with_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = add_worktree(repo_with_remote, "stuck")
    fine = add_worktree(repo_with_remote, "fine")
    real_rename = Path.rename

    def rename_that_fails_moving_stuck_back(self: Path, target: Path) -> Path:
        if self.name.startswith("stuck.janitor-"):
            raise PermissionError("held open")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename_that_fails_moving_stuck_back)

    result = CliRunner().invoke(
        app, ["scan", str(repo_with_remote.parent), "--idle-days", "0", "--delete"]
    )

    assert result.exit_code == 1
    assert "could not move it back" in result.output
    assert not fine.exists()
    assert not stuck.exists()


def test_piped_output_keeps_swedish_letters(tmp_path: Path) -> None:
    autumn = tmp_path / "höst"
    autumn.mkdir()
    git(autumn, "init", "-q", "-b", "main")
    commit_file(autumn, "README.md")
    env_without_utf8_override = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONIOENCODING", "PYTHONUTF8")
    }

    result = subprocess.run(
        [sys.executable, "-c", "from git_janitor.cli import app; app()", "scan", str(tmp_path)],
        capture_output=True,
        env=env_without_utf8_override,
        check=True,
    )

    assert "höst".encode() in result.stdout


def test_cli_scan_empty_folder(tmp_path: Path) -> None:
    empty = tmp_path / "nothing"
    empty.mkdir()

    assert "No git repositories found" in run_scan_command(str(empty))


def test_target_that_does_not_exist_is_named_in_reason(repo_with_remote: Path) -> None:
    worktree = add_worktree(repo_with_remote, "fresh")

    options = ScanOptions(target_branches=("origin/dev",), idle_days=0)
    verdict = verdicts_by_path(repo_with_remote.parent, options)[worktree.resolve()]

    assert verdict.status is Status.KEEP
    assert verdict.reason == "target not found here: origin/dev"


def test_json_output_lists_every_worktree(repo_with_remote: Path) -> None:
    worktree = add_worktree(repo_with_remote, "fresh")

    output = run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--json")

    result = json.loads(output)
    by_branch = {row["branch"]: row for row in result["worktrees"]}
    assert by_branch["fresh"]["status"] == "safe"
    assert Path(by_branch["fresh"]["path"]).resolve() == worktree.resolve()
    assert by_branch["main"]["reason"] == "main working tree"
    assert result["removals"] == []


def test_json_with_delete_reports_removals(repo_with_remote: Path) -> None:
    worktree = add_worktree(repo_with_remote, "fresh")

    output = run_scan_command(
        str(repo_with_remote.parent), "--idle-days", "0", "--delete", "--json"
    )

    removals = json.loads(output)["removals"]
    assert [Path(removal["path"]).resolve() for removal in removals] == [worktree.resolve()]
    assert removals[0]["error"] is None
    assert not worktree.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="test folder name needs brackets")
def test_folder_name_with_brackets_is_printed_as_is(repo_with_remote: Path) -> None:
    git(repo_with_remote, "worktree", "add", "-q", "-b", "odd", "../app[red]", "origin/main")

    output = run_scan_command(str(repo_with_remote.parent), "--idle-days", "0")

    assert "app[red]" in output


def test_unreadable_git_entry_does_not_stop_the_scan(
    repo_with_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked_away = repo_with_remote.parent / "locked-away"
    locked_away.mkdir()
    real_exists = Path.exists

    def exists_denied_in_locked_away(self: Path, *args: Any, **kwargs: Any) -> bool:
        if self.parent.name == "locked-away":
            raise PermissionError("access denied")
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists_denied_in_locked_away)

    verdicts = verdicts_by_path(repo_with_remote.parent)

    assert repo_with_remote.resolve() in verdicts


def test_untracked_files_count_even_when_config_hides_them(repo_with_remote: Path) -> None:
    worktree = add_worktree(repo_with_remote, "hidden")
    git(repo_with_remote, "config", "status.showUntrackedFiles", "no")
    (worktree / "notes.txt").write_text("only copy\n", encoding="utf-8")

    verdict = verdicts_by_path(repo_with_remote.parent)[worktree.resolve()]
    run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--delete")

    assert verdict.reason == "uncommitted changes in 1 file"
    assert (worktree / "notes.txt").exists()


def test_ignored_repository_inside_worktree_keeps_it(repo_with_remote: Path) -> None:
    worktree = add_worktree(repo_with_remote, "vendored")
    (worktree / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    git(worktree, "add", ".gitignore")
    git(worktree, "commit", "-q", "-m", "ignore vendor")
    git(worktree, "push", "-q", "origin", "vendored:main")
    git(repo_with_remote, "fetch", "-q", "origin")
    nested = worktree / "vendor" / "lib"
    nested.mkdir(parents=True)
    git(nested, "init", "-q", "-b", "main")
    commit_file(nested, "unpushed.txt")

    verdict = verdicts_by_path(repo_with_remote.parent)[worktree.resolve()]
    run_scan_command(str(repo_with_remote.parent), "--idle-days", "0", "--delete")

    assert verdict.reason == "ignored repository inside: vendor/lib"
    assert (nested / "unpushed.txt").exists()


def test_ignored_build_output_does_not_keep_it(repo_with_remote: Path) -> None:
    worktree = add_worktree(repo_with_remote, "built")
    (worktree / ".gitignore").write_text("out/\n", encoding="utf-8")
    git(worktree, "add", ".gitignore")
    git(worktree, "commit", "-q", "-m", "ignore out")
    git(worktree, "push", "-q", "origin", "built:main")
    git(repo_with_remote, "fetch", "-q", "origin")
    (worktree / "out").mkdir()
    (worktree / "out" / "app.dll").write_text("binary\n", encoding="utf-8")

    verdict = verdicts_by_path(repo_with_remote.parent)[worktree.resolve()]

    assert verdict.status is Status.SAFE


def test_git_dir_from_caller_does_not_redirect_the_scan(
    repo_with_remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worktree = add_worktree(repo_with_remote, "dirty")
    (worktree / "wip.txt").write_text("wip\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(repo_with_remote / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo_with_remote))

    verdict = verdicts_by_path(repo_with_remote.parent)[worktree.resolve()]

    assert verdict.reason == "uncommitted changes in 1 file"


def test_missing_git_stops_the_cli_with_a_clear_message(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "")

    result = CliRunner().invoke(app, ["scan", str(tmp_path)])

    assert result.exit_code == 2
    assert "git not found on PATH" in result.output
