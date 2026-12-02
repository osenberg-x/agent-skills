[中文](README.zh.md) | **English**

# agent-skills

A collection of agent skills in the `SKILL.md` format. Install them into Claude Code, Codex, Cursor, and other tools that load Agent Skills with the [skills CLI](https://github.com/vercel-labs/skills). Each top-level directory is one skill.

| Skill | What it does |
|---|---|
| [`de-jargon`](de-jargon/) | Removes machine-translated jargon from code comments, technical docs, and identifier names |
| [`adversarial-review`](adversarial-review/) | Adversarial review of a diff or a design: three rounds with different lenses, findings with trigger conditions |
| [`lossless-merge`](lossless-merge/) | Branch merge (git / svn): mechanically prove nothing from the source branch was dropped, then review before committing |
| [`guided-implementation`](guided-implementation/) | Teaches the user to build it: design → plan → per-stage guides, without writing their code |

---

## de-jargon

Chinese technical writing has a set of words that look professional and carry no information:

> 门禁、门控、解冻、收窄、切片、收口、落地、闭环、兜底、对齐、沉淀、颗粒度、打通、卡点、
> 水位、心智、抓手、赋能、骨架、锚点、正交、契约、能力位、缺位、落盘、预算、配额、占槽、剪枝、载荷

Most of them are single-word translations of English metaphors — gate, gating, thaw, narrow, slice, converge, land, closed-loop, fallback, align, consolidate, granularity, connect, blocker, watermark, mental model, handle, empower, skeleton, anchor, orthogonal, contract, capability bit, absence, persist to disk, budget, quota.

What they share: each has a stronger everyday meaning in Chinese, so the reader has to work out that it doesn't mean what it appears to say, and the answer is rarely unique.

The damage isn't that they read badly. It's that **one word covers several different mechanisms**. 「做权限门禁校验」 could mean verifying a signature, checking an ACL, or reading a config flag. The reader cannot tell which.

### Three tests, not a gut feeling

1. **Can it point at a code entity?** Can the word be mapped to a specific function, field, state value, protocol field, or config key?
   「权限门禁」 points at nothing → jargon. 「校验客户端签名」 points at `verify_signature()` → fine.
2. **Does its opposite exist?** 「解冻」 (thaw) presupposes a `frozen` state. If the code has no such state machine, the word describes a transition that never happens.
3. **Does deleting it lose information?** If the sentence means the same thing without the word, the word was rhetoric, not information. This test catches the most cases.

### One word, several mechanisms

This is where naive replacements go wrong. Swap in a synonym and you will pick the wrong mechanism.

| Word | May mean |
|---|---|
| 兜底 (fallback) | default value / return-after-catch / failure return after retries / backup data source / placeholder in the UI |
| 门禁 (gate) | authentication / feature flag / input validation / admission policy |
| 对齐 (align) | field names match / value ranges match / behavior matches / docs and code agree |
| 闭环 (closed loop) | end-to-end runs / has a rollback path / has monitoring and alerts / every state transition is handled |

**If you can list two or more readings, the word carries no information.** Split it and write what you actually mean.

### Usage

The scanner uses only the Python standard library:

```bash
# whole tree
python de-jargon/scripts/scan.py .

# only level A (should be rewritten by default)
python de-jargon/scripts/scan.py . --level A

# one family
python de-jargon/scripts/scan.py . --family buzz,gate

# only what changed in this branch
git diff --name-only | python de-jargon/scripts/scan.py --paths-from -
```

The report tells apart three positions: **comments**, **string literals** (`⟨在字符串里⟩`), and **identifiers** (`⟨在代码里⟩`). A word in a comment should be rewritten; the same word in a user-facing string may be intended; in an identifier it is the most expensive to change. These cases should not be handled the same way.

```
扫描 259 个文件 · 命中 41 处   [A 级 41 · B 级 0]

  src/service/ipc/handlers.cpp  (9 处, A9 B0)
     162:6    [A][flow] // 会话收口：发射一条事件并复位聚合
              ↑ 「收口」 结束 / 完成 / 合并到主干
```

Exit code is 1 when any level-A hit is found, so it drops into pre-commit or CI directly. Pass `--no-fail` to disable.

### Handling rules

| Position | Action |
|---|---|
| Code comments | Rewrite |
| Log lines, error messages | Rewrite |
| Identifiers | Rewrite, then search for references and rebuild |
| `.md` docs | Report only — wording in design docs usually records a review decision |
| Quoted text from other people | Flag, do not change |

### What it won't do

- **No conversational rewriting.** The goal is precision, not friendliness. Turning a design doc casual is a different problem.
- **No touching real terms.** Idempotent, timeout, backoff, backpressure, watermark, resume-from-breakpoint, state machine, payload — these have one verifiable definition and are terms, not jargon.
- **No business decisions on your behalf.** Team habits, established translations, and product names (「账号解冻」 is a feature, not jargon) get asked about first.

---

## adversarial-review

The usual failure in review isn't missing a hunk — it's **reading the same judgment three times**. The three rounds answer three different questions from three different kinds of evidence:

| Round | Question | Evidence | Catches |
|---|---|---|---|
| R1 Correctness & completeness | Does it do what it claims? Did everything that should change change? | The code itself, call-site enumeration | Errors, omissions |
| R2 Failure paths | How does it break? | Interleavings, boundaries, failure injection | Deadlocks, crashes, leaks, half-written state |
| R3 Regression & blast radius | What else did it break? | Call graph, commit history, tests, compatibility surface | Previously working behaviour |
| R4 Fix review | Did the fix introduce something new? | Only the delta produced by fixes | The fix itself |

R4 runs only when code changed during the review. Patched code is still unreviewed code.

### Hard gate: no trigger condition, no finding

Every finding must state which input, which interleaving, or which state makes it fail. If you can't write that down, it becomes a question with a verification step attached, and it does not count toward the round's conclusion. That gate is what keeps "this might be a problem" out of the report.

Deadlocks in particular: list every lock-edge the change adds (already holding A → acquires B) and compare it with the established order. **One reversed edge is a deadlock. You don't need to observe it.**

### Severity is consequence × reachability

| Consequence \ Reachability | Normal path | Error / edge path | Theoretical |
|---|---|---|---|
| Crash, deadlock, data corruption, auth bypass | Blocking | Blocking | Should-fix |
| Wrong result, unreliable output | Blocking | Should-fix | Note |
| Wasted resources, maintainability | Should-fix | Note | Note |

The verdict is one of three: ship / ship after fixes / do not ship. Verdict on the first line, findings sorted by severity — a file-by-file walkthrough buries the blocking issue on page two.

### The report must say what it did not look at

Not compiled, not tested, modules never opened, assumptions never verified — all listed. A review's credibility comes from the boundary it admits, not from the confidence of its tone.

### Also included

- **14 review rules**: read deleted lines individually, never mix refactoring with behaviour changes in one diff, review shared-function changes against every caller, keep the diff proportional to the intent, verify tests by reverting the change, label pre-existing defects separately so they don't hold the change hostage.
- **Failure-mode catalogue** (`references/failure-modes.md`): ABBA lock order, re-entry while holding a lock, blocking waits under a lock, Qt's same-thread `emit` running slots synchronously, UAF and `[this]` captures, thread affinity and `QSqlDatabase` across threads, iterator invalidation, cross-module new/delete, exceptions crossing a C boundary, shutdown ordering, partial failure and state consistency. Split by language: **Rust** (`unwrap` on a reachable path, `if let` guards living to the end of the block, guards held across `.await`, release-mode integer wrap, what each `unsafe` block assumes) and **Go** (goroutine leaks, sending on a closed channel, concurrent map writes, `RWMutex` writer preference, loop-variable capture).
- **Getting the diff from any VCS** (`references/vcs-diff.md`): git, svn, and plain directories. The svn part covers reading `M/A/D/R/?/!/C` status codes, `svn diff -c REV` versus `-r A:B`, **unversioned files being invisible to `svn diff`**, property changes (`svn:externals`, `svn:mime-type`, `svn:eol-style`) that quietly alter the build, binaries skipped by the diff, and backing up a patch before `svn revert`.
- **Reviewing a design rather than code**: same three lenses, reframed as which step fails first / which steps are irreversible / what happens to existing data and old clients, plus a requirement to check every claim about the current codebase against the source.
- **Report first, fix later**: read-only by default. Every finding gets a stable id (`R1-3` keeps its id across rounds), stands alone, and carries a location, a trigger condition, a consequence, a suggested fix, and a status (open / fixed / declined / needs-answer). Files change only after the user names which findings to fix; the fix itself then goes through R4.
- **Ask instead of assuming**: facts that aren't in the code, intent the change never stated, and design choices with different costs all go back to the user as questions. An unanswered question caps the verdict below "ship".
- **Rationalization table**: it's a small change, it compiles, tests are green, there's only one lock.

### When not to use it

Copy and formatting changes, generated code and lockfiles, dependency upgrades (read the changelog instead), and requirements that aren't settled yet.

---

## lossless-merge

A merge is not a one-line command. The places where work gets lost are not the conflicts:

- The merge succeeds with zero conflicts, and the two sides' changes are semantically broken once combined
- Conflicts resolved by taking *theirs* wholesale, dropping the other branch's new feature — and the diff shows nothing
- A branch merged twice, bringing back changes that were already reverted
- Someone hand-edited svn's `mergeinfo`, so the next merge silently skips revisions

So the flow is about two things: **knowing what should come in, and proving every bit of it arrived**. The merge stops before commit — `--no-commit` on git, the natural state of a working copy on svn — so auditing, compiling and writing the report all happen before history is written. Once committed, undoing it means rewriting history.

### "Nothing lost" is a criterion, not a feeling

Files are classified by who touched them:

| Class | Definition | Requirement |
|---|---|---|
| **A only the source changed it** | the target never touched it | must equal the source branch **exactly** |
| **B only the target changed it** | the source never touched it | must equal the pre-merge target |
| **C both changed it** | the overlap | human review, and it must be explainable |

Class A is the strongest assertion in the whole flow. The target side is identical to the fork point, so a three-way merge has exactly one valid outcome: the source version. One byte off means something was eaten.

`scripts/merge_audit.py` applies that criterion, stdlib only, git and svn backends:

```bash
python lossless-merge/scripts/merge_audit.py --source feature/x --target develop
python lossless-merge/scripts/merge_audit.py --source feature/x --target develop --format md --out audit.md
```

Exit code 0 all pass, 1 failures, 2 cannot judge. Non-zero means do not commit.

### Two audit timings that are easy to get wrong

| Stage | What assertions compare against |
|---|---|
| Merging, not yet committed | **the index**. HEAD is still the target branch; comparing against HEAD reports every incoming file as a failure |
| Merge already committed | HEAD's tree, with **the merge commit's first parent** as the base |

The second one is the sneaky one. Once the merge is committed, the target branch contains the source, the fork point slides forward to the source head, class A collapses to an empty set — and the report says "pass" after checking nothing. Using `HEAD^1` as the base makes committed merges auditable too.

### What you may decide, and what you must ask

Handled automatically (but recorded in the report for acknowledgement — automation is never silent): identical additions on both sides, whitespace and line endings, union of imports and includes, version numbers, generated files (**regenerate after taking one side**, don't just take one side).

Must ask: both sides editing the same function body, delete-versus-modify, binaries, public headers and interface signatures, schemas and migrations, build scripts and dependency versions, defaults and auth checks, the same symbol or enum value added on both sides.

The real source of loss is the conflict the tool never reports: the same bug fixed twice so both paths now run; colliding enum values swallowed by a `switch` `default`; a config key that exists in three places and only one was updated; a rename on one side and a new caller of the old name on the other. These compile, and the tests often stay green.

### Also included

- **Three references**: `conflicts.md` (decision line, git and svn mechanics with the ours/theirs direction trap, twelve kinds of semantic conflict and how to check each, worked scenarios), `topologies.md` (direction, the four merge directions, the release back-merge chain, why squash breaks re-merge, `mergeinfo` and `--record-only`), `verification.md` (the three lists, build gates, binary comparison, static checks, the paths svn merge silently skips, how to declare what you did not verify).
- **Three absolute prohibitions**: no deleting branches, no creating branches, no deletion commands of any kind. A dirty working tree is not a reason to clean — `git clean` removes work someone hasn't committed. Print the command, let the human run it.
- **Four judgement bans**: judging by "were there conflicts", resolving everything to one side, squash on a branch merge, committing your own report.
- **Rollback table** split by "not committed / committed not pushed / pushed", including the fact that reverting a merge stops the source branch from merging again.
- **Rationalization table**: no conflicts, it compiles, tests are green, I know this branch, push it and fix later.

### When not to use it

Fast-forward-only merges, cherry-picking a single commit, merging generated files and lockfiles, a target branch with substantial uncommitted work, branches whose history was force-pushed or rebased.

---

## guided-implementation

The user writes the code; the agent writes the material, sets the acceptance bar, and grades. Use it when the goal is learning a stack, not when the goal is shipping.

It depends on `brainstorming` and `writing-plans` being installed; if either is missing, it stops at the first gate and tells the user.

Three gates, and each one needs an explicit approval before the next starts:

1. **Design** — invokes `brainstorming`; the spec lands in `docs/superpowers/specs/`.
2. **Plan** — invokes `writing-plans`, then appends a stage table (stage / tasks covered / acceptance entry point / net lines / files). Each stage stays under 400 lines and 8 files and must stand alone.
3. **Guided build** — one document per stage. The user implements it, the agent runs the acceptance list, records the result in `PROGRESS.md`, and only then writes the next document.

Every stage document has eight sections by default (a trivial stage may drop why-this-design and common errors): where this sits in the system, why this design, pre-flight checks, implementation steps (complete files plus why this way), local run, acceptance list, common errors, checkpoints. The acceptance list needs at least two negative cases — otherwise a hollow implementation passes.

Every acceptance runs the code-vs-document comparison, pass or fail; on a pass the differences are still recorded, and a behavioral difference is confirmed with the user and, if intended, added to the acceptance list and document. On failure, attribute first: identical means the document is the bug; a logical difference means the user deviated; an environment problem is fixed as an environment problem. Contract changes (signatures, data structures, error codes, config keys) require re-running the accepted stages that depend on them.

Red lines: never edit the user's code, never implement for them, never accept before they say "done", never write the next document before acceptance finishes.

---

## Install

Install straight from the repository with the [skills CLI](https://github.com/vercel-labs/skills) — no clone needed:

```bash
# See what the repository ships
npx skills add osenberg-x/agent-skills --list

# Install every skill globally, to every agent
npx skills add osenberg-x/agent-skills --all -g

# Install one skill
npx skills add osenberg-x/agent-skills --skill de-jargon -g

# Windows without symlink permission: install copies
npx skills add osenberg-x/agent-skills --all -g --copy
```

Requires Node.js 22.20+. Without `-g`, skills go into the current project and are recorded in `skills-lock.json`; with `-g`, they go into your user directories. Reopen your session after installing; skills are loaded at startup.

```bash
npx skills update -g             # update
npx skills remove -g de-jargon   # remove
npx skills list -g               # list installed
```

## Adding a skill

Create a directory at the repo root with a `SKILL.md` containing YAML frontmatter (`name` and `description` are required). Add `references/` and `scripts/` as needed, then add a row to the table above. Nothing to change on the install side: `npx skills add` discovers directories containing `SKILL.md`.

```
<skill-name>/
├── SKILL.md          # required: frontmatter + main workflow
├── references/       # loaded on demand, keeps the main file small
└── scripts/          # deterministic code, run not read
```

## License

MIT
