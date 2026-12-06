"""One short command per pipeline step: python run.py <step> [extra args]

  build           build_jobs.py: scan corpus, write jobs/ (then read jobs/g001/prompt.txt);
                  your own job size: --files N --bytes N --images N (0 = no limit)
  probe           dispatch.py --probe: CLI version + baseline input tokens
  g001 [g002 ..]  dispatch only those groups (every job type; --type <name> for one)
  all             dispatch every session not done yet; output also saved to dispatch.out
  merge           merge.py: join accepted replies into output/<type><ext>
  status          groups done per job type, every rejected reply, runs over PROMPT_TOKENS_MAX

Extra args go to dispatch.py, e.g. --parallel 5, --cache (prompt cache on: only for jobs that take
more than one turn), --model/--effort (only with the user's OK).
Stdlib only: any Python 3.8+ works. Each script runs isolated (-I) with cwd = this folder.
"""
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def script(name, *args, tee=None):
    cmd = [sys.executable, "-I", str(HERE / name), *args]
    if tee is None:
        return subprocess.run(cmd, cwd=HERE).returncode
    with subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as p, \
            open(tee, "wb") as out:
        for line in p.stdout:
            sys.stdout.buffer.write(line)
            sys.stdout.flush()
            out.write(line)
            out.flush()
    return p.returncode


def status():
    sys.path.insert(0, str(HERE))
    from build_jobs import job_types
    groups = sorted((HERE / "jobs").glob("g*"))
    for kind in job_types():
        todo = [g.name for g in groups if not (g / kind / "done").exists()]
        print(f"{kind}: {len(groups) - len(todo)}/{len(groups)} groups done"
              + (f"; not done: {' '.join(todo)}" if todo else ""))
    log = HERE / "log.jsonl"
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
            if line.strip()] if log.exists() else []
    bad = [r for r in rows if r.get("why")]
    print(f"{len(rows)} runs logged, ${sum(r.get('cost') or 0 for r in rows):.4f}, {len(bad)} rejected")
    for r in bad:
        print(f"  {r.get('label')}: {r['why']}")
    from build_jobs import PROMPT_TOKENS_MAX
    if rows:
        top = max(rows, key=lambda r: r.get("input") or 0)
        print(f"largest input: {top.get('input') or 0:,} tokens ({top.get('label')}); "
              f"limit PROMPT_TOKENS_MAX = {PROMPT_TOKENS_MAX:,}")
    over = [r for r in rows if (r.get("input") or 0) > PROMPT_TOKENS_MAX]
    if over:
        print(f"WARNING: {len(over)} runs over the limit: make jobs smaller (fewer pages per job)")
        for r in over[:20]:
            print(f"  {r.get('label')}: {r['input']:,} tokens")
    return 0


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    step, rest = argv[0], argv[1:]
    if step == "build":
        return script("build_jobs.py", *rest)
    if step == "probe":
        return script("dispatch.py", "--probe", *rest)
    if step == "all":
        return script("dispatch.py", "--all", *rest, tee=HERE / "dispatch.out")
    if step == "merge":
        return script("merge.py")
    if step == "status":
        return status()
    if step.startswith("g") and step[1:].isdigit():
        return script("dispatch.py", step, *rest)
    print(f"unknown step {step!r}\n{__doc__}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
