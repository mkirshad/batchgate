"""Command line.

  batchgate fit  past1.csv past2.csv ... -o rules.json [--ref NAME=table.csv:COLUMN ...]
  batchgate fit  all_history.parquet --split-by DATE_COLUMN -o rules.json
  batchgate check new.csv -r rules.json [--ref NAME=table.csv:COLUMN ...] [--day 2024-04-01]

`check` exits with 1 when the batch should be blocked, 0 when it passes (so it can stop a pipeline step).
"""
import argparse
import sys

import pandas as pd

from .gate import Gate


def read(path):
    p = path.lower()
    if p.endswith(".parquet"):
        return pd.read_parquet(path)
    if p.endswith(".json") or p.endswith(".jsonl"):
        return pd.read_json(path, lines=p.endswith(".jsonl"))
    return pd.read_csv(path, low_memory=False)


def refs_from(args):
    out = {}
    for spec in args.ref or []:
        name, _, rest = spec.partition("=")
        path, _, col = rest.rpartition(":")
        if not (name and path and col):
            sys.exit("--ref must look like NAME=table.csv:COLUMN")
        out[name] = set(read(path)[col].dropna().tolist())
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="batchgate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit", help="learn rules from past batches and freeze them in a file")
    f.add_argument("files", nargs="+")
    f.add_argument("-o", "--out", required=True)
    f.add_argument("--split-by", help="date/time column: one batch per calendar day of it")
    f.add_argument("--ref", action="append", help="reference table NAME=path:COLUMN")
    c = sub.add_parser("check", help="check one new batch against frozen rules")
    c.add_argument("file")
    c.add_argument("-r", "--rules", required=True)
    c.add_argument("--day", help="the batch's day, enables the date-equals-batch-day rules")
    c.add_argument("--ref", action="append", help="reference table NAME=path:COLUMN")
    s = sub.add_parser("show", help="list the rules in a rules file")
    s.add_argument("rules")
    a = ap.parse_args(argv)

    if a.cmd == "fit":
        frames = [read(p) for p in a.files]
        if a.split_by:
            df = pd.concat(frames, ignore_index=True)
            df[a.split_by] = pd.to_datetime(df[a.split_by])
            hist = [(d, g.reset_index(drop=True)) for d, g in df.groupby(df[a.split_by].dt.normalize())]
        else:
            hist = frames
        g = Gate.fit(hist, refs_from(a))
        g.save(a.out)
        print("%d rules learned from %d batches -> %s" % (len(g.rules), len(hist), a.out))
        return 0
    if a.cmd == "show":
        print("\n".join(Gate.load(a.rules).describe()))
        return 0
    g = Gate.load(a.rules)
    v = g.check(read(a.file), pd.Timestamp(a.day) if a.day else None, refs_from(a))
    print(v)
    return 1 if v.block else 0


if __name__ == "__main__":
    sys.exit(main())
