# Team Context: 008-run-console

Discovered 2026-12-27 by `team.discover` (before_specify hook) and repeated the same day by the before_plan hook. `CDR.md` has no Accepted rows, so this used the fallback match over the module index plus `.skills.json`.

## Discovered Team Context

| ID | Module | Type | Descriptor | Relevance |
|----|--------|------|------------|-----------|
| CDR-2026-007 | context_modules/personas/senior_python_developer.md | Persona | Python, data/ML, testing specialist | High |
| CDR-2026-020 | context_modules/rules/security/pre_commit_checklist.md | Rule | Secrets, input validation, XSS, CSRF, error messages | High |
| CDR-2026-021 | context_modules/rules/security/sql_injection_prevention.md | Rule | Parameterized queries in every language | High |
| CDR-2026-027 | context_modules/rules/testing/python/pytest_patterns.md | Rule | Writing and organizing pytest tests | High |
| CDR-2026-011 | context_modules/rules/devops/github_actions.md | Rule | GitHub Actions workflows | Medium |
| CDR-2026-022 | context_modules/rules/style-guides/file_organization.md | Rule | File size and structure (at most 800 lines per file) | Medium |
| rule-rules-style-guides-python-pep8_and_docstrings | context_modules/rules/style-guides/python/pep8_and_docstrings.md | Rule | Python style and docstrings | Medium |
| - | web-design-guidelines (external skill) | Skill | Review UI code for accessibility and UX | Medium |
| - | github-actions (default skill) | Skill | GitHub Actions pipeline patterns | Medium |

_Searched 34 index entries and 14 skills; 9 matches found._

## Directives that apply to this feature

- **Web page (CDR-2026-020)**: stage output is untrusted text, so it is escaped before display. Every state-changing request carries a token. Error messages shown on the page do not leak secrets or stack traces.
- **Input (CDR-2026-020)**: exam ids are checked against the catalog before a command is built.
- **History store (CDR-2026-021)**: parameterized queries only, with a regression test using a hostile value.
- **Tests (CDR-2026-027)**: replace the external process and the clock, never the code under test.
- **CI (CDR-2026-011)**: pinned action versions and least-privilege permissions in the job that replaces the `dagster` job.

### Changes from Previous Discovery

None: the same modules match, and `CDR.md` still has no Accepted rows.
