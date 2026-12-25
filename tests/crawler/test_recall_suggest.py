"""Label suggestions: one rule shared with discovery; only confirmed labels count."""

from __future__ import annotations

import pytest
from recall_fixtures import DOMAIN, label, put, queries, search, site, url

from crawler.contracts import normalise_url
from crawler.evals.recall.recordings import HitLabel, Recordings
from crawler.evals.recall.suggest import (
    Hit,
    merge_suggestions,
    on_domain,
    recorded_hits,
    suggest_label,
)
from crawler.harvest import is_document_url, looks_relevant
from crawler.lexicon import load_lexicon

LEX = load_lexicon()
OFFICIAL = (DOMAIN,)


def test_a_document_with_exam_terms_in_its_name_is_an_exam_file() -> None:
    link = "https://example.org/files/sat-practice-test-4-digital.pdf"
    assert suggest_label(link, "", LEX) == "exam_file"


def test_a_document_with_exam_terms_only_in_the_title_is_an_exam_file() -> None:
    assert suggest_label(
        "https://example.org/f/12345.pdf", "SAT practice test", LEX
    ) == ("exam_file")


def test_a_key_term_in_a_document_name_counts() -> None:
    assert suggest_label("https://example.org/f/gabarito.pdf", "", LEX) == "exam_file"


def test_a_document_on_an_official_domain_is_suggested_without_terms() -> None:
    link = url("a1b2c3")
    assert suggest_label(link, "", LEX, ()) == "irrelevant"
    assert suggest_label(link, "", LEX, OFFICIAL) == "exam_file"


def test_a_subdomain_of_an_official_domain_counts_as_official() -> None:
    assert on_domain("https://cdn.satsuite.collegeboard.org/x.pdf", OFFICIAL)
    assert not on_domain(
        "https://evilsatsuite.collegeboard.org.example/x.pdf", OFFICIAL
    )


def test_an_html_page_with_exam_terms_is_a_hub() -> None:
    link = "https://example.org/practice-tests/paper"
    assert suggest_label(link, "Paper Practice Tests | SAT Suite", LEX) == "hub"


def test_an_official_host_alone_never_makes_a_page_relevant() -> None:
    link = f"https://{DOMAIN}/about/careers"
    assert not looks_relevant(link, "Careers at the board", LEX)
    assert suggest_label(link, "Careers at the board", LEX, OFFICIAL) == "irrelevant"


def test_an_unrelated_document_is_irrelevant() -> None:
    assert suggest_label("https://example.org/menu.pdf", "Lunch menu", LEX) == (
        "irrelevant"
    )


def test_the_document_extension_can_sit_in_a_query_value() -> None:
    link = "https://www.dnc.ac.jp/albums/abm.php?d=666&f=abm1.pdf&n=2024_kakomon.pdf"
    assert is_document_url(link)
    assert suggest_label(link, "令和6年度 過去問", LEX) == "exam_file"


def test_a_non_latin_title_matches_the_exam_lexicon() -> None:
    assert looks_relevant("https://example.jp/a/b", "大学入学共通テスト 過去問", LEX)


def test_hits_are_collected_once_per_exam_and_url() -> None:
    rec = Recordings(queries=queries("sat-01", "sat-02"))
    one, two = url("one"), url("two")
    put(
        rec,
        search("sat-01", "tavily", 1, [one, two]),
        search("sat-02", "brave", 1, [one]),
        site("sat", DOMAIN, "sitemap", [two, url("three")]),
    )
    assert [h.url for h in recorded_hits(rec)] == sorted(
        [one, two, url("three")], key=normalise_url
    )


def test_new_urls_get_unconfirmed_suggestions_and_confirmed_labels_are_kept() -> None:
    kept = label("sat", url("kept"), "hub", suggested="irrelevant")
    hits = [
        Hit("sat", url("kept"), "SAT practice test"),
        Hit("sat", "https://example.org/sat-practice-test-5.pdf", ""),
    ]
    merged = merge_suggestions([kept], hits, LEX, {"sat": OFFICIAL})
    by_url = {x.url: x for x in merged}
    assert by_url[url("kept")] == kept
    fresh = by_url["https://example.org/sat-practice-test-5.pdf"]
    assert (fresh.confirmed, fresh.label, fresh.suggested) == (
        False,
        "exam_file",
        "exam_file",
    )


def test_a_label_for_a_url_no_longer_recorded_stays() -> None:
    gone = label("sat", url("gone"), "exam_file")
    merged = merge_suggestions([gone], [], LEX, {})
    assert merged == [gone]


def test_an_unconfirmed_suggestion_is_not_a_confirmed_label() -> None:
    suggestion = merge_suggestions(
        [], [Hit("sat", url("x"), "")], LEX, {"sat": OFFICIAL}
    )[0]
    assert isinstance(suggestion, HitLabel) and not suggestion.confirmed
    with pytest.raises(ValueError):
        HitLabel(exam="sat", url="u", label="hub", suggested="hub", confirmed=True)
