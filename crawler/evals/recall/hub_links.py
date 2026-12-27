"""The links of one hub page, read in a child process that can be stopped.

A page is hostile input, and a small one can keep the parser busy for hours: a
megabyte of unclosed ``<a>`` tags is enough. A thread cannot be stopped, so the parser
runs in a process of its own, which is killed when its time is up. The memory it used is
gone with it.
"""

from __future__ import annotations

import multiprocessing
import threading
from collections.abc import Sequence
from multiprocessing.connection import Connection

from crawler.config import (
    HUB_MAX_TAGS,
    HUB_PARSE_BASE_S,
    HUB_PARSE_MEMORY_BYTES,
    HUB_PARSE_S_PER_MB,
)
from crawler.contracts import TITLE_MAX, clip, normalise_url
from crawler.evals.recall.recordings import RecordingError, redact_url
from crawler.guard import sanitise_for_model
from crawler.netsafe import SafeResponse
from crawler.sample import html_text, read_page

Links = tuple[tuple[str, str], ...]


class HubParseFailed(Exception):
    """The page's links were not read: too many tags, out of time, or out of memory."""


def outbound(links: Sequence[tuple[str, str]], own: str) -> Links:
    """Outbound links, redacted and clipped, in page order, with no repeat pair."""
    kept: dict[tuple[str, str], None] = {}
    for link, anchor in links:
        try:
            clean, _ = redact_url(link)
        except RecordingError:
            continue
        if normalise_url(clean) == normalise_url(own):
            continue  # a link to the page itself says nothing about its files
        kept[(clean, clip(sanitise_for_model(" ".join(anchor.split())), TITLE_MAX))] = (
            None
        )
    return tuple(kept)


def parse_timeout_s(size: int) -> float:
    """More time for a longer page, so a small hostile one is stopped soon."""
    return HUB_PARSE_BASE_S + HUB_PARSE_S_PER_MB * size / 2**20


def _limit_memory(memory_bytes: int) -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (memory_bytes, memory_bytes))
    except (ImportError, ValueError, OSError):
        pass  # not every platform allows a limit; the parent's timeout still applies


def _child(
    sender: Connection,
    response: SafeResponse,
    own: str,
    memory_bytes: int,
    max_tags: int,
) -> None:
    """Sends the links, or the number of tags when there are too many to parse."""
    _limit_memory(memory_bytes)
    # Counted in the decoded text: UTF-7, for one, writes "<" with other bytes.
    if (tags := html_text(response).count("<")) > max_tags:
        sender.send(tags)
        return
    sender.send(outbound(read_page(response).links, own))


def read_links(
    response: SafeResponse,
    own: str,
    timeout_s: float | None = None,
    memory_bytes: int = HUB_PARSE_MEMORY_BYTES,
    max_tags: int = HUB_MAX_TAGS,
) -> Links:
    """The page's outbound links, as the crawler's own page reader finds them.

    Blocks until the child answers or ``timeout_s`` passes, so call it in a thread.
    """
    limit = parse_timeout_s(len(response.body)) if timeout_s is None else timeout_s
    # spawn, not fork: the caller runs an event loop and threads.
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(
        target=_child, args=(sender, response, own, memory_bytes, max_tags), daemon=True
    )
    out_of_time = threading.Event()

    def stop() -> None:
        out_of_time.set()
        child.kill()

    # A timer, not a wait for the first byte: the limit covers the whole answer too.
    timer = threading.Timer(limit, stop)
    with receiver:
        try:
            with sender:  # the child holds the only other end, so its death is seen
                child.start()
            timer.start()
            answer: Links | int = receiver.recv()
        except (EOFError, OSError) as error:
            if out_of_time.is_set():
                raise HubParseFailed(f"not parsed in {limit:.0f} s") from error
            raise HubParseFailed("the parser process died") from error
        finally:
            timer.cancel()
            if child.pid is not None:  # it did start
                child.kill()
                child.join()
    if isinstance(answer, int):
        raise HubParseFailed(f"{answer} tags")
    return answer
