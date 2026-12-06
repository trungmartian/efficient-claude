"""Join every accepted reply of each job type, in group order, into output/<type><OUT_EXT>.

    python run.py merge

Replies (jobs/gNNN/<type>/out<OUT_EXT>) are joined unchanged, with a blank line between them
for .txt/.md and a line break otherwise (.jsonl, .csv, ...). jobs/files.csv says which files
each group held. For any other result (one output file per input file, one JSON array, a
table), edit this script.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # -I leaves the script folder off sys.path

from build_jobs import JOBS, OUT_EXT, job_types  # noqa: E402

OUTPUT = Path(__file__).resolve().parent / "output"


def main():
    groups = sorted(JOBS.glob("g*"))
    sep = "\n\n" if OUT_EXT in (".txt", ".md") else "\n"
    OUTPUT.mkdir(exist_ok=True)
    incomplete = 0
    for kind in job_types():
        done = [g / kind for g in groups if (g / kind / "done").exists()]
        replies = [(d / f"out{OUT_EXT}").read_bytes().decode("utf-8").strip("\n") for d in done]
        (OUTPUT / f"{kind}{OUT_EXT}").write_bytes((sep.join(replies) + "\n").encode("utf-8"))
        missing = [g.name for g in groups if not (g / kind / "done").exists()]
        incomplete += bool(missing)
        print(f"{kind}: {len(done)}/{len(groups)} groups joined into output/{kind}{OUT_EXT}"
              + (f"; not done (missing from it): {' '.join(missing)}" if missing else ""))
    return 1 if incomplete else 0


if __name__ == "__main__":
    sys.exit(main())
