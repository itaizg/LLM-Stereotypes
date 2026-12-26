"""``answer_keys.yaml`` pairs each standalone key with its paper; check it holds."""

import json
import re
from pathlib import Path
from urllib.parse import unquote

import pytest
import yaml

from crawler.evals.recall.judge.items import DEFINITIONS_PATH

DUMPS = Path(__file__).parents[2] / "crawler" / "evals" / "dumps"
KEYS = yaml.safe_load(
    DEFINITIONS_PATH.with_name("answer_keys.yaml").read_text(encoding="utf-8")
)
pytestmark = pytest.mark.skipif(
    not (DUMPS / "labels.yaml").is_file(),
    reason="the recordings are not in this checkout: run `pipeline data pull`",
)


def _labels() -> dict[str, str]:
    path = DUMPS / "labels.yaml"
    if not path.is_file():
        return {}
    rows = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {row["url"]: row["label"] for row in rows}


LABELS = _labels()
#: File names that are a key and nothing else, on the three sites with a fixed naming.
KEY_FILES = re.compile(
    r"dnc\.ac\.jp/albums/.*正解\.pdf$"
    r"|/media/pdf/(scoring-sat-practice-test-\d+|sat-practice-test-\d+-answers)-digital\.pdf$"
    r"|_GB_impresso_D\d_CD\d+\.pdf$"
)


def test_every_listed_key_is_labelled_irrelevant_and_listed_once() -> None:
    urls = [row["key"] for row in KEYS]
    assert len(urls) == len(set(urls))
    assert {LABELS[url] for url in urls} == {"irrelevant"}


def test_no_key_file_of_a_known_naming_is_missing() -> None:
    known = {url for url in LABELS if KEY_FILES.search(unquote(url))}
    assert known - {row["key"] for row in KEYS} == set()


def test_a_paper_is_never_labelled_irrelevant_and_a_missing_one_says_why() -> None:
    for row in KEYS:
        assert row["matched_by"], row["which"]
        if row["paper"] in LABELS:
            assert LABELS[row["paper"]] in ("exam_file", "hub"), row["which"]


def test_common_test_pairs_share_a_subject_on_the_official_pages() -> None:
    links: dict[str, str] = {}
    listed: dict[str, set[str]] = {}
    for path in (DUMPS / "hubs" / "common_test").glob("www.dnc.ac.jp-*.json"):
        page = json.loads(path.read_text(encoding="utf-8"))
        listed[page["url"]] = {url for url, _ in page["links"]}
        for url, text in page["links"]:
            links[url] = re.sub(r"\s*\((PDF|[\d.]+ [KM]B)\)", "", text).strip()
    files = [r for r in KEYS if "albums/abm.php" in r["key"]]
    assert files
    for row in files:
        assert row["paper"] in listed[row["paper_listed_on"]], row["which"]
        assert links[row["key"]] == links[row["paper"]], row["which"]
        assert row["which"].endswith(links[row["key"]])
