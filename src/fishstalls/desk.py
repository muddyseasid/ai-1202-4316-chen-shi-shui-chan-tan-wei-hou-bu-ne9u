from .stall_openings import service as intake
from .market_sessions import service as versions
from .vendor_profile import service as language
from .stall_neighborhood import service as finder
from .mutual_offer import service as review
from .host_acceptance import service as signals
from .standby_invite import service as results
from .standby_invite import paging
from .domain import MARKET, FIELD_RULES
from .primitives import Principal, Problem, RequestFrame, key, moment, record, vector
from .store import Store


def publish(conn, message):
    batch = message.get('batch')
    aliases = message.get('aliases')
    if batch is None:
        if 'aliases' not in message:
            raise Problem('RELEASE_HAS_NO_SOURCE')
        source = 'dictionary'
        payload = dict(rows=())
    else:
        source = key(batch,'batch')
        payload = intake.get(conn,source)
    return versions.release(conn,message.get('expected'),payload['rows'],aliases,source,moment(message.get('at')))


def _eligible_ordering(choices):
    return [entry.hit.row['key'] for entry in choices.allowed]


def calculate(conn, catalog, owner, message):
    identity = f'{owner.market}:{owner.role}:{owner.name}'
    frame = RequestFrame.read(record(message,'query'),owner)
    if frame.follows and owner.name == 'anonymous':
        raise Problem('CONVERSATION_REQUIRES_IDENTITY',status=401)
    incoming = results.previous(conn,identity,frame.follows)
    replayed, payload_stamp = results.guard(conn,identity,frame.request,message)
    now = moment()
    link = paging.get_link(conn,identity,frame.request)
    parent_link = paging.get_link(conn,identity,frame.follows) if frame.follows else None
    chain = None
    if link is not None and link['chain_id'] is not None:
        chain = paging.get_chain(conn,link['chain_id'])
    elif parent_link is not None and parent_link['chain_id'] is not None:
        chain = paging.get_chain(conn,parent_link['chain_id'])
    market_status = signals.snapshot(conn,catalog,frame.at)
    rewritten = language.prepare(frame,catalog,incoming)

    continues_chain = (
        chain is not None
        and chain['question'] == rewritten.original
        and chain['facts_stamp'] == paging.facts_signature(rewritten.facts)
    )
    is_replay = replayed is not None and link is not None

    if is_replay:
        # Replay a previously issued page using the bookmark frozen before it ran.
        prior_cursor = link['prior_cursor'] if link['prior_cursor'] is not None else paging.PageCursor()
        eligible = finder.retrieve(rewritten,catalog,frame,market_status,offered=prior_cursor.offered)
        choices = review.decide(eligible,market_status,frame,rewritten)
        page_keys = link['issued_page']
        page_number = chain['page_count'] if chain is not None else 1
        page_record = {'chain': link['chain_id'], 'number': page_number, 'keys': page_keys,
                       'exhausted': False, 'offered_total': len(prior_cursor.offered),
                       'newly_recalled': []}
        return results.issue(conn,replayed,identity,payload_stamp,frame,rewritten,eligible,choices,page_record)

    if continues_chain:
        cursor = chain['cursor']
        eligible = finder.retrieve(rewritten,catalog,frame,market_status,offered=cursor.offered)
        choices = review.decide(eligible,market_status,frame,rewritten)
        page_keys, next_cursor, exhausted, discovered = paging.advance(
            cursor, _eligible_ordering(choices), frame.size)
        chain_id = chain['chain_id']
        page_number = chain['page_count'] + 1
        prior_cursor = cursor
    else:
        # Chain root: freeze every current eligible stall into the backlog lane,
        # then remove the stalls already served on this first page.
        eligible = finder.retrieve(rewritten,catalog,frame,market_status)
        choices = review.decide(eligible,market_status,frame,rewritten)
        ordering = _eligible_ordering(choices)
        page_keys = ordering[:frame.size]
        next_cursor = paging.PageCursor(
            offered=tuple(page_keys),
            backlog=tuple(ordering[frame.size:]),
            backlog_seen=0,
            fresh=(),
        )
        exhausted = not next_cursor.backlog
        discovered = []
        chain_id = f'{identity}:{frame.request}'
        page_number = 1
        prior_cursor = None

    page_record = {'chain': chain_id, 'number': page_number, 'keys': page_keys,
                   'exhausted': exhausted, 'offered_total': len(next_cursor.offered),
                   'newly_recalled': list(discovered)}
    response = results.issue(conn,replayed,identity,payload_stamp,frame,rewritten,eligible,choices,page_record)
    paging.save_chain(conn, {'chain_id': chain_id, 'owner': identity,
                             'question': rewritten.original,
                             'facts_stamp': paging.facts_signature(rewritten.facts),
                             'page_count': page_number, 'created_at': now,
                             'cursor': next_cursor})
    paging.save_link(conn, identity, frame.request, chain_id, prior_cursor, page_keys, now)
    return response


class Desk:
    def __init__(self, db):
        self.store = Store(db)

    def write(self, operation):
        with self.store.transaction(write=True) as conn:
            packet = operation(conn)
        return packet

    def stage(self, message):
        return self.write(lambda tx:intake.register(tx,message,FIELD_RULES,MARKET))

    def release(self, message):
        return self.write(lambda tx:publish(tx,message))

    def restore(self, message):
        old = message.get('target')
        expected = message.get('expected')
        now = moment(message.get('at'))
        return self.write(lambda tx:versions.restore(tx,expected,old,now))

    def update(self, message):
        return self.write(lambda tx:signals.write(tx,message,versions.head(tx)))

    def lookup(self, message, reader):
        return self.write(lambda tx:calculate(tx,versions.head(tx),reader,message))

    def lookup_many(self, message, reader):
        queries = vector(message.get('queries'),'queries',24)
        def batch(conn):
            reading = versions.head(conn)
            values = [calculate(conn,reading,reader,result) for result in queries]
            return dict(decisions=values, edition=reading.number)
        return self.write(batch)

    def bootstrap(self, plan):
        with self.store.transaction(write=True) as con:
            latest = versions.head(con)
            if latest.number:
                raise Problem('BOOTSTRAP_REQUIRES_EMPTY_DESK',status=409)
            accepted = intake.register(con,plan['feed'],FIELD_RULES,MARKET)
            edition = versions.release(con,0,intake.get(con,accepted['batch'])['rows'],plan['aliases'],accepted['batch'],plan['at'])
            current = versions.head(con)
            applied = [signals.write(con,event,current) for event in plan['before']]
            return {'import':accepted,'release':edition,'signals':applied}

    def inspect(self):
        with self.store.transaction() as sql:
            active = versions.head(sql)
            changes = versions.history(sql,40)
            receipts = results.reconcile(sql)
        return dict(history=changes,edition=active.number,stamp=active.stamp,traffic=receipts,
                    current_records=len(active.rows),dictionary_entries=len(active.aliases),remembered_withdrawals=len(active.tombstones))

    def health(self):
        return self.store.healthy()


def principal(role, identity=None):
    return Principal(identity or 'local-console',role,MARKET)
