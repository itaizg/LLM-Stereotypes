# Team Context — E0 validator recall

Discovered by `/team-discover` (before_specify hook) on 2026-12-08 from
`~/team-ai-directives`, fallback scan of `context_modules/` plus `.skills.json`.
Feature context: domain = validating exam files (MCQ structure, instruction lexicon,
PDF safety, link harvest); technology = Python 3.13, pytest, offline evals;
patterns = eval-driven changes, measured deltas, synthetic fixtures; actions = diagnose,
fix, measure.

## Discovered Team Context

| ID | Module | Type | Descriptor | Relevance |
|----|--------|------|------------|-----------|
| CDR-2026-007 | context_modules/personas/senior_python_developer.md | Persona | Python, data/ML, testing specialist | High |
| CDR-2026-027 | context_modules/rules/testing/python/pytest_patterns.md | Rule | Writing and organizing Python tests with pytest | High |
| — | context_modules/examples/prompts/risk_based_test.md | Example | Targeted tests against identified risks | Medium |
| — | context_modules/examples/testing/pytest_class_based.md | Example | Class-based pytest structure | Medium |
| — | context_modules/rules/style-guides/python/pep8_and_docstrings.md | Rule | PEP 8 and docstring standards | Medium |
| evaluation | skills (external) | Skill | Build evaluation frameworks for agent systems | High |

_Fallback scan; 6 matches found._

### Changes from Previous Discovery (spec 005's team-context.md)

- **Dropped**: dependency injection, pre-commit security checklist, GitHub Actions,
  context-engineering, advanced-evaluation (no new clients, secrets, CI or LLM judging here).
