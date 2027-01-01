# Ranking — signals, weights, scoring math

Detail reference for `skill-find` Phase 2 (Semantic matching). The body of `SKILL.md` keeps only the phase header + 1–2 sentence summary; this file holds the weights and math.

## Signal extraction

Parse `NEED` to extract matching signals:

**Signal A — Task verb (what the user wants to DO):** Identify the primary action: analyze / generate / review / create / compare / evaluate / find / fix / document / monitor / test / extract / validate / scan / write. Match against verbs in each skill's `description` and `name`. **Weight: 30%.**

**Signal B — Domain entities (WHAT the user works with):** Identify key objects: PR / ticket / test case / SKILL.md / code / design / prompt / API / database / report / requirement / component / skill. Match against `description`, `tags`, and `name`. **Weight: 35%.**

**Signal C — Expected output (WHAT the user wants to GET):** Identify output type: score / ranked list / YAML file / document / recommendation / comparison / diff / summary / alerts / dashboard. Match against output descriptions in `description`. **Weight: 20%.**

**Signal D — Trigger phrase match:** Does the skill's `description` contain «Use when…» / «Triggers:…» text that directly matches the phrasing in `NEED`? **Weight: 15%.**

## Compute match score (0–100) per entry

Combine the four weighted signals (30 + 35 + 20 + 15 = 100) into a single score. Scores clamp to 0–100.

The score is a model-assigned ranking heuristic, not a calibrated probability.
Treat equal or close scores as uncertain and explain the evidence for the ranking.

## Match tier classification

- ≥ 75 → **Strong match** — covers the need as-is
- 50–74 → **Partial match** — covers part; may need adaptation
- 25–49 → **Weak match** — tangentially related; inspiration only
- < 25 → **No match** — exclude (unless all entries below 25)

Sort all entries by match score descending. Apply `LIMIT`.

## Tie-break on identical match score

When entries from different sources yield the same numeric match, order them by source priority — `project` > `personal` > `corporate` > `package`. Project-local skills take precedence because they reflect the user's most recent decisions; explicit package discovery does not imply activation or priority over installed sources.

## Next-step recommendation per result

- Any verified receipt with `safety_gate_triggered = true`: `✗ Safety gate — do not recommend use`, regardless of score or match.
- Match ≥ 75% AND exact verified receipt with `direct_use_eligible = true`: `✓ Source quality supports use` → show invocation hint; this is not runtime or authorization proof.
- Match ≥ 75% AND exact verified receipt with quality score < 70: `⚠ Evaluate/improve before use` — quality below threshold.
- Match ≥ 75% AND quality = n/a (unverified receipt): `? Evaluate this exact artifact first` — no direct-use recommendation. Never transfer an evaluation across revisions or origins.
- Match 50–74%: `~ Partial — run skill-compare to adapt for your context`
- Match 25–49%: `○ Weak match — use as reference only when writing a new skill`
