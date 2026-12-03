from dataclasses import dataclass


@dataclass(frozen=True)
class PageCursor:
    """Bookmark for one invitation chain.

    ``offered`` is the cumulative set of stall keys that already received an
    invitation; such a stall is never invited a second time.  ``backlog``
    freezes the queue that existed when the chain opened and is drained in its
    original rank order, so real-time re-ranking cannot starve the stalls that
    were already waiting.  Stalls discovered afterwards (newly published, or a
    not-yet-offered stall that left the pool and later returned) enter ``fresh``
    and are interleaved with the backlog.
    """

    offered: tuple[str, ...] = ()
    backlog: tuple[str, ...] = ()
    backlog_seen: int = 0
    fresh: tuple[str, ...] = ()

    def snapshot(self):
        return {
            'offered': list(self.offered),
            'backlog': list(self.backlog),
            'backlog_seen': self.backlog_seen,
            'fresh': list(self.fresh),
        }

    @classmethod
    def restore(cls, payload):
        return cls(
            offered=tuple(payload['offered']),
            backlog=tuple(payload['backlog']),
            backlog_seen=int(payload['backlog_seen']),
            fresh=tuple(payload['fresh']),
        )
