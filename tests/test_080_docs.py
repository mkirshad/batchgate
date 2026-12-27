"""0.8.0: the version, the changelog and the documents.

The README is what a new user needs first; the rest is in docs/: the reference, the results and what 1.0 promises.
PyPI shows the README alone, so it points to the other pages by full address. Every file that names the Chicago
data carries the City's words. The examples make a week of nightly files whose verdicts the README tells.
"""
import re
import subprocess
import sys
from pathlib import Path

import batchgate
from test_060 import run

ROOT = Path(__file__).resolve().parents[1]
CITY = "The City of Chicago makes no claims as to the content, accuracy, timeliness, or completeness"


def test_version_and_changelog():
    assert batchgate.__version__ == "0.8.0"
    assert 'version = "0.8.0"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    log = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert log.index("## 0.8.0") < log.index("## 0.7.0")
    entry = " ".join(log.split("## 0.8.0")[1].split("## 0.7.0")[0].split())
    for word in ("presence", "--skip presence", "absent_values", "drop_value", "--value", "--values", "20240401",
                 "drift_warn", "reached", "resend_hash did not run", "format 5", "can change a verdict",
                 "experimental", "stability"):
        assert word in entry, word
    assert not re.search(r"\b(first|novel|new method)\b", entry, re.I)


def documents():
    return [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "examples" / "README.md"] + sorted((ROOT / "docs").glob("*.md"))


def test_the_documents_are_there_and_the_readme_points_to_them_by_full_address():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for name in ("reference", "results", "stability"):
        assert (ROOT / "docs" / (name + ".md")).is_file(), name
        assert "https://github.com/mkirshad/batchgate/blob/main/docs/%s.md" % name in readme, name
    assert not re.search(r"\]\((?!https?://|#)", readme)           # PyPI shows this file alone: no link by path
    assert len(readme.splitlines()) <= 300


def test_every_document_that_names_the_chicago_data_carries_the_citys_words():
    said = []
    for path in documents():
        text = " ".join(path.read_text(encoding="utf-8").replace("\n> ", " ").split())
        if "Chicago" in text:
            assert CITY in text and "www.cityofchicago.org" in text, path.name
            said.append(path.name)
    assert said == ["README.md", "CHANGELOG.md", "results.md"]


def test_no_document_claims_what_we_never_claim():
    """The README does say that batchgate is not the first tool of its kind and claims no new method: the words
    looked for are the claims themselves."""
    for path in documents():
        text = path.read_text(encoding="utf-8").lower()
        for word in ("first library", "first open", "new method that", "novel", "used by", "our clients",
                     "our customers", "our users", "in production at", "trusted by"):
            assert not re.search(r"\b%s\b" % re.escape(word), text), (path.name, word)      # "refused by" is no claim


def test_the_results_keep_the_numbers_of_the_clean_test_and_say_what_they_are():
    text = " ".join((ROOT / "docs" / "results.md").read_text(encoding="utf-8").split())
    for number in ("2 of 91", "558 of 720", "693 of 1,020", "67.9%", "722 of 1,020", "70.8%", "30 of 30", "68 of 90",
                   "83.3%", "89.9%", "95.8%", "765 (75.0%)", "534 of 696", "660 of 986", "82 of 91"):
        assert number in text, number
    for words in ("measured on 0.7.0", "one data set", "not a clean test", "not a second clean test",
                  "36 of 3,000", "absent_values"):
        assert words in text, words


def test_the_readme_says_what_presence_holds_and_what_it_does_not():
    readme = " ".join((ROOT / "README.md").read_text(encoding="utf-8").split())
    (row,) = [ln for ln in (ROOT / "README.md").read_text(encoding="utf-8").splitlines() if ln.startswith("| `presence`")]
    assert "on since 0.8.0" in row and "20 rows" in row and "a third" in row and "experimental" not in row
    (row,) = [ln for ln in (ROOT / "README.md").read_text(encoding="utf-8").splitlines() if ln.startswith("| `absent_values`")]
    assert "experimental" in row and "clean batches" in row
    assert "a value with few rows a day that sends nothing" in readme           # where it is weak
    assert "--value store=117" in readme and "--values" in readme and "--skip presence" in readme


def test_the_examples_pin_this_version_and_the_week_is_there():
    pin = "mkirshad/batchgate@v%s" % batchgate.__version__
    for name in ("README.md", "examples/README.md", "examples/github-workflow.yml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert pin in text and "@v0.7.0" not in text, name
    assert "make_week.py" in (ROOT / "examples" / "README.md").read_text(encoding="utf-8")
    assert "make_week.py" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_week_of_the_examples_gives_the_verdicts_the_readme_tells(tmp_path, capsys):
    """Seven nightly files: clean, a broken sum, clean, the file of the night before again, a store the table does
    not have, amounts in cents, and a small store that sent nothing. The last one passes: a store with ten rows a
    day is under what presence holds. absent_values, experimental, blocks it."""
    for script in ("make_demo_data.py", "make_week.py"):
        done = subprocess.run([sys.executable, str(ROOT / "examples" / script), str(tmp_path)], capture_output=True,
                              text=True)
        assert done.returncode == 0, done.stderr
    week = sorted((tmp_path / "week").glob("*.csv"))
    assert [p.stem for p in week] == ["2024-03-31"] + ["2024-04-%02d" % d for d in range(1, 7)]
    ref = "stores=%s:store_id" % (tmp_path / "stores.csv")
    fit = ["fit", str(tmp_path / "history.csv"), "--split-by", "invoice_time", "--ref", ref, "-o"]
    rules = str(tmp_path / "rules.json")
    assert run(fit + [rules]) == 0
    capsys.readouterr()
    codes, said = [], []
    for i, p in enumerate(week):
        previous = ["--previous", str(week[i - 1])] if i else []
        codes.append(run(["check", str(p), "-r", rules, "--ref", ref, "--day", p.stem] + previous))
        said.append(capsys.readouterr().out)
    assert codes == [0, 1, 0, 1, 1, 1, 0]
    for night, words in ((1, "total = net + tax + shipping"), (3, "already seen in the previous batch"),
                         (4, "store in stores"), (5, "extreme drift")):
        assert words in said[night], (night, said[night])
    both = str(tmp_path / "both.json")
    assert run(fit + [both, "--add", "absent_values"]) == 0
    capsys.readouterr()
    last = ["check", str(week[-1]), "--ref", ref, "--day", week[-1].stem, "--previous", str(week[-2])]
    assert run(last + ["-r", both]) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "BLOCK: 1 rule(s) clearly broken"
    assert "always-present values absent: 1 of 49 (store=117)" in out and "[absent_values]" in out
    for i in (0, 2):                                                # and the clean nights still pass with it
        previous = ["--previous", str(week[i - 1])] if i else []
        assert run(["check", str(week[i]), "-r", both, "--ref", ref, "--day", week[i].stem] + previous) == 0
    capsys.readouterr()


def test_the_week_script_writes_the_same_files_every_time(tmp_path):
    for folder in ("a", "b"):
        for script in ("make_demo_data.py", "make_week.py"):
            subprocess.run([sys.executable, str(ROOT / "examples" / script), str(tmp_path / folder)], check=True,
                           capture_output=True)
    for p in sorted((tmp_path / "a" / "week").glob("*.csv")):
        assert p.read_bytes() == (tmp_path / "b" / "week" / p.name).read_bytes(), p.name
