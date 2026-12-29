# Team Context: 007-llm-judge-search-recall

Discovered 2026-12-21 by `team.discover` (before_plan hook). `CDR.md` has no Accepted rows, so this used the fallback scan of `context_modules/` plus `.skills.json`.

## Discovered Team Context

| ID | Module | Type | Descriptor | Relevance |
|----|--------|------|------------|-----------|
| CDR-2026-007 | context_modules/personas/senior_python_developer.md | Persona | Python, data/ML, testing specialist | High |
| CDR-2026-027 | context_modules/rules/testing/python/pytest_patterns.md | Rule | Standards for writing and organizing Python tests with pytest; mock external APIs, not code under test | High |
| CDR-2026-020 | context_modules/rules/security/pre_commit_checklist.md | Rule | No hardcoded secrets; validate input at boundaries; escape user-generated content (XSS) | High |
| — | context_modules/examples/testing/pytest_class_based.md | Example | Class-based pytest suite structure | Medium |
| — | context_modules/rules/style-guides/python/pep8_and_docstrings.md | Rule | Python style and docstrings | Medium |
| — | advanced-evaluation (external skill) | Skill | LLM-as-a-judge: direct scoring, pairwise comparison, rubric generation, bias mitigation | High |
| — | evaluation (external skill) | Skill | Evaluation frameworks for agent systems | Medium |
| — | web-design-guidelines (external skill) | Skill | Review UI code for accessibility and UX | Low |

_Searched the fallback module set (7 personas, ~20 rules, 8 examples) and 14 skills; 8 matches._

## Directives that apply to this plan

- **Testing (CDR-2026-027)**: pytest; mock external dependencies (both model APIs, page fetching), never the code under test; parametrize multiple inputs; class-based grouping for related scenarios. Matches the repo rule that tests use no network.
- **Security (CDR-2026-020)**: no keys in source (both provider keys come from env); validate model answers at the boundary (label set, confidence values, item ids); escape web text in the review page (already done with `textContent` and a strict CSP in `label_web.py`).
- **Persona (CDR-2026-007)**: PEP 8, docstrings, tested code, clear trade-off notes.
- **advanced-evaluation skill**: not installed. Its topics (judge bias, pairwise comparison, rubric) are relevant to prompt design and the two-classifier set-up; install with `/team-skills` if wanted.

### Changes from Previous Discovery

- No previous `team-context.md` for this feature; first discovery at plan time. The before_specify run found no CDR rows and no matching default skills; this run also matched external skills and fallback modules.

### Repeated 2026-12-28 (before_plan hook, review page moved to the run console)

The same modules match, plus CDR-2026-022 (`context_modules/rules/style-guides/file_organization.md`: files of at most 800 lines, functions of at most 100). The team constitution was read again: human review before merge, surface every failure, simplicity first, surgical changes.
