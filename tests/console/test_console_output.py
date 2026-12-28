from __future__ import annotations

import pytest

from orchestration.console import output

SECRET = "sk-planted-0123456789"


@pytest.mark.parametrize(
    "name",
    ["ANTHROPIC_API_KEY", "HF_TOKEN", "AWS_SECRET", "PGPASSWORD", "PIPELINE_DSN"],
)
def test_a_secret_value_from_the_environment_is_masked(name: str) -> None:
    masker = output.Masker.from_env({name: SECRET, "HOME": "/home/me"})

    assert masker.mask(f"using {SECRET} now") == "using *** now"
    assert masker.mask("in /home/me") == "in /home/me"


def test_otlp_header_values_are_masked_in_every_form() -> None:
    env = {"OTEL_EXPORTER_OTLP_HEADERS": "Authorization=Basic%20cGs6c2s=,x=abcdef"}
    masker = output.Masker.from_env(env)

    for written in ("Basic%20cGs6c2s=", "Basic cGs6c2s=", "cGs6c2s=", "abcdef"):
        assert written not in masker.mask(f"header {written} end")


def test_a_password_inside_a_url_is_masked_without_being_known() -> None:
    masked = output.Masker(()).mask("bad postgresql://u:hunter2@localhost:5432/db")

    assert "hunter2" not in masked
    assert "postgresql://u:***@localhost" in masked


@pytest.mark.parametrize(
    "text",
    [
        "postgresql://localhost/db?user=u&password=hunter2&sslmode=require",
        "host=localhost password=hunter2 dbname=db",
        "host=localhost password='hunter2 x' dbname=db",
    ],
)
def test_a_named_password_is_masked_and_the_rest_is_kept(text: str) -> None:
    masked = output.Masker(()).mask(f"bad {text} end")

    assert "hunter2" not in masked
    assert "password=***" in masked
    assert "db" in masked and masked.endswith(" end")


@pytest.mark.parametrize(
    "line",
    [
        "fetch 12 of 40  src_1  fetched  3.2s",
        "2026-01-01 10:00:00,123 INFO fetch 12 of 40  src_1  fetched  3.2s",
        "ts=x level=info msg=fetch 12 of 40  src_1  fetched  3.2s",
    ],
)
def test_progress_is_read_with_and_without_a_log_prefix(line: str) -> None:
    assert output.progress(line) == (12, 40)


def test_progress_with_an_unknown_total_and_lines_that_are_not_progress() -> None:
    assert output.progress("discover 3 of ?  p  fetched  1.0s") == (3, None)
    assert output.progress("fetch: finished 40 of 40 in 412s") is None
    assert output.progress("fetch 41 of 40  x  fetched  1s") is None


def test_the_summary_is_the_last_matching_line_and_counts_are_read() -> None:
    lines = ["fetch: fetched=1 errors=0", "fetch: fetched=2 errors=3 refused=1"]

    summary = output.summary_line(lines, "fetch")

    assert summary == lines[-1]
    assert output.count(summary, "errors") == 3
    assert output.count(summary, "missing") == 0


def test_a_log_prefix_is_removed_from_every_line_that_is_read() -> None:
    at = "2026-01-01 10:00:00,123 INFO "

    summary = output.summary_line([f"{at}fetch: errors=1"], "fetch")
    listed = output.listed_ids([f"{at}sat", f"{at}exams: count=1"], "exams")
    pending = output.pending_ids([f"{at}candidate src_1 exam=sat domain=a.org"])

    assert (summary, listed, pending) == ("fetch: errors=1", ["sat"], ["src_1"])


def test_listed_and_pending_ids() -> None:
    assert output.listed_ids(["enem", "sat", "exams: count=2"], "exams") == [
        "enem",
        "sat",
    ]
    lines = ["candidate src_1 exam=sat domain=a.org", "candidates: count=1"]
    assert output.pending_ids(lines) == ["src_1"]


def test_the_headline_prefers_a_named_error_then_the_last_line() -> None:
    lines = ["fetch 1 of 2  a  error  1s", "error: database is down", "fetch: done"]

    assert output.headline(lines) == "error: database is down"
    assert output.headline(["first", "second", ""]) == "second"
    assert output.headline([]) == ""
    assert len(output.headline(["error: " + "x" * 500])) == 300


def test_each_line_of_a_secret_of_several_lines_is_masked() -> None:
    masker = output.Masker.from_env({"A_KEY": "first-part\nsecond-part\n"})

    assert masker.mask("got second-part here") == "got *** here"
    assert masker.mask("first-part") == "***"
