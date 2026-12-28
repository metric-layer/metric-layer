"""Starting a project: `ml demo`, `ml init` where there's no dbt project, and `ml setup`, which is
gone (scaffold.py). `ml init` on a dbt project is in test_init.py; the sample is in test_sample_project.py."""

from __future__ import annotations

import re
import subprocess

import pytest
import yaml

from metric_layer import scaffold
from metric_layer.cli import main, parser


@pytest.fixture
def here(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(scaffold, "TEMPLATE", scaffold.SAMPLE)  # the sample that ships (conftest.py has another)
    for name, value in (("GIT_AUTHOR_NAME", "A"), ("GIT_AUTHOR_EMAIL", "a@example.com"),
                        ("GIT_COMMITTER_NAME", "A"), ("GIT_COMMITTER_EMAIL", "a@example.com")):
        monkeypatch.setenv(name, value)
    return tmp_path


def git(folder, *args) -> str:
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, encoding="utf-8", check=True).stdout.strip()


def test_ml_demo_makes_the_sample(here, capsys):
    assert main(["demo"]) == 0
    assert "Next: cd demo && ml build, then ml dev" in capsys.readouterr().out
    assert yaml.safe_load((here / "demo/ml.yml").read_text(encoding="utf-8"))["title"] == "My Business"
    assert (here / "demo/dashboards/transactions.yml").is_file()
    # a second one needs a name, which is its title too
    assert main(["demo"]) == 1
    assert "demo/ already exists: cd demo && ml build. For another copy, name it: ml demo NAME." in capsys.readouterr().err
    assert main(["demo", "acme-shop", "--git"]) == 0
    assert yaml.safe_load((here / "acme-shop/ml.yml").read_text(encoding="utf-8"))["title"] == "Acme Shop"
    assert git(here / "acme-shop", "log", "--format=%s") == "Start the project" and not git(here / "acme-shop", "status", "--porcelain")


def test_ml_demo_open_makes_builds_and_serves_it_and_the_next_time_only_serves_it(here, monkeypatch, capsys):
    from metric_layer import build, devserver

    builds, served = [], []
    real = build.build
    monkeypatch.setattr(build, "build", lambda project, *args, **kwargs: (builds.append(1), real(project, *args, **kwargs))[1])
    monkeypatch.setattr(devserver, "run", lambda args: served.append((args.projects, args.port, args.open)))
    monkeypatch.setattr(devserver, "in_use", lambda port: port < 4002)  # something else has the first two
    assert main(["demo", "--open"]) == 0
    assert "To see it again later: ml demo --open" in capsys.readouterr().out
    assert main(["demo", "--open"]) == 0
    assert builds == [1] and len(served) == 2
    for projects, port, opens in served:
        assert (here / projects[0]).resolve() == (here / "demo").resolve() and (port, opens) == (4002, True)
    # a folder that is something else is still refused
    (here / "full").mkdir()
    (here / "full/a.txt").write_text("a", encoding="utf-8")
    assert main(["demo", "full", "--open"]) == 1
    assert "full/ already exists. Name another folder" in capsys.readouterr().err and len(served) == 2


def test_ml_setup_names_the_two_commands_that_replaced_it(here, capsys):
    for argv in (["setup"], ["setup", "acme"], ["setup", "acme", "--dbt-cloud"], ["setup", "--empty", "acme"]):
        assert main(argv) == 2
        said = capsys.readouterr().err
        assert "ml demo " in said and "ml init NAME" in said
    assert list(here.iterdir()) == [] and "setup" not in parser().format_help()


def test_a_new_project_builds_as_it_is_and_its_readme_gives_it_a_first_metric(here, monkeypatch, capsys):
    assert main(["init", "my-company"]) == 0
    assert "Next: cd my-company && ml build" in capsys.readouterr().out
    root = here / "my-company"
    assert not list(root.rglob("*.csv")) and not list(root.glob("dashboards/*.yml"))  # none of the sample
    assert not re.search("__[A-Z]+__", "".join(p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()))
    monkeypatch.chdir(root)
    assert main(["build"]) == 0
    assert "0 metrics run, 0 dashboards valid" in capsys.readouterr().out
    # each file the README shows, as it says
    files = re.findall(r"^`([^`]+)`, [^\n]+:\n\n```\w+\n(.*?)^```", (root / "README.md").read_text(encoding="utf-8"), re.M | re.S)
    assert [name for name, _ in files] == ["pipeline/seeds/orders.csv", "pipeline/models/fct_orders.sql",
                                           "pipeline/models/metrics.yml", "dashboards/overview.yml"]
    for name, text in files:
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(text, encoding="utf-8", newline="\n")
    assert main(["build"]) == 0
    assert "1 metric run, 1 dashboard valid" in capsys.readouterr().out
    assert main(["query", "revenue", "--by", "order__channel", "--dates", "all"]) == 0
    assert "155" in capsys.readouterr().out  # Search: 40 + 60 + 55


def test_a_new_project_can_start_in_a_new_repository(here, capsys, monkeypatch):
    git(here, "init", "--quiet")
    (here / "README.md").write_text("# acme\n\nOurs.\n", encoding="utf-8")
    (here / ".gitignore").write_text("*.log", encoding="utf-8")
    (here / "LICENSE").write_text("MIT", encoding="utf-8")
    assert main(["init", "--git"]) == 0
    assert "nothing was committed" in capsys.readouterr().out
    readme = (here / "README.md").read_text(encoding="utf-8")
    assert readme.startswith("# acme\n\nOurs.\n\nA data project made with") and readme.count("\n# ") == 0
    assert (here / ".gitignore").read_text(encoding="utf-8").startswith("*.log\n\n# Made by ml build")
    assert (here / "LICENSE").read_text(encoding="utf-8") == "MIT" and (here / "ml.yml").is_file()


def test_ml_init_never_writes_into_a_folder_that_is_in_use(here, capsys):
    (here / "full").mkdir()
    (here / "full/a.txt").write_text("a", encoding="utf-8")
    main(["init", "made"])
    capsys.readouterr()
    for argv, code, words in (
        (["init", "full"], 1, "There's no dbt_project.yml in full, and it isn't an empty folder."),
        (["init", "made"], 1, "made is an ml project already. Go there (cd made) and run ml build."),
        (["init", "no/where"], 1, "There's no folder no, so no/where can't go in it."),
        (["init"], 1, "To start a new project, name a folder for it: ml init NAME."),
        (["init", "new", "--profile", "p"], 2, "--profile is for a dbt project you already have, and there's none in new."),
        (["init", "made/pipeline", "--git"], 2, "--git is for a new project"),
    ):
        assert main(argv) == code, argv
        assert words in capsys.readouterr().err, argv
    assert [p.name for p in (here / "full").iterdir()] == ["a.txt"] and not (here / "new").exists()


def test_a_project_on_dbt_cloud_starts_with_init_too(here, capsys):
    assert main(["init", "acme", "--dbt-cloud"]) == 0
    assert "cd acme, set DBT_CLOUD_TOKEN, then ml dbt-cloud sync" in capsys.readouterr().out
    assert yaml.safe_load((here / "acme/ml.yml").read_text(encoding="utf-8"))["target"] == "dbtcloud"
