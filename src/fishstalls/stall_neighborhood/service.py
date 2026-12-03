from functools import lru_cache
from .contracts import Hit, Retrieval, visible_listing
from .postings import Postings, domain_lane, rank_fuse
from ..mutual_offer.contracts import VendorProfile
from ..mutual_offer.offer_rules import booking_available
from ..primitives import Problem, decode, stable


@lru_cache(maxsize=12)
def searchable_entries(effective, data):
    return Postings(decode(data))


class SearchRun:
    def __init__(self, piece, request, conditions, offered=(), requirements=None):
        self.selector = conditions
        self.actor = request.actor
        self.instant = request.at
        self.offered = frozenset(offered)
        self.requirements = requirements
        self.scope = sorted((entry for code, entry in piece.rows.items()
                             if self._in_scope(code, entry, conditions.states.get(code))),
                            key=lambda row: row['key'])
        self.snapshot = piece
        self.query_cap = max(16, request.size*4)

    def _in_scope(self, code, entry, signal):
        if code in self.offered:
            return False
        if not visible_listing(entry, self.actor, self.instant, signal):
            return False
        if self.requirements is not None and signal is not None and signal.reservations:
            return booking_available(entry, self.requirements, signal)
        return True

    def for_terms(self, query):
        if not self.scope or not query.positive:
            return (), {'lexical':0,'exact':0,'domain':0}
        lookup = searchable_entries(self.snapshot.stamp,stable(self.scope))
        allowed = lookup.eligible(query.excluded)
        scores = {kind:fn(query.positive,allowed) for kind,fn in [('lexical',lookup.lexical),('exact',lookup.secondary)]}
        active = {*scores['lexical'],*scores['exact']}
        scores['domain'] = domain_lane(lookup,query,active)
        ranks = rank_fuse(scores,self.query_cap)
        marked = tuple(Hit(lookup.documents[name],score,methods,lookup.matched(name,query.positive),self.snapshot.number)
                       for name,(score,methods) in sorted(ranks.items(),key=lambda entry:(-entry[1][0],entry[0])))
        return marked,{kind:len(rows) for kind,rows in scores.items()}


def _requirements(intent):
    """Booking checks share the validated vendor profile; malformed facts defer to policy."""
    try:
        return VendorProfile.read(intent.facts)
    except Problem:
        return None


def retrieve(intent, edition, frame, live, offered=()):
    if not intent.edition == edition.number == live.edition or intent.stamp!=edition.stamp:
        raise Problem('RETRIEVAL_VERSION_CHANGED',status=409)
    started = SearchRun(edition, frame, live, offered=offered, requirements=_requirements(intent))
    matches,sizes = started.for_terms(intent)
    return Retrieval(edition.number,edition.stamp,matches,len(started.scope),sizes)
