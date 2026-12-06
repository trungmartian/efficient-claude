"""Pack the corpus into one job folder per agent. Runs no agent.

    python run.py build                                   # default job sizes (below)
    python run.py build --files 80 --bytes 300000 --images 50   # your own sizes; 0 = no limit

Two modes. Default: GROUP_FILES / GROUP_BYTES / IMAGE_GROUP_FILES below, a general setup.
Your own: --files (text files or pages per job), --bytes (text bytes per job; longer files are
sliced to that size, 0 = whole files) and --images (images per job) pack as much into one job
as you want. The sizes are saved in jobs/sizes.json and reused by a plain rebuild; a different
size while some reply is accepted stops the build (delete jobs/ first). API limits still apply:
image jobs stop at IMAGE_GROUP_BYTES, and the reply must fit the model's output limit.

Every in-scope file under REPOS is packed into groups by size (files over PART_BYTES cut into
slices at blank lines). The prompts are not part of the job. Every prompts/jobs/<type>.txt
is one job type (none: one type, "main"); dispatch.py runs every type on every group, one
session each, with prompts/system.txt + that type's prompt as the system prompt. With no
corpus files there is one empty group, so each type runs once (a plain question).

jobs/files.csv    every file (or slice): path, part, bytes, lines, group, id
jobs/gNNN/        prompt.txt: file list + every file's full text inline; prompt.jsonl instead
                  for an image group (one stream-json user message, each image as base64 right
                  after its label "Image i1:", "Image i2:", ...); ids.json: id -> path.
                  gNNN/<type>/: that type's reply (out<OUT_EXT>, done, kept replies).
                  A group with any accepted reply is kept on rebuild.
"""

import argparse
import base64
import csv
import json
import re
import secrets
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
JOBS = HERE / "jobs"
REPOS = ["owner_repo-a", "owner_repo-b"]  # folders under ROOT to read (repos, books, doc sets)

TEXT = {".py", ".md", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".json", ".jsonl", ".cs", ".gd",
        ".luau", ".lua", ".yml", ".yaml", ".toml", ".txt", ".sh", ".ps1", ".html", ".css",
        ".glsl", ".frag", ".vert", ".osl", ".cfg", ".ini", ".patch", ".svg"}
IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
          ".webp": "image/webp"}  # the formats the API accepts
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", "dist", "build"}
SKIP_NAMES = re.compile(r"(lock\.(json|yaml)|-lock\.json|\.min\.(js|css))$", re.I)
SKIP_PATHS = re.compile(  # out-of-scope paths per repo: mirrored copies, run logs, landing pages
    r"^owner_repo-a/\.cursor/"           # e.g. an exact copy of .claude/
    r"|^owner_repo-b/(logs|site)/", re.I)

# Job size. The reply counts too: a job whose reply is as long as its input (translate,
# rewrite) needs much smaller limits, e.g. GROUP_BYTES = PART_BYTES = 15_000.
GROUP_BYTES = 100_000   # ~28k tokens of file text per agent; whole context stays far under 100k
GROUP_FILES = 30
PART_BYTES = 80_000     # longer files are cut into slices, at a blank line where possible
IMAGE_GROUP_FILES = 20          # over 20 images per request the API applies a stricter per-image size limit
IMAGE_GROUP_BYTES = 10_000_000  # raw image bytes per job (base64 adds a third)
# Prompt size per job. Many pages: one file (text or image) per page, a few dozen pages per job
# (GROUP_FILES / IMAGE_GROUP_FILES), never close to a hundred. Build warns for any job whose
# estimated prompt is over PROMPT_TOKENS_MAX; `run.py status` shows the real input tokens.
PROMPT_TOKENS_MAX = 100_000  # Haiku 5.5 promotional pricing applies under this (as of 2026-12-07; may change)
BYTES_PER_TOKEN = 3     # rough, on the safe side; non-English text takes more tokens per byte
IMAGE_TOKENS = 1_600    # rough tokens per image; correct it from a real g001 run (`run.py status`)

PROMPTS = HERE / "prompts"  # system.txt (required): the shared task and the reply format
JOB_PROMPTS = PROMPTS / "jobs"  # optional: <type>.txt per job type, each run on every group

# Output: any format. Say it in prompts/system.txt. Each reply is saved unchanged as
# jobs/gNNN/<type>/out<OUT_EXT>; merge.py joins each type's, in group order, into output/<type><OUT_EXT>.
OUT_EXT = ".txt"  # e.g. ".md", ".json", ".jsonl", ".csv"


def check_reply(reply, files):
    """Optional: why a reply cannot be accepted, or None. files = this job's
    [{"id", "path", "part"}]. A rejected reply is retried once and kept as reply.<n>.txt;
    edit this and rerun to accept kept replies for free. Examples:
        JSON:          try: json.loads(reply)
                       except ValueError as e: return f"not JSON: {e}"
        every file:    missing = [f["id"] for f in files if f["id"] not in reply]
                       if missing: return f"missing {missing}"
    """
    return None


def in_scope(rel):
    return (Path(rel).suffix.lower() in TEXT | IMAGES.keys() and not SKIP_DIRS & set(rel.split("/"))
            and not SKIP_NAMES.search(rel) and not SKIP_PATHS.search(rel))


def natural(s):
    """Sort key that puts 2.png before 10.png, so numbered files keep their order."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def slices(text):
    """Cut text into slices of about PART_BYTES, each ending at a blank line where one exists,
    so a paragraph is never split. Yields (first line, last line, text)."""
    lines = text.splitlines(keepends=True)
    start, chunk, used, blank = 1, [], 0, 0  # blank: lines in chunk up to its last blank line
    for i, line in enumerate(lines, 1):
        chunk.append(line)
        used += len(line.encode())
        if not line.strip():
            blank = len(chunk)
        if used >= PART_BYTES and i < len(lines):
            cut = blank if blank > 1 else len(chunk)  # no blank line to cut at: cut here
            yield start, start + cut - 1, "".join(chunk[:cut])
            start, chunk = start + cut, chunk[cut:]
            used, blank = sum(len(x.encode()) for x in chunk), 0
    if chunk:
        yield start, start + len(chunk) - 1, "".join(chunk)


def load(p):
    """Items for one file: an image, a text file, or its slices if over PART_BYTES."""
    rel = p.relative_to(ROOT).as_posix()
    if p.suffix.lower() in IMAGES:
        return [{"path": rel, "image": True, "bytes": p.stat().st_size, "lines": "", "part": "", "_file": p}]
    text = p.read_bytes().decode("utf-8", errors="replace")
    parts = list(slices(text)) if len(text.encode()) > PART_BYTES else []
    if len(parts) < 2:
        return [{"path": rel, "bytes": len(text.encode()), "lines": text.count("\n") + 1, "part": "", "_text": text}]
    return [{"path": rel, "bytes": len(body.encode()), "lines": b - a + 1, "part": f"{n}/{len(parts)} lines {a}-{b}",
             "_text": body} for n, (a, b, body) in enumerate(parts, 1)]


def scan():
    items = []
    for repo in REPOS:
        for p in sorted((ROOT / repo).rglob("*"), key=lambda p: natural(p.relative_to(ROOT).as_posix())):
            if p.is_file() and in_scope(p.relative_to(ROOT).as_posix()):
                items += load(p)
    return items


def group(items):
    """Text files in scan order, then images; a group never mixes repos or text with images."""
    groups, cur, size = [], [], 0

    def close():
        nonlocal cur, size
        if cur:
            groups.append(cur)
        cur, size = [], 0

    for image, max_bytes, max_files in ((False, GROUP_BYTES, GROUP_FILES),
                                        (True, IMAGE_GROUP_BYTES, IMAGE_GROUP_FILES)):
        for it in (it for it in items if bool(it.get("image")) == image):
            if cur and (cur[0]["path"].split("/")[0] != it["path"].split("/")[0]
                        or size + it["bytes"] > max_bytes or len(cur) >= max_files):
                close()
            cur.append(it)
            size += it["bytes"]
        close()
    return [{"items": g} for g in groups]


def number(jobs):
    for n, job in enumerate(jobs, 1):
        job["group"] = f"g{n:03d}"
        texts = [it for it in job["items"] if not it.get("image")]
        images = [it for it in job["items"] if it.get("image")]
        for k, it in enumerate(texts, 1):
            it["group"], it["id"] = job["group"], f"F{k:02d}"
        for k, it in enumerate(images, 1):
            it["group"], it["id"] = job["group"], f"i{k}"


def prompt_text(name):
    path = PROMPTS / name
    return path.read_text(encoding="utf-8").strip() if path.exists() else ""


def job_types():
    """One job type per prompts/jobs/<type>.txt (natural order); none: one type, "main"."""
    found = sorted((p.stem for p in JOB_PROMPTS.glob("*.txt")), key=natural) if JOB_PROMPTS.is_dir() else []
    return found or ["main"]


def require_system():
    if not prompt_text("system.txt"):
        raise SystemExit("Set up first: write prompts/system.txt (the task and the reply format).")


def message(job):
    """The job's message, in order: each image after its label "Image i1:", "Image i2:", ...; a note on
    the labels; the text files, each in a <file-{random hex}> block (a file cannot fake the end
    of its own block). Strings are text, dicts are images.
    The label is the only key for an image: Haiku cannot say where an image sits in the message.
    Labels carry no path, so a numbered file name is never mistaken for something the image shows."""
    texts = [it for it in job["items"] if not it.get("image")]
    images = [it for it in job["items"] if it.get("image")]
    parts = []
    for it in images:
        parts += [f"Image {it['id']}:", it]
    if images:
        parts.append(f'Above are {len(images)} images, each right after its label line "Image <id>:" '
                     f"({', '.join(it['id'] for it in images)}). Refer to an image only by its label; the order "
                     "the images arrive in means nothing, and the ids are not numbers shown in the images.")
    if texts:
        fence = secrets.token_hex(4)
        listing = [f"{it['id']} | {it['path']} | {it['bytes']} B" + (f" | part {it['part']}" if it["part"] else "")
                   for it in texts]
        parts.append(f"Below are {len(texts)} files, each in full inside a <file-{fence}> block that gives its id "
                     'and name (path). A block with a "part" is one slice of a longer file.\n\n'
                     "Files (id | name | size):\n" + "\n".join(listing))
        for it in texts:
            attrs = f'id="{it["id"]}" name="{it["path"]}"' + (f' part="{it["part"]}"' if it["part"] else "")
            parts.append(f"<file-{fence} {attrs}>\n{it['_text'].rstrip()}\n</file-{fence}>")
    parts.append("Now reply as your instructions say.")
    return parts


def write_job(job):
    """prompt.txt for text only; prompt.jsonl (one stream-json user message, images as base64) if
    the job has images. ids.json maps each id (F01.., i1..) to its path."""
    folder = JOBS / job["group"]
    if any(folder.glob("*/done")):
        return False
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    parts = message(job)
    if any(isinstance(p, dict) for p in parts):
        content = []
        for p in parts:
            if isinstance(p, dict):
                content.append({"type": "image", "source": {
                    "type": "base64", "media_type": IMAGES[p["_file"].suffix.lower()],
                    "data": base64.b64encode(p["_file"].read_bytes()).decode()}})
            elif content and content[-1]["type"] == "text" and not content[-1]["text"].startswith("Image "):
                content[-1]["text"] += "\n\n" + p
            else:
                content.append({"type": "text", "text": p})
        line = {"type": "user", "message": {"role": "user", "content": content}}
        (folder / "prompt.jsonl").write_text(json.dumps(line, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        (folder / "prompt.txt").write_text("\n\n".join(parts), encoding="utf-8")
    ids = [{"id": it["id"], "path": it["path"], "part": it["part"]} for it in job["items"]]
    (folder / "ids.json").write_text(json.dumps(ids, ensure_ascii=False, indent=1), encoding="utf-8")
    return True


def est_tokens(job):
    """Rough prompt tokens of a job: system prompt + longest type prompt + its files."""
    types = [len(p.read_bytes()) for p in JOB_PROMPTS.glob("*.txt")] if JOB_PROMPTS.is_dir() else []
    prompts = len(prompt_text("system.txt").encode()) + max(types, default=0)
    text = sum(it["bytes"] for it in job["items"] if not it.get("image"))
    images = sum(bool(it.get("image")) for it in job["items"])
    return (prompts + text) // BYTES_PER_TOKEN + images * IMAGE_TOKENS + 1_000  # + fixed CLI overhead


def write_csv(path, fields, rows):
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def set_sizes(argv=None):
    """Job sizes for this build: the flags, else the saved jobs/sizes.json, else the defaults.
    A new size wipes jobs/ when no reply is accepted yet; otherwise it stops the build."""
    global GROUP_FILES, GROUP_BYTES, PART_BYTES, IMAGE_GROUP_FILES
    ap = argparse.ArgumentParser(prog="run.py build", description="Pack the corpus into jobs.")
    ap.add_argument("--files", type=int, help=f"text files/pages per job (default {GROUP_FILES}; 0 = no limit)")
    ap.add_argument("--bytes", type=int, help=f"text bytes per job, also the slice size (default {GROUP_BYTES}; 0 = no limit)")
    ap.add_argument("--images", type=int, help=f"images per job (default {IMAGE_GROUP_FILES}; 0 = no limit)")
    a = ap.parse_args(argv)
    path = JOBS / "sizes.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    defaults = {"files": GROUP_FILES, "bytes": GROUP_BYTES, "part": PART_BYTES, "images": IMAGE_GROUP_FILES}
    before = saved or defaults  # jobs/ from before sizes.json: built with the defaults
    flags = {k: v for k, v in (("files", a.files), ("bytes", a.bytes), ("images", a.images)) if v is not None}
    if any(v < 0 for v in flags.values()):
        raise SystemExit("sizes must be 0 (no limit) or more")
    if flags:
        sizes = {**before, **flags}
        if "bytes" in flags:
            sizes["part"] = flags["bytes"]
    else:
        sizes = before
    if saved and not flags:
        print(f"using saved job sizes from jobs/sizes.json: {saved} (delete jobs/ to go back to the defaults)")
    if before != sizes and JOBS.exists():
        if any(JOBS.glob("g*/*/done")):
            raise SystemExit(f"job sizes changed ({before} -> {sizes}) but some replies are accepted: "
                             "group numbers would point at the wrong files. Delete jobs/ (or merge first), then rebuild.")
        shutil.rmtree(JOBS)
    JOBS.mkdir(exist_ok=True)
    path.write_text(json.dumps(sizes), encoding="utf-8")
    unlimited = float("inf")
    GROUP_FILES, GROUP_BYTES = sizes["files"] or unlimited, sizes["bytes"] or unlimited
    PART_BYTES, IMAGE_GROUP_FILES = sizes["part"] or unlimited, sizes["images"] or unlimited
    return sizes


def main():
    sizes = set_sizes()
    require_system()
    jobs = group(scan()) or [{"items": []}]  # no files: one empty group, each type runs once
    number(jobs)
    JOBS.mkdir(exist_ok=True)
    items = [it for job in jobs for it in job["items"]]
    write_csv(JOBS / "files.csv", ["path", "part", "bytes", "lines", "group", "id"], items)
    made = sum(write_job(job) for job in jobs)
    images = sum(bool(it.get("image")) for it in items)
    text_bytes = sum(it["bytes"] for it in items if not it.get("image"))
    print(f"{len(jobs)} groups: {len(items) - images} text files/slices ({text_bytes/1e6:.1f} MB), {images} images, "
          f"{made} group folders written (groups with accepted replies are kept); "
          f"job types: {', '.join(job_types())}; per job (0 = no limit): {sizes['files']} text files, "
          f"{sizes['bytes']:,} text bytes, {sizes['images']} images")
    est = {job["group"]: est_tokens(job) for job in jobs}
    top = max(est, key=est.get)
    print(f"largest estimated prompt: ~{est[top]:,} tokens ({top}); limit PROMPT_TOKENS_MAX = {PROMPT_TOKENS_MAX:,}")
    over = [g for g in est if est[g] > PROMPT_TOKENS_MAX]
    if over:
        print(f"WARNING: {len(over)} groups estimated over the limit ({' '.join(over[:20])}"
              f"{' ...' if len(over) > 20 else ''}): that is fine if you meant it; else rebuild "
              "with smaller --files / --bytes / --images (delete jobs/ first if replies are accepted)")


if __name__ == "__main__":
    main()
