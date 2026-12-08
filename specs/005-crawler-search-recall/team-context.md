# Team Context — crawler search recall

Discovered by `/team-discover` (before_specify hook) on 2026-12-08 from
`~/team-ai-directives`. `CDR.md` no longer holds an index table: it says the
Accepted/Rejected lifecycle lives in each project's `.adlc/drafts/cdr/`, so this run
used the fallback scan of `context_modules/` (42 files) plus `.skills.json`
(6 default and 8 external skills). IDs come from each module's `cdr_ref` front matter.

Feature context: domain = web discovery of exam question sources (search recall,
browse yield, end-to-end yield); technology = Python 3.13, LangGraph agent, Tavily and
Brave search APIs, HTTP probing, Pydantic contracts, pytest, GitHub Actions CI;
patterns = eval-driven development, recorded dumps replayed offline, injected clients,
deterministic code-side routing with the LLM kept for judgment; actions = search, dump,
label, harvest links, hop one level, batch probes, measure.

## Discovered Team Context

| ID | Module | Type | Descriptor | Relevance |
|----|--------|------|------------|-----------|
| CDR-2026-007 | context_modules/personas/senior_python_developer.md | Persona | Python, data/ML, testing specialist | High |
| CDR-2026-027 | context_modules/rules/testing/python/pytest_patterns.md | Rule | Writing and organizing Python tests with pytest | High |
| — | context_modules/rules/architecture/dependency_injection.md | Rule | Dependency injection for testable, loosely coupled code | High |
| CDR-2026-020 | context_modules/rules/security/pre_commit_checklist.md | Rule | Pre-commit security checklist (secrets, input validation, rate limiting) | High |
| — | context_modules/examples/prompts/mission_brief.md | Example | Mission Brief prompt template | Medium |
| — | context_modules/examples/prompts/risk_based_test.md | Example | Risk-based test prompt | Medium |
| — | context_modules/examples/testing/pytest_class_based.md | Example | Class-based pytest structure | Medium |
| CDR-2026-022 | context_modules/rules/style-guides/file_organization.md | Rule | File organization, sizing, and code structure | Medium |
| — | context_modules/rules/style-guides/python/pep8_and_docstrings.md | Rule | PEP 8 and docstring standards | Medium |
| CDR-2026-011 | context_modules/rules/devops/github_actions.md | Rule | GitHub Actions workflow standards (offline eval in CI) | Medium |
| evaluation | skills (external) | Skill | Build evaluation frameworks for agent systems | High |
| context-engineering-fundamentals | skills (external) | Skill | Context windows and anatomy in agent systems (tool-call budget) | Medium |
| advanced-evaluation | skills (external) | Skill | LLM-as-a-judge, rubrics | Low (labels are human, not LLM) |
| github-actions | skills (default) | Skill | GitHub Actions CI/CD pipeline patterns | Medium |

_Fallback scan: 42 context-module files, 6 default and 8 external skills; 14 matches found._

### Changes from Previous Discovery (spec 003's team-context.md)

- **Changed**: discovery source — CDR index table gone; fallback scan used.
- **Dropped**: CDR-2026-021 SQL injection prevention (no new Postgres writes in this feature).
- **Dropped**: web-design-guidelines, context-degradation, advanced-evaluation lowered to Low.
- **New**: examples/prompts/risk_based_test.md (Medium) — the evals rank fixes by measured loss.

## High-relevance modules (key directives)

- **Senior Python Developer:** PEP 8, robust unit/integration tests, TDD, performance; refs
  pytest patterns, PEP 8, SQL injection rules.
- **pytest patterns:** pytest for all suites; class-based grouping; shared fixtures in
  `conftest.py`; `parametrize` for input sets; mock external dependencies (APIs, network),
  not the code under test; descriptive test names.
- **Dependency injection:** constructor injection; depend on interfaces so implementations
  (live search client vs. recorded dump) can be swapped — this is what lets E1–E3 replay offline.
- **Pre-commit security checklist:** no secrets in source (search API keys via env only);
  validate inputs at boundaries; rate limiting on outbound calls.
- **evaluation skill:** build eval frameworks for agent systems; measure before changing.

### Changes from Previous Discovery (before_plan re-run, 2026-12-08)

The knowledge base is unchanged since the before_specify run the same day. The
clarified spec (FR-008a–e) changes two relevance scores:

- **Changed**: CDR-2026-011 GitHub Actions rule, Low → Medium. E1–E3 replay becomes a CI
  gate, run in the existing `crawler` job.
- **Changed**: github-actions (default skill), Low → Medium, for the same reason.
