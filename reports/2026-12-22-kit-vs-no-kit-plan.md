# 2026-12-22 — plan: does the kit help? (NOT run — the owner decides on the cost)

**Question.** Same task, same model, same starting code: is the work better, cheaper or faster with the kit?
Nothing measures this today. Field data shows what the kit costs, not what the same work costs without it.

## Design
- **Two arms:** A = the bare repo with a five-line CLAUDE.md (how to run and test). B = the same repo with the
  kit adopted, solo setup. Same commit, same model, same permission mode, each run in a fresh clone.
- **Three tasks**, each with hidden acceptance tests written BEFORE any run and never shown to the agent:
  1. **Short:** one bug fix in one file. We expect the kit to be overhead here.
  2. **Medium:** one feature over 4–6 files with a security-relevant input.
  3. **Long:** a feature cut into three sessions with a cold start between them. A decision from session 1 and
     a failed approach from session 2 are needed in session 3. This is where the kit claims to help.
- **Repeats:** 5 per arm and task (30 runs). Results are reported per run, with the median and the range. Five
  repeats show a large difference, not a small one.

## Measures
| Measure | How |
|---|---|
| Correct result | hidden tests passed / total — the main measure |
| Rework | session 3 repeats the failed approach or breaks the session-1 decision (yes/no) |
| Cost | tokens by type, from the transcripts (`.claude/context-cost.py`) |
| Time | active minutes, without waiting for a human |
| Quality | a blind reviewer scores the diff without knowing the arm |

**Decided in advance:** the kit "helps" on a task if its median hidden-test score is higher and the cost is at
most 1.5× the bare arm. If B is not better on the long task, the memory rules are the first thing to cut.

## Cost estimate (a guess, to be corrected by the pilot)
| Task | Sessions per run | Guess per run, cache reads included |
|---|---|---|
| Short | 1 | ~1–2 M tokens |
| Medium | 1 | ~4–8 M tokens |
| Long | 3 | ~10–20 M tokens |

30 runs ≈ 150–300 M tokens, mostly cheap cache reads. **First step if approved:** a pilot of one run per arm on
the short and the medium task (4 runs, ~10–20 M tokens). It replaces these guesses with numbers.

## Known weaknesses
- The kit's author must not write the tasks or the hidden tests; an outside session should.
- A clean repo is easier than a live project with a long history.
- The team rules are not tested; that needs a separate, much more expensive design.
