from .paging_contracts import PageCursor
from ..primitives import decode, fingerprint, stable


def facts_signature(facts):
    return fingerprint(stable(facts))


def _alternate(backlog, fresh, skip, eligible, capacity):
    """Interleave the frozen backlog with freshly discovered candidates.

    Backlog stalls keep their original place so the early queue cannot be
    starved by real-time re-ranking; fresh stalls are woven in between so a
    newly freed water stall is recommended promptly.  Stalls that are
    temporarily unavailable stay queued and are revisited on later pages.
    """
    page = []
    index = {'backlog': 0, 'fresh': 0}
    lanes = (('backlog', backlog), ('fresh', fresh))
    take_fresh = False
    while len(page) < capacity:
        lane_name, lane = lanes[1 if take_fresh else 0]
        picked = None
        while index[lane_name] < len(lane):
            candidate = lane[index[lane_name]]
            index[lane_name] += 1
            if candidate in skip or candidate in page or candidate not in eligible:
                continue
            picked = candidate
            break
        if picked is not None:
            page.append(picked)
        take_fresh = not take_fresh
        if index['backlog'] >= len(backlog) and index['fresh'] >= len(fresh):
            break
    return page


def advance(cursor, eligible_ordered, capacity):
    """Project one page out of the live eligible ordering and move the bookmark.

    ``eligible_ordered`` is the current ranking of stalls that retrieval found
    eligible after removing blocked, withdrawn, fully-booked and already-offered
    entries.  The frozen backlog is drained in its original order; stalls that
    were not present when the chain opened enter the fresh lane (newly
    published, or a not-yet-offered stall that left the pool and returned).
    An offered stall is never invited again.
    """
    eligible = tuple(eligible_ordered)
    eligible_set = set(eligible)
    offered = set(cursor.offered)

    backlog = list(cursor.backlog[cursor.backlog_seen:])
    prior_fresh = [key for key in cursor.fresh if key not in offered]
    # Stalls not seen when the chain opened (newly published or returned after
    # leaving the pool before their turn) are fresh recalls.
    served_backlog = set(cursor.backlog[:cursor.backlog_seen])
    known = offered | set(backlog) | set(prior_fresh) | served_backlog
    discovered = tuple(key for key in eligible if key not in known)
    fresh = tuple(dict.fromkeys([*prior_fresh, *discovered]))

    page = _alternate(backlog, fresh, offered, eligible_set, capacity)
    page_set = set(page)

    next_offered = tuple(dict.fromkeys([*cursor.offered, *page]))
    remaining_backlog = [key for key in backlog if key not in page_set]
    next_cursor = PageCursor(
        offered=next_offered,
        backlog=tuple(remaining_backlog),
        backlog_seen=0,
        fresh=fresh,
    )
    outstanding = (set(remaining_backlog) | set(fresh)) - set(next_offered)
    return page, next_cursor, not outstanding, discovered


def get_link(connection, owner, request_id):
    row = connection.execute(
        'SELECT chain_id,prior_cursor,issued_page FROM invite_links WHERE owner=? AND request_id=?',
        (owner, request_id),
    ).fetchone()
    if row is None:
        return None
    return {
        'chain_id': row['chain_id'],
        'prior_cursor': None if row['prior_cursor'] is None else PageCursor.restore(decode(row['prior_cursor'])),
        'issued_page': decode(row['issued_page']),
    }


def get_chain(connection, chain_id):
    row = connection.execute('SELECT * FROM invite_chains WHERE chain_id=?', (chain_id,)).fetchone()
    if row is None:
        return None
    return {
        'chain_id': row['chain_id'],
        'owner': row['owner'],
        'question': row['question'],
        'facts_stamp': row['facts_stamp'],
        'page_count': row['page_count'],
        'cursor': PageCursor.restore(decode(row['cursor'])),
    }


def save_chain(connection, chain):
    connection.execute(
        '''INSERT INTO invite_chains(chain_id,owner,question,facts_stamp,page_count,created_at,cursor)
           VALUES (?,?,?,?,?,?,?)
           ON CONFLICT(chain_id) DO UPDATE SET question=excluded.question,
               facts_stamp=excluded.facts_stamp,page_count=excluded.page_count,cursor=excluded.cursor''',
        (chain['chain_id'], chain['owner'], chain['question'], chain['facts_stamp'],
         chain['page_count'], chain['created_at'], stable(chain['cursor'].snapshot())),
    )


def save_link(connection, owner, request_id, chain_id, prior_cursor, issued_page, now):
    connection.execute(
        '''INSERT INTO invite_links(owner,request_id,chain_id,prior_cursor,issued_page,created_at)
           VALUES (?,?,?,?,?,?)
           ON CONFLICT(owner,request_id) DO UPDATE SET chain_id=excluded.chain_id,
               prior_cursor=excluded.prior_cursor,issued_page=excluded.issued_page''',
        (owner, request_id, chain_id, None if prior_cursor is None else stable(prior_cursor.snapshot()),
         stable(issued_page), now),
    )
