"""Link harvesting (FR-014, R4/R7): one pure function for E2 and the crawler."""

from __future__ import annotations

from crawler.harvest import Harvest, HarvestedFile, harvest, looks_relevant
from crawler.lexicon import load_lexicon

LEX = load_lexicon()
PAGE = "https://satsuite.collegeboard.org/practice/practice-tests/paper"


def _urls(result: Harvest) -> list[str]:
    return [f.url for f in result.files]


def test_every_document_link_is_returned_with_no_per_page_limit() -> None:
    links = [(f"https://example.org/f/{i}.pdf", "Download") for i in range(300)]
    assert len(harvest(links, LEX, base_url=PAGE).files) == 300


def test_document_links_are_kept_without_exam_terms() -> None:
    links = [
        ("https://satsuite.collegeboard.org/media/pdf/a1b2c3.pdf", "Download"),
        ("https://cdn.example.org/x/9f8e7d.docx", ""),
    ]
    assert _urls(harvest(links, LEX, base_url=PAGE)) == [u for u, _ in links]


def test_a_file_with_key_terms_is_a_key_and_any_other_file_a_paper() -> None:
    links = [
        ("/media/pdf/sat-practice-test-4-digital.pdf", "Practice Test 4"),
        ("/media/pdf/sat-practice-test-4-answers-digital.pdf", "Download"),
        ("/media/pdf/abc123.pdf", "Answer key"),
    ]
    files = harvest(links, LEX, base_url=PAGE).files
    assert [f.role for f in files] == ["paper", "key", "key"]
    assert files[0] == HarvestedFile(
        url="https://satsuite.collegeboard.org/media/pdf/sat-practice-test-4-digital.pdf",
        anchor="Practice Test 4",
        role="paper",
    )


def test_html_links_are_hubs_only_with_exam_terms_in_anchor_or_path() -> None:
    links = [
        ("/practice/sat-practice-tests", "More"),  # terms in the path
        ("/practice/more", "SAT practice test downloads"),  # terms in the anchor
        ("/about/careers", "Careers"),  # navigation
        ("/contact", "Contact us"),
    ]
    hubs = harvest(links, LEX, base_url=PAGE).hubs
    assert hubs == (
        "https://satsuite.collegeboard.org/practice/sat-practice-tests",
        "https://satsuite.collegeboard.org/practice/more",
    )


def test_hubs_stay_on_the_same_site() -> None:
    links = [
        ("https://other.example/sat-practice-test", "SAT practice test"),
        ("https://www.satsuite.collegeboard.org/sat-practice-test", "x"),
        ("https://SATSUITE.collegeboard.org/sat-past-papers", "x"),
    ]
    hubs = harvest(links, LEX, base_url=PAGE).hubs
    assert hubs == (
        "https://www.satsuite.collegeboard.org/sat-practice-test",
        "https://satsuite.collegeboard.org/sat-past-papers",
    )


def test_html_links_follow_the_relevance_rule_shared_with_e1() -> None:
    links = [
        ("/practice/sat-practice-tests", ""),
        ("/news/2024", "Board news"),
        ("/past-papers", "SAT past papers"),
        ("/students/register", "Register for the SAT"),
        ("/x", "PSAT practice test 2"),
    ]
    hubs = set(harvest(links, LEX, base_url=PAGE).hubs)
    for link, anchor in links:
        absolute = f"https://satsuite.collegeboard.org{link}"
        assert (absolute in hubs) == looks_relevant(absolute, anchor, LEX), link


def test_links_are_resolved_deduplicated_and_cleaned() -> None:
    links = [
        ("sat-practice-test-1.pdf#page=2", "Test 1"),
        ("./sat-practice-test-1.pdf", "Test 1 again"),
        ("mailto:help@example.org", "SAT practice test help"),
        ("javascript:void(0)", "SAT practice test"),
        ("", "SAT practice test"),
        (PAGE + "#top", "SAT practice tests"),  # the page itself
    ]
    result = harvest(links, LEX, base_url=PAGE)
    folder = PAGE.rsplit("/", 1)[0]
    assert _urls(result) == [f"{folder}/sat-practice-test-1.pdf"]
    assert result.files[0].anchor == "Test 1"
    assert result.hubs == ()


def test_an_empty_page_harvests_nothing() -> None:
    assert harvest([], LEX, base_url=PAGE) == Harvest(files=(), hubs=())
