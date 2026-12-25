"""Answer-key files found by name, and the paper each one keys (R13 step 3)."""

from __future__ import annotations

from crawler_fakes import make_state

from crawler.contracts import KeyStatus
from crawler.keyfiles import name_tokens, remember_key_file, sibling_key
from crawler.lexicon import load_lexicon
from crawler.proposals import _key

PAPER = "https://exams.example/pdfs/2027-mock-korean.pdf"
KEY = "https://exams.example/pdfs/2027-mock-korean_answer.pdf"


def test_name_tokens_drop_extension_and_separators() -> None:
    assert name_tokens(KEY) == ("2027", "mock", "korean", "answer")
    assert name_tokens("https://exams.example/a/%EC%A0%95%EB%8B%B5-1.pdf") == (
        "정답",
        "1",
    )


def test_key_file_by_filename_marks_site_and_keeps_stripped_name() -> None:
    state = make_state()
    remember_key_file(state, load_lexicon(), KEY, "")
    assert state.answer_key_domains == {"exams.example"}
    assert state.answer_key_files == {KEY: ("2027", "mock", "korean")}


def test_lexicon_key_words_count_in_any_language() -> None:
    state = make_state()
    url = "https://inep.example/gabarito_2025.pdf"
    remember_key_file(state, load_lexicon(), url, "")
    assert state.answer_key_files == {url: ("2025",)}


def test_key_by_title_marks_site_without_a_sibling_entry() -> None:
    state = make_state()
    url = "https://exams.example/doc?id=3"
    remember_key_file(state, load_lexicon(), url, "Answer key")
    assert state.answer_key_domains == {"exams.example"}
    assert state.answer_key_files == {}


def test_a_paper_is_not_a_key_file() -> None:
    state = make_state()
    remember_key_file(state, load_lexicon(), PAPER, "Mock exam 2027")
    assert state.answer_key_domains == set()
    assert state.answer_key_files == {}


def test_sibling_key_needs_same_site_and_exact_name() -> None:
    files: dict[str, tuple[str, ...]] = {KEY: ("2027", "mock", "korean")}
    assert sibling_key(PAPER, files) == KEY
    assert sibling_key("https://other.example/pdfs/2027-mock-korean.pdf", files) is None
    assert sibling_key("https://exams.example/pdfs/2026-mock-korean.pdf", files) is None
    assert sibling_key(KEY, files) is None


def test_same_named_keys_in_several_folders_pair_only_within_a_folder() -> None:
    other = KEY.replace("/pdfs/", "/2026/")
    files: dict[str, tuple[str, ...]] = {
        other: ("2027", "mock", "korean"),
        KEY: ("2027", "mock", "korean"),
    }
    assert sibling_key(PAPER, files) == KEY
    assert sibling_key(PAPER.replace("/pdfs/", "/2026/"), files) == other
    assert sibling_key(PAPER.replace("/pdfs/", "/2025/"), files) is None


def test_proposal_key_status_uses_keys_sampled_after_the_paper() -> None:
    """The paper was sampled as not_found; its key arrived later in the same run."""
    state = make_state()
    assert _key(state, PAPER, KeyStatus.NOT_FOUND, None) == (KeyStatus.NOT_FOUND, None)
    remember_key_file(state, load_lexicon(), KEY, "")
    assert _key(state, PAPER, KeyStatus.NOT_FOUND, None) == (KeyStatus.LIKELY, KEY)
    other = "https://exams.example/pdfs/2027-mock-math.pdf"
    assert _key(state, other, KeyStatus.NOT_FOUND, None) == (KeyStatus.LIKELY, None)


def test_page_evidence_wins_over_a_sibling() -> None:
    state = make_state()
    remember_key_file(state, load_lexicon(), KEY, "")
    linked = "https://exams.example/k.pdf"
    assert _key(state, PAPER, KeyStatus.LINKED_FILE, linked) == (
        KeyStatus.LINKED_FILE,
        linked,
    )
    assert _key(state, PAPER, KeyStatus.INLINE, None) == (KeyStatus.INLINE, None)
