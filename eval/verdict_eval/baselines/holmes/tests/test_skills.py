import pytest
import yaml
from verdict_eval.baselines.holmes.skills import runbooks_to_skills


def _front(path):
    text = path.read_text()
    assert text.startswith("---\n")
    head, body = text[4:].split("\n---\n", 1)
    return yaml.safe_load(head), body


def test_each_markdown_runbook_becomes_a_skill_dir(tmp_path):
    src = tmp_path / "runbooks"
    src.mkdir()
    (src / "OOMKilled pods.md").write_text("# Pod OOMKilled\n\n1. Check limits.\n")
    (src / "netpol.md").write_text("Intro line\n## NetworkPolicy blocks traffic\nsteps\n")
    out = tmp_path / "skills"
    names = runbooks_to_skills(src, out)
    assert names == ["netpol", "oomkilled-pods"]
    meta, body = _front(out / "oomkilled-pods" / "SKILL.md")
    assert meta == {"name": "oomkilled-pods", "description": "Pod OOMKilled"}
    assert body.strip() == "# Pod OOMKilled\n\n1. Check limits."
    meta, _ = _front(out / "netpol" / "SKILL.md")
    assert meta["description"] == "NetworkPolicy blocks traffic"


def test_existing_skill_dirs_are_copied_unchanged(tmp_path):
    src = tmp_path / "runbooks"
    (src / "dns").mkdir(parents=True)
    skill = "---\nname: dns\ndescription: DNS fails\n---\nbody\n"
    (src / "dns" / "SKILL.md").write_text(skill)
    out = tmp_path / "skills"
    assert runbooks_to_skills(src, out) == ["dns"]
    assert (out / "dns" / "SKILL.md").read_text() == skill


def test_description_falls_back_to_file_name_and_quotes_are_safe(tmp_path):
    src = tmp_path / "runbooks"
    src.mkdir()
    (src / "cm.md").write_text("")
    (src / "colon.md").write_text("# Fix: a 'quoted' \"thing\"\n")
    out = tmp_path / "skills"
    runbooks_to_skills(src, out)
    assert _front(out / "cm" / "SKILL.md")[0]["description"] == "cm"
    assert _front(out / "colon" / "SKILL.md")[0]["description"] == "Fix: a 'quoted' \"thing\""


@pytest.mark.parametrize("bad", ["ground_truth", "heldout", ".runs"])
def test_refuses_a_source_that_looks_like_fault_data(tmp_path, bad):
    src = tmp_path / "faults" / bad
    src.mkdir(parents=True)
    (src / "x.md").write_text("# x\n")
    with pytest.raises(ValueError, match="fault data"):
        runbooks_to_skills(src, tmp_path / "skills")


def test_missing_source_gives_no_skills(tmp_path):
    assert runbooks_to_skills(tmp_path / "nope", tmp_path / "skills") == []
    assert not (tmp_path / "skills").exists()


def test_refuses_symlinks_so_nothing_outside_the_corpus_is_copied(tmp_path):
    src = tmp_path / "runbooks"
    (src / "dns").mkdir(parents=True)
    (src / "dns" / "SKILL.md").write_text("---\nname: dns\ndescription: d\n---\n")
    secret = tmp_path / "secret.txt"
    secret.write_text("x")
    (src / "dns" / "notes.md").symlink_to(secret)
    with pytest.raises(ValueError, match="symlink"):
        runbooks_to_skills(src, tmp_path / "skills")


def test_refuses_two_runbooks_with_the_same_skill_name(tmp_path):
    src = tmp_path / "runbooks"
    (src / "oom").mkdir(parents=True)
    (src / "oom" / "SKILL.md").write_text("---\nname: oom\ndescription: d\n---\n")
    (src / "OOM.md").write_text("# OOM\n")
    with pytest.raises(ValueError, match="same skill name"):
        runbooks_to_skills(src, tmp_path / "skills")
