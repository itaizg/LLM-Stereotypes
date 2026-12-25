# Specification Quality Checklist: Crawler Search Recall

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

- Validated in one pass on 2026-12-08.
- The "user" is the maintainer of a developer tool, so terms such as CI, trace, run
  summary and replay are the domain's own words, as in spec 003. No language, framework
  or library is named in the requirements or success criteria.
- Names that a planner needs are kept in Assumptions only: the providers (Tavily, Brave),
  the recordings folder (`crawler/evals/dumps/`), and the run configuration files.
- No clarification markers. Every open point had a reasonable default, recorded in
  Assumptions: who labels hits, the per-page harvest cap (since removed: no per-page limit), and
  the "mostly relevant" threshold for a second results page (since dropped: page 2 is
  measured by E1, not built).
- Revised 2026-12-08 after review: site discovery (sitemaps, operators, Common Crawl), E0
  validator eval, one fetch per URL, and eval isolation. All items still pass. New
  thresholds (SC-004a, SC-004b) are provisional until the baseline, like SC-004.
- SC-004's threshold (24 of 40) is provisional by design. The brief says to confirm it
  after the baseline, and the spec says so.
- Revised 2026-12-08 after Sourcery's review of PR #10: Common Crawl limit raised to 40
  and routed through the host slot; recorded URLs redacted and file names built from
  validated hostnames; manifest no longer hashes the baseline; dumps published as one
  generation under a lock; `check_urls` async with a shared in-flight table, no retry,
  compact output and a busiest-host timeout; E3's policy runs on every tool stage and
  proposes question sources only; E0 uses approved sources only. All items still pass.
