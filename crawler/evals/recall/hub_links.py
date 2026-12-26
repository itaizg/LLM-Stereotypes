"""The links of one hub page, read in a child process that can be stopped.

A page is hostile input, and a small one can keep the parser busy for hours: a
megabyte of unclosed ``<a>`` tags is enough. A thread cannot be stopped, so the parser
runs in a process of its own, which is killed when its time is up. The memory it used is
gone with it.
"""

from __future__ import annotations

import multiprocessing
from collections.abc import Sequence
from multiprocessing.connection import Connection

from crawler.config import HUB_PARSE_BASE_S, HUB_PARSE_S_PER_MB
from crawler.contracts import TITLE_MAX, clip, normalise_url
from crawler.evals.recall.recordings import RecordingError, redact_url
from crawler.guard import sanitise_for_model
from crawler.netsafe import SafeResponse
from crawler.sample import read_page

Links = tuple[tuple[str, str], ...]


class HubParseFailed(Exception):
    """The page's links were not read: out of time, or the child process died."""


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


def _child(sender: Connection, response: SafeResponse, own: str) -> None:
    sender.send(outbound(read_page(response).links, own))


def read_links(
    response: SafeResponse, own: str, timeout_s: float | None = None
) -> Links:
    """The page's outbound links, as the crawler's own page reader finds them.

    Blocks until the child answers or ``timeout_s`` passes, so call it in a thread.
    """
    limit = parse_timeout_s(len(response.body)) if timeout_s is None else timeout_s
    # spawn, not fork: the caller runs an event loop and threads.
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=_child, args=(sender, response, own), daemon=True)
    with receiver:
        try:
            with sender:  # the child holds the only other end, so its death is seen
                child.start()
            if not receiver.poll(limit):
                raise HubParseFailed(f"not parsed in {limit:.0f} s")
            links: Links = receiver.recv()
        except (EOFError, OSError) as error:
            raise HubParseFailed("the parser process died") from error
        finally:
            if child.pid is not None:  # it did start
                child.kill()
                child.join()
    return links
