"""1.0, the stable version. The code is that of 0.8.0; the version, the mark and the words change.

What 1.0 promises to keep is in docs/stability.md. tests/test_surface.py holds the names; this file holds the rest:
the version in both places, the mark on the package, the entry in the changelog, the tags the examples name, and
the rules file that 1.0.0 wrote, stored with the verdicts it gave. Every later 1.x must load that file and give
those verdicts.
"""
import json
import re
from pathlib import Path

import batchgate
from batchgate import Gate
from test_060 import COMPAT, ask, compat_cases, same_verdict
from test_080 import stored

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_version_is_a_1_x_in_both_places_and_the_package_is_marked_stable():
    assert re.fullmatch(r"1\.\d+\.\d+", batchgate.__version__), batchgate.__version__
    project = read("pyproject.toml")
    assert 'version = "%s"' % batchgate.__version__ in project
    assert "Development Status :: 5 - Production/Stable" in project and "Beta" not in project
    assert 'requires-python = ">=3.10"' in project and '"pandas>=1.5"' in project       # as docs/stability.md says


def test_the_changelog_says_in_words_what_1_0_0_is():
    log = read("CHANGELOG.md")
    assert log.index("## 1.0.0") < log.index("## 0.8.0") < log.index("## 0.7.0")
    entry = " ".join(log.split("## 1.0.0")[1].split("## 0.8.0")[0].split())
    for words in ("The code is that of 0.8.0", "no verdict", "until 2.0", "docs/stability.md", "tests/test_surface.py",
                  "`mkirshad/batchgate@v1`", "Production/Stable", "experimental"):
        assert words in entry, words
    assert not re.search(r"\b(first|novel|new method)\b", entry, re.I)


def test_the_documents_speak_of_1_0_as_the_version_that_is_out():
    stability, readme = " ".join(read("docs/stability.md").split()), " ".join(read("README.md").split())
    assert "batchgate 1.0.0 is the code of 0.8.0" in stability
    assert "1.0 is the stable version" in readme
    for text in (stability, readme):
        assert "last release before 1.0" not in text                # the words of 0.8.0, when 1.0 was still to come
    assert "A rules file written by 0.8.0 or by any 1.x loads in every later 1.x" in stability
    assert "but for the two fixes of 0.8.0 that the changelog names" in stability       # files of 0.3.1 to 0.7.0
    assert "tests/data/compat" in stability


def test_the_action_is_named_by_the_tag_of_this_version_and_by_the_moving_one():
    pin = "mkirshad/batchgate@v%s" % batchgate.__version__
    for name in ("README.md", "examples/README.md", "examples/github-workflow.yml"):
        text = read(name)
        assert pin in text and "@v0." not in text, name
    assert "`@v1` in place of `@v%s` follows the newest 1.x" % batchgate.__version__ in " ".join(read("README.md").split())


# ================================================================ the rules file written by 1.0.0

def test_the_rules_file_of_1_0_0_gives_the_verdicts_1_0_0_gave():
    """The promise of 1.0: this file, written by 1.0.0 (the code of 0.8.0), gives the same verdicts in every 1.x."""
    g = Gate.load(COMPAT / "rules-1.0.0.json")
    want = stored("verdicts-1.0.0.json")
    cs = compat_cases()
    assert sorted(want) == sorted(list(cs) + ["lost_column", "no_day"])
    for name, w in want.items():
        same_verdict(ask(g, name, cs), w, name)


def test_the_rules_file_of_1_0_0_saved_again_is_the_same_file(tmp_path):
    src = COMPAT / "rules-1.0.0.json"
    Gate.load(src).save(tmp_path / "again.json")
    assert json.loads((tmp_path / "again.json").read_text(encoding="utf-8")) == json.loads(src.read_text(encoding="utf-8"))


def test_the_stored_file_holds_what_a_default_fit_of_1_0_holds():
    """Format 5, with presence in it, and no experimental part: the default checks alone are what is promised."""
    d = json.loads((COMPAT / "rules-1.0.0.json").read_text(encoding="utf-8"))
    assert d["format"] == 5 and sorted(d["added"]) == ["completeness_all", "presence", "resend_hash"]
