# efficient-claude

A template for running Claude in bulk with fewer input tokens. It ships as the `efficient-claude` Claude Code **skill** (not a plugin).

- **Claude Code only**: it does not work in Cowork or claude.ai.
- **Send a few dozen pages per job, not close to a hundred**, so each prompt stays under 100k tokens, the limit of Haiku 5.5's promotional pricing (reference as of 2026-12-07; the promotion may change or end).

## How it cuts input tokens
Every normal Claude session re-sends a large fixed prefix: tool descriptions, MCP servers, memory files, slash commands, settings. Each `claude -p` call here strips all of it:

| Removed | Flag / env |
|---|---|
| All tools | `--tools ""` |
| Settings, MCP, slash commands, memory | `--setting-sources ""`, `--strict-mcp-config`, `--disable-slash-commands`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` |
| Prompt cache (default; `--cache` keeps it for multi-turn jobs) | `DISABLE_PROMPT_CACHING=1` |

What is left is your system prompt plus one job. The agent answers in a single turn, many jobs in parallel. `python run.py probe` measures the remaining baseline tokens.

## Current settings
- **Model:** `claude-haiku-5-5`, **effort:** `medium` (`DEFAULT_MODEL` / `DEFAULT_EFFORT` in `template/dispatch.py`).
- **Sessions are not saved** (`--no-session-persistence`), to keep disk use down: otherwise every job and retry writes a transcript to `~/.claude/projects/`. Each job's prompt and reply stay in its job folder, but its reasoning is lost and it can't be reopened with `claude --resume`. To debug a job, remove the flag in `command()` and rerun that job.

## What it does
Packs a folder of files (repos, docs, a book, images) into groups, inlines each group's files into one prompt, runs one Haiku session per group and job type (up to 20 at once, `--parallel`), and saves each reply **unchanged, in whatever format your prompt asks for**: index rows, JSON, a translation, summaries. `merge.py` joins the replies in order. Because the agent has no tools, anything beyond "text/images in, text out" needs your own code around it.

PDF or Word files: convert them first, depending on what you need. 1) Extract the text and send that (cheapest; layout is lost). 2) Rasterize each page to an image and send the images (keeps tables, figures and scans; costs more).

Many pages (books, long PDFs): save one file per page (`page-001.txt` or `page-001.png`; files are read in natural order) so `build` spreads them over many jobs, a few dozen pages each: `GROUP_FILES`/`GROUP_BYTES` for text (default 30 files / 100 KB), `IMAGE_GROUP_FILES` for images (default 20). `build` prints the largest estimated prompt and warns about any job over `PROMPT_TOKENS_MAX` (100k); after `g001`, `status` shows the real input tokens. Over the limit: lower those settings, delete `jobs/`, rebuild.

Job size has two modes:
- **Default** (a general setup): `python run.py build` uses `GROUP_FILES`/`GROUP_BYTES`/`IMAGE_GROUP_FILES` from `build_jobs.py`.
- **Your own**: put as much into one job as you want, e.g. `python run.py build --files 80 --bytes 300000 --images 50`; `0` = no limit (`--files 0 --bytes 0 --images 0`: one job per folder for text, one for images). A job closes at whichever limit it hits first. The sizes are saved in `jobs/sizes.json` and reused by a plain `build`; to change them after some replies are accepted, delete `jobs/` first. API limits still apply (image bytes per request, the model's output limit).

## Requirements
- Claude Code CLI on PATH, logged in, version 2.1.335 or newer (`claude --version`).
- Python 3.8+, standard library only.

## Install
Personal (all projects):
```
git clone https://github.com/trungmartian/efficient-claude ~/.claude/skills/efficient-claude
```
One project only: clone into `<project>/.claude/skills/efficient-claude`. Restart Claude Code.

## Set up your task
The prompts ship empty. In your copy of `template/`:

| What | Where |
|---|---|
| Task + exact reply format, glossary (required) | `prompts/system.txt` |
| Job types (optional): each runs on every file group, joined with `system.txt` | `prompts/jobs/<type>.txt` |
| Reply file extension, optional reply check, job size (pages per job) | `OUT_EXT`, `check_reply()`, `GROUP_BYTES`/`GROUP_FILES`/`PART_BYTES`/`IMAGE_GROUP_FILES`, `PROMPT_TOKENS_MAX` in `build_jobs.py` |

Example (translating a book):
```
# prompts/system.txt
Translate the text into Vietnamese. Keep paragraphs and Markdown as they are.
Before each file's translation write one line: ### <id>
```
```
# build_jobs.py
OUT_EXT = ".md"
GROUP_BYTES = PART_BYTES = 15_000   # the reply is as long as the input
```
Several job types over the same files (optional): one file each, any name. Dispatch runs every type on every group, numbers the sessions itself (`summary/g001`, `terms/g001`, …) and `merge` writes `output/<type>.md`:
```
# prompts/jobs/summary.txt
Summarise each file in 3 sentences.
# prompts/jobs/terms.txt
List every proper name with its translation.
```
`build_jobs.py` adds only the file list and file blocks, never an output format, and refuses to run until `system.txt` is set. Check `jobs/g001/prompt.txt` before dispatching.

## Use
Ask Claude, e.g. *"use efficient-claude to index these repos"*. It copies `template/` into `<project>/investigation/`, helps you write the prompts, and follows `SKILL.md`.

Each step is one command in `investigation/`: `python run.py build | probe | g001 | all | merge | status` (`python run.py` lists them).

> **Warning: parallel runs spend tokens per session.** Every session (job type × file group) is a separate `claude -p` call that pays its own system prompt and input, and up to 20 run at once. A bad prompt or setting is paid for once per session, not once in total. Test first: run `probe` and `g001`, check the reply and its cost in `status`, and only then run `all`.

> **Note for new Claude Code users: the sessions do not share what they read with your main session.** Files sent to the jobs are read only inside those `claude -p` sessions; only their replies come back. If you want your main Claude session to read a file too, give it that file separately.

- Model and effort change only after you approve it: `python run.py all --model … --effort …`.
- Windows: if `probe` fails with an npm `claude.cmd`, set `CLAUDE_BIN` to a native `claude.exe`.
- Usage is billed to the logged-in Claude account.

## Citation

If you use or adapt this project, please credit it: *efficient-claude* by trungmartian, https://github.com/trungmartian/efficient-claude. GitHub's "Cite this repository" button gives the same from [CITATION.cff](CITATION.cff).

```bibtex
@software{trungmartian_efficient_claude_2026,
  author = {trungmartian},
  title  = {efficient-claude},
  year   = {2026},
  url    = {https://github.com/trungmartian/efficient-claude}
}
```

## License

[MIT](LICENSE).

## Disclaimer

Experimental, provided "as is" without warranty. Every run spends Claude usage (tokens, credits, subscription limits or API charges) on the account you are logged in with. You choose the models, effort and job sizes, and you alone are responsible for monitoring and paying for that usage, including runs caused by bugs, retries, loops or misconfiguration. Set spending limits before large jobs. The authors and contributors are not liable for any loss or damage, financial or otherwise, arising from use of this project.
