"""scripts/commit_state.py against real local git repositories: history merge, reserve add/remove, no resurrection."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def load():
    spec = importlib.util.spec_from_file_location("commit_state", ROOT / "scripts" / "commit_state.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cs = load()


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True).stdout


def entry(day, video, published=True):
    return {"date": day, "published": published, "video_id": video}


def write_history(root, entries):
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "history.json").write_text(json.dumps({"version": 1, "entries": entries}))


def read_history(root):
    return json.loads((root / "data" / "history.json").read_text())["entries"]


@pytest.fixture
def repos(tmp_path):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "-q", str(origin), str(seed))
    git(seed, "config", "user.email", "a@b.c")
    git(seed, "config", "user.name", "seed")
    write_history(seed, {"2027-01-01": entry("2027-01-01", "V1")})
    (seed / "data" / "reserve").mkdir()
    for n in ("a", "b"):
        (seed / "data" / "reserve" / (n + ".json")).write_text('{"n":"%s"}' % n)
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", "origin", "HEAD:main")
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(origin), str(work))
    return origin, seed, work


def push_from_elsewhere(seed, mutate):
    git(seed, "pull", "-q", "origin", "main")
    mutate(seed)
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "other")
    git(seed, "push", "-q", "origin", "HEAD:main")


def save(work):
    return cs.save(work, "origin", "main", attempts=3, pause=0)


def fresh(origin, tmp_path):
    check = tmp_path / "check"
    shutil.rmtree(check, ignore_errors=True)
    git(tmp_path, "clone", "-q", str(origin), str(check))
    return check


def test_unchanged_does_nothing(repos):
    _o, _s, work = repos
    assert save(work) == 0


def test_adds_new_reserve_removes_used_one_and_merges_history(repos, tmp_path):
    origin, seed, work = repos
    write_history(work, {"2027-01-01": entry("2027-01-01", "V1"), "2027-01-02": entry("2027-01-02", "V2")})
    (work / "data" / "reserve" / "a.json").unlink()           # used today
    (work / "data" / "reserve" / "c.json").write_text('{"n":"c"}')  # written today
    assert save(work) == 0
    check = fresh(origin, tmp_path)
    assert sorted(p.name for p in (check / "data" / "reserve").glob("*.json")) == ["b.json", "c.json"]
    assert set(read_history(check)) == {"2027-01-01", "2027-01-02"}


def test_concurrent_change_on_main_is_neither_lost_nor_resurrects_deleted(repos, tmp_path):
    origin, seed, work = repos
    # main moves on while the run is busy: another entry and another reserve file appear
    push_from_elsewhere(seed, lambda r: (write_history(r, {"2027-01-01": entry("2027-01-01", "V1"),
                                                           "2027-01-03": entry("2027-01-03", "V3")}),
                                         (r / "data" / "reserve" / "z.json").write_text('{"n":"z"}')))
    write_history(work, {"2027-01-01": entry("2027-01-01", "V1"), "2027-01-02": entry("2027-01-02", "V2")})
    (work / "data" / "reserve" / "a.json").unlink()
    (work / "data" / "reserve" / "c.json").write_text('{"n":"c"}')
    assert save(work) == 0
    check = fresh(origin, tmp_path)
    assert sorted(p.name for p in (check / "data" / "reserve").glob("*.json")) == ["b.json", "c.json", "z.json"]
    assert set(read_history(check)) == {"2027-01-01", "2027-01-02", "2027-01-03"}


def test_published_day_wins_over_a_failed_record(repos, tmp_path):
    origin, seed, work = repos
    push_from_elsewhere(seed, lambda r: write_history(r, {"2027-01-01": entry("2027-01-01", "V1"),
                                                          "2027-01-02": entry("2027-01-02", "VREAL")}))
    write_history(work, {"2027-01-01": entry("2027-01-01", "V1"),
                         "2027-01-02": {"date": "2027-01-02", "published": False, "failed": True}})
    (work / "data" / "reserve" / "c.json").write_text("{}")
    assert save(work) == 0
    assert read_history(fresh(origin, tmp_path))["2027-01-02"]["video_id"] == "VREAL"


def test_push_failure_is_retried_then_reported(repos, monkeypatch):
    _o, _s, work = repos
    (work / "data" / "reserve" / "c.json").write_text("{}")
    real = cs.git
    pushes = []

    def flaky(root, *args, **kw):
        if args and args[0] == "push":
            pushes.append(1)
            raise RuntimeError("rejected")
        return real(root, *args, **kw)
    monkeypatch.setattr(cs, "git", flaky)
    assert cs.save(work, "origin", "main", attempts=3, pause=0) == 1 and len(pushes) == 3


def test_tmp_leftover_is_never_committed_and_non_json_files_survive(repos, tmp_path):
    origin, seed, work = repos
    push_from_elsewhere(seed, lambda r: (r / "data" / "reserve" / "README.md").write_text("keep me"))
    (work / "data" / "reserve" / "c.json").write_text("{}")
    (work / "data" / "reserve" / ".reserve-abc.tmp").write_text("half")
    git(work, "pull", "-q", "origin", "main")  # the run started from the commit that already has README.md
    assert save(work) == 0
    names = sorted(p.name for p in (fresh(origin, tmp_path) / "data" / "reserve").iterdir())
    assert names == ["README.md", "a.json", "b.json", "c.json"]


def test_merge_keeps_the_larger_failed_runs_of_an_unpublished_day(tmp_path):
    import importlib.util
    spec = importlib.util.spec_from_file_location("merge_history", ROOT / "scripts" / "merge_history.py")
    mh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mh)

    def hist(name, entries):
        path = tmp_path / name
        path.write_text(json.dumps({"version": 1, "entries": entries}))
        return path

    def failed(n):
        return {"date": "2027-01-02", "published": False, "failed": True, **({"failed_runs": n} if n is not None else {})}

    mine, theirs = hist("m.json", {"2027-01-02": failed(1)}), hist("t.json", {"2027-01-02": failed(2)})
    mh.merge_files(mine, theirs)
    assert json.loads(theirs.read_text())["entries"]["2027-01-02"]["failed_runs"] == 2
    mine, theirs = hist("m2.json", {"2027-01-02": failed(3)}), hist("t2.json", {"2027-01-02": failed(None)})
    mh.merge_files(mine, theirs)
    assert json.loads(theirs.read_text())["entries"]["2027-01-02"]["failed_runs"] == 3
    mine, theirs = hist("m3.json", {"2027-01-02": failed(None)}), hist("t3.json", {"2027-01-02": failed(None)})
    mh.merge_files(mine, theirs)
    assert "failed_runs" not in json.loads(theirs.read_text())["entries"]["2027-01-02"]
    mine, theirs = hist("m4.json", {"2027-01-02": failed(5)}), hist("t4.json", {"2027-01-02": entry("2027-01-02", "V")})
    mh.merge_files(mine, theirs)
    assert json.loads(theirs.read_text())["entries"]["2027-01-02"]["published"] is True


@pytest.fixture
def bare_repos(tmp_path):
    """Like `repos`, but main has never had a data/reserve directory (git cannot track an empty one)."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    git(tmp_path, "clone", "-q", str(origin), str(seed))
    git(seed, "config", "user.email", "a@b.c")
    git(seed, "config", "user.name", "seed")
    write_history(seed, {"2027-01-01": entry("2027-01-01", "V1")})
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "seed")
    git(seed, "push", "-q", "origin", "HEAD:main")
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", str(origin), str(work))
    assert not (work / "data" / "reserve").exists()
    return origin, seed, work


def commits(origin):
    return int(git(origin, "rev-list", "--count", "main").strip())


def test_no_reserve_dir_history_alone_is_committed(bare_repos, tmp_path):
    origin, _s, work = bare_repos
    write_history(work, {"2027-01-01": entry("2027-01-01", "V1"), "2027-01-02": entry("2027-01-02", "V2")})
    assert save(work) == 0
    check = fresh(origin, tmp_path)
    assert set(read_history(check)) == {"2027-01-01", "2027-01-02"}
    assert not (check / "data" / "reserve").exists()


def test_empty_reserve_dir_history_alone_is_committed(bare_repos, tmp_path):
    origin, _s, work = bare_repos
    (work / "data" / "reserve").mkdir()
    write_history(work, {"2027-01-01": entry("2027-01-01", "V1"), "2027-01-02": entry("2027-01-02", "V2")})
    assert save(work) == 0
    assert set(read_history(fresh(origin, tmp_path))) == {"2027-01-01", "2027-01-02"}


def test_new_reserve_files_are_committed_when_dir_was_absent(bare_repos, tmp_path):
    origin, _s, work = bare_repos
    (work / "data" / "reserve").mkdir()
    (work / "data" / "reserve" / "n.json").write_text("{}")
    assert save(work) == 0
    assert (fresh(origin, tmp_path) / "data" / "reserve" / "n.json").exists()


def test_deleting_the_whole_reserve_dir_commits_the_deletions(repos, tmp_path):
    origin, _s, work = repos
    shutil.rmtree(work / "data" / "reserve")
    assert save(work) == 0
    check = fresh(origin, tmp_path)
    assert not list((check / "data" / "reserve").glob("*.json")) if (check / "data" / "reserve").exists() else True
    assert git(check, "ls-files", "data/reserve").strip() == ""
    assert (check / "data" / "history.json").exists()


def test_missing_history_and_no_reserve_ends_cleanly_without_empty_commit(bare_repos):
    origin, _s, work = bare_repos
    before = commits(origin)
    (work / "data" / "history.json").unlink()
    assert save(work) == 0
    assert commits(origin) == before


def test_unchanged_history_without_reserve_makes_no_commit(bare_repos):
    origin, _s, work = bare_repos
    before = commits(origin)
    assert save(work) == 0
    assert commits(origin) == before


def test_same_content_rewritten_makes_no_empty_commit(bare_repos):
    origin, _s, work = bare_repos
    before = commits(origin)
    (work / "data" / "reserve").mkdir()
    (work / "data" / "history.json").touch()
    assert save(work) == 0
    assert commits(origin) == before
