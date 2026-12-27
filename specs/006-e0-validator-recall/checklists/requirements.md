# Specification Quality Checklist: E0 validator recall on real exam papers

**Purpose**: Validate specification completeness and quality before proceeding to planning
**Created**: 2026-12-08
**Feature**: [spec.md](../spec.md)

## Content Quality

- [x] No implementation details (languages, frameworks, APIs)
- [x] Focused on user value and business needs
- [x] Written for non-technical stakeholders
- [x] All mandatory sections completed

## Requirement Completeness

- [x] No [NEEDS CLARIFICATION] markers remain
- [x] Requirements are testable and unambiguous
- [x] Success criteria are measurable
- [x] Success criteria are technology-agnostic (no implementation details)
- [x] All acceptance scenarios are defined
- [x] Edge cases are identified
- [x] Scope is clearly bounded
- [x] Dependencies and assumptions identified

## Feature Readiness

- [x] All functional requirements have clear acceptance criteria
- [x] User scenarios cover primary flows
- [x] Feature meets measurable outcomes defined in Success Criteria
- [x] No implementation details leak into specification

## Notes

- The "stakeholder" here is the maintainer of an eval tool, so the spec uses the
  domain's own terms: the `crawler eval e0` command the user named, E0 reason codes and
  metric names. It names no module, function or library.
- No clarification markers. Defaults taken: measurement corrections are allowed only as
  separate, labelled commits with a recomputed before value (FR-004); active-PDF
  narrowing needs the maintainer's explicit approval (FR-013); the size limit is never
  raised (FR-005, FR-013).
- New guard (FR-007): `--assume-classifier` gives keys and index pages a non-exam page
  type, so their false-pass rate is 0 by construction in that mode. A deterministic
  false-pass count is added before any fix, so a looser lexicon or structure rule cannot
  hide behind it.
- Validation passed on the first iteration.
