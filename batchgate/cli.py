"""Command line.

  batchgate fit   past1.csv past2.csv ... -o rules.json [--ref NAME=table.csv:COLUMN ...]
  batchgate fit   all_history.parquet --split-by DATE_COLUMN -o rules.json [--skip order] [--numeric qty,units]
                  [--add presence,unit_signature]
  batchgate show  rules.json
  batchgate drop  rules.json 4 7
  batchgate check new.csv -r rules.json [--ref NAME=table.csv:COLUMN ...] [--day 2024-04-01] [--rules-only]
                  [--previous yesterday.csv]

`check` exits with 1 when the batch should be blocked, 0 when it passes (so it can stop a pipeline step).
"""
import argparse
import sys
import warnings

import pandas as pd

from . import added as A
from . import rules as R
from .gate import Gate


def _parse_dates(df):
    """Text columns that plainly hold dates (2024-04-01, 04/01/2024 10:00 ...) become dates."""
    for c in df.columns:
        if not R.is_text(df[c]):
            continue
        s = df[c].dropna().astype(str).head(200)
        if len(s) and (s.str.len() >= 8).all() and s.str.contains(r"\d[-/]\d").all():
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")           # pandas warns when it cannot guess one date format
                conv = pd.to_datetime(df[c], errors="coerce")
            if conv.notna().sum() >= 0.95 * df[c].notna().sum():
                df[c] = conv
    return df


def read(path, dates=True):
    p = path.lower()
    if p.endswith(".parquet"):
        return pd.read_parquet(path)
    if p.endswith(".json") or p.endswith(".jsonl"):
        df = pd.read_json(path, lines=p.endswith(".jsonl"))
    else:
        df = pd.read_csv(path, low_memory=False)
    return _parse_dates(df) if dates else df


def refs_from(args):
    out = {}
    for spec in args.ref or []:
        name, _, rest = spec.partition("=")
        path, _, col = rest.rpartition(":")
        if not (name and path and col):
            sys.exit("--ref must look like NAME=table.csv:COLUMN")
        out[name] = set(read(path, dates=False)[col].dropna().tolist())
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="batchgate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit", help="learn rules from past batches and freeze them in a file")
    f.add_argument("files", nargs="+")
    f.add_argument("-o", "--out", required=True)
    f.add_argument("--split-by", help="date/time column: one batch per calendar day of it")
    f.add_argument("--ref", action="append", help="reference table NAME=path:COLUMN")
    f.add_argument("--skip", default="", help="rule kinds or default checks to leave out, comma separated: "
                   + ", ".join(R.KINDS + A.DEFAULT))
    f.add_argument("--add", default="", help="experimental checks to switch on, comma separated: " + ", ".join(A.EXPERIMENTAL))
    f.add_argument("--numeric", default="", help="whole-number columns to treat as amounts (for sums and order rules)")
    c = sub.add_parser("check", help="check one new batch against frozen rules")
    c.add_argument("file")
    c.add_argument("-r", "--rules", required=True)
    c.add_argument("--day", help="the batch's day, enables the date-equals-batch-day rules")
    c.add_argument("--ref", action="append", help="reference table NAME=path:COLUMN")
    c.add_argument("--rules-only", action="store_true", help="never block on drift alone, only on broken rules")
    c.add_argument("--previous", help="the batch accepted before this one: catches the same file delivered again")
    s = sub.add_parser("show", help="list the rules in a rules file, numbered")
    s.add_argument("rules")
    d = sub.add_parser("drop", help="remove rules from a rules file by their number in `show`")
    d.add_argument("rules")
    d.add_argument("numbers", nargs="+", type=int)
    a = ap.parse_args(argv)

    if a.cmd == "fit":
        frames = [read(p) for p in a.files]
        if a.split_by:
            df = pd.concat(frames, ignore_index=True)
            df[a.split_by] = pd.to_datetime(df[a.split_by])
            hist = [(d, g.reset_index(drop=True)) for d, g in df.groupby(df[a.split_by].dt.normalize())]
        else:
            hist = frames
        g = Gate.fit(hist, refs_from(a), skip=[x for x in a.skip.split(",") if x],
                     kinds={x: "numeric" for x in a.numeric.split(",") if x}, add=[x for x in a.add.split(",") if x])
        g.save(a.out)
        print("%d rules learned from %d batches -> %s" % (len(g.rules), len(hist), a.out))
        return 0
    if a.cmd == "show":
        print("\n".join(Gate.load(a.rules).describe()))
        return 0
    if a.cmd == "drop":
        g = Gate.load(a.rules)
        for text in g.drop(*a.numbers):
            print("dropped:", text)
        g.save(a.rules)
        return 0
    g = Gate.load(a.rules)
    if a.rules_only:
        g.drift_block = None
    v = g.check(read(a.file, dates=False), pd.Timestamp(a.day) if a.day else None, refs_from(a),
                previous=read(a.previous, dates=False) if a.previous else None)
    print(v)
    return 1 if v.block else 0


if __name__ == "__main__":
    sys.exit(main())
