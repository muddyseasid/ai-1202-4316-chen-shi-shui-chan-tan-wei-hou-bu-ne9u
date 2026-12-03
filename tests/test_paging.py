from fishstalls.primitives import Problem
from tests import Workspace


def stall_template(key, *, fee=36.0, power=1600, water=True, accepts=('fish', 'shell'),
                   clean_buffer=15, min_hours=3, group='north'):
    return {
        'key': key, 'revision': 1, 'label': f'水产摊位 {key}',
        'body': '水产摊位带专用排水，需约定开市后清洗交接时间，电冰柜可单独接电。',
        'market': 'market', 'group': group,
        'opens': 1796173200, 'closes': 1796205600,
        'audience': ['reader', 'reviewer'], 'tags': ['水产', '摊位'],
        'fields': {'clean_buffer': clean_buffer, 'min_hours': min_hours, 'power_w': power,
                   'seller_accepts': list(accepts), 'stall_fee': fee, 'water': water},
    }


class TestInvitePaging(Workspace):
    query_text = '找 有冲水的档'

    def catalog(self, keys, batch='many-stalls'):
        rows = [stall_template(key) for key in keys]
        self.desk.stage({'batch': batch, 'rows': rows})
        self.desk.release({'batch': batch, 'expected': 0, 'aliases': self.case['aliases'], 'at': self.at})

    def ask(self, request, *, follows=None, query=None, limit=2, at=None):
        message = {'at': self.at if at is None else at, 'request': request,
                   'query': self.query_text if query is None else query,
                   'facts': self.case['normal']['facts'], 'limit': limit}
        if follows is not None:
            message['follows'] = follows
            message['query'] = '还有呢' if query is None else query
        return self.desk.lookup(message, self.reader)

    def follow(self, request, parent, **kw):
        return self.ask(request, follows=parent, **kw)

    @staticmethod
    def keys(receipt):
        return [row['key'] for row in receipt['rows']]

    def test_pages_never_repeat_an_offered_stall_and_drain_without_gaps(self):
        stalls = [f'desk-{n}' for n in range(5)]
        self.catalog(stalls)
        first = self.ask('p1', limit=2)
        second = self.follow('p2', 'p1', limit=2)
        third = self.follow('p3', 'p2', limit=2)
        seen = [*self.keys(first), *self.keys(second), *self.keys(third)]
        self.assertEqual(len(seen), len(set(seen)))
        self.assertEqual(set(seen), set(stalls))
        self.assertEqual([first['paging']['page'], second['paging']['page'], third['paging']['page']], [1, 2, 3])
        self.assertTrue(third['paging']['exhausted'])
        self.assertIsNone(third['paging']['next'])
        self.assertFalse(first['paging']['exhausted'])

    def test_followup_chain_excludes_previously_offered_from_recall(self):
        self.catalog(['desk-a', 'desk-c', 'desk-d'])
        first = self.ask('root', limit=1)
        offered = self.keys(first)
        second = self.follow('next', 'root', limit=5)
        self.assertEqual(set(offered) & set(self.keys(second)), set())
        self.assertEqual(second['paging']['offered_total'], 3)

    def test_replay_returns_the_same_page_and_does_not_advance_cursor(self):
        self.catalog(['desk-a', 'desk-c', 'desk-d'])
        first = self.ask('root', limit=1)
        again = self.ask('root', limit=1)
        self.assertEqual(self.keys(again), self.keys(first))
        follow = self.follow('next', 'root', limit=5)
        self.assertEqual(self.keys(follow), sorted(set(['desk-a', 'desk-c', 'desk-d']) - set(self.keys(first))))

    def test_blocked_stall_is_rejudged_immediately_and_an_offered_one_never_returns(self):
        self.catalog(['desk-a', 'desk-c', 'desk-d'])
        first = self.ask('root', limit=1)
        blocked = first['rows'][0]['key']
        remaining = sorted(set(['desk-a', 'desk-c', 'desk-d']) - {blocked})
        self.desk.update({'event': 'seal', 'kind': 'block', 'target': blocked,
                          'revision': 1, 'at': self.at + 20, 'data': {}})
        second = self.follow('p2', 'root', limit=5, at=self.at + 30)
        self.assertNotIn(blocked, self.keys(second))
        self.assertEqual(set(self.keys(second)), set(remaining))
        # Reopening an already-invited stall never re-issues its invitation.
        self.desk.update({'event': 'reopen', 'kind': 'resume', 'target': blocked,
                          'revision': 1, 'at': self.at + 40, 'data': {}})
        third = self.follow('p3', 'p2', limit=5, at=self.at + 50)
        self.assertNotIn(blocked, self.keys(third))

    def test_unoffered_backlog_stall_blocks_then_resumes_before_its_turn(self):
        # A stall still waiting in the backlog drops out while sealed, then
        # returns when reopened and still receives its single invitation.
        stalls = ['desk-a', 'desk-c', 'desk-d', 'desk-e']
        self.catalog(stalls)
        first = self.ask('root', limit=1)
        waiting = [key for key in stalls if key not in self.keys(first)]
        target = waiting[0]
        self.desk.update({'event': 'seal', 'kind': 'block', 'target': target,
                          'revision': 1, 'at': self.at + 20, 'data': {}})
        second = self.follow('p2', 'root', limit=1, at=self.at + 30)
        self.assertNotIn(target, self.keys(second))
        self.desk.update({'event': 'reopen', 'kind': 'resume', 'target': target,
                          'revision': 1, 'at': self.at + 40, 'data': {}})
        collected = set(self.keys(second))
        follow = 'p2'
        for n in range(3, 6):
            receipt = self.follow(f'p{n}', follow, limit=1, at=self.at + 50 + n)
            collected.update(self.keys(receipt))
            follow = f'p{n}'
        self.assertEqual(collected, set(stalls) - set(self.keys(first)))

    def test_fully_booked_stall_leaves_recall_then_returns_after_reschedule(self):
        self.catalog(['desk-a', 'desk-c'])
        facts = self.case['normal']['facts']
        # Cover the whole usable window with one reservation.
        self.desk.update({'event': 'book-a', 'kind': 'reservation', 'target': 'desk-a',
                          'revision': 1, 'at': self.at + 5,
                          'data': {'opens': facts['start'], 'closes': facts['end'], 'request': 'buyer-1'}})
        first = self.ask('root', limit=5, at=self.at + 10)
        self.assertEqual(self.keys(first), ['desk-c'])
        self.assertNotIn('desk-a', [row['key'] for row in first['rows']])
        # Reschedule frees a usable slot: the stall re-enters a later recall.
        self.desk.update({'event': 'move-a', 'kind': 'reservation', 'target': 'desk-a',
                          'revision': 1, 'at': self.at + 15,
                          'data': {'opens': facts['end'] - 600, 'closes': facts['end'], 'request': 'buyer-1'}})
        second = self.follow('p2', 'root', limit=5, at=self.at + 20)
        self.assertIn('desk-a', self.keys(second))
        self.assertIn('desk-a', second['paging']['newly_recalled'])

    def test_newly_published_stall_enters_fresh_lane_without_duplicates(self):
        self.catalog(['desk-a', 'desk-c'])
        first = self.ask('root', limit=2)
        self.assertEqual(set(self.keys(first)), {'desk-a', 'desk-c'})
        # A brand-new compliant stall is published after the chain opened.
        self.desk.stage({'batch': 'late-batch', 'rows': [stall_template('desk-new')]})
        self.desk.release({'batch': 'late-batch', 'expected': 1, 'aliases': self.case['aliases'], 'at': self.at + 10})
        follow = self.follow('p2', 'root', limit=5, at=self.at + 20)
        self.assertEqual(self.keys(follow), ['desk-new'])
        self.assertIn('desk-new', follow['paging']['newly_recalled'])
        once_more = self.follow('p3', 'p2', limit=5, at=self.at + 30)
        self.assertEqual(once_more['rows'], [])
        self.assertTrue(once_more['paging']['exhausted'])

    def test_backlog_stall_is_not_starved_by_arrivals(self):
        stalls = ['desk-a', 'desk-c', 'desk-d', 'desk-e']
        self.catalog(stalls)
        first = self.ask('root', limit=1)
        self.desk.stage({'batch': 'newcomer', 'rows': [stall_template('desk-new')]})
        self.desk.release({'batch': 'newcomer', 'expected': 1, 'aliases': self.case['aliases'], 'at': self.at + 5})
        # A larger page interleaves the fresh newcomer with the frozen backlog.
        second = self.follow('p2', 'root', limit=4, at=self.at + 10)
        offered = set(self.keys(first)) | set(self.keys(second))
        self.assertIn('desk-new', offered)
        # The original backlog keeps progressing instead of being buried.
        self.assertTrue(offered & (set(stalls) - set(self.keys(first))))
        # Draining every page eventually serves each stall exactly once.
        follow, n, collected = 'p2', 3, set(offered)
        while True:
            receipt = self.follow(f'p{n}', follow, limit=4, at=self.at + 20 + n)
            batch = self.keys(receipt)
            if not batch:
                self.assertTrue(receipt['paging']['exhausted'])
                break
            self.assertEqual(set(batch) & collected, set())
            collected.update(batch)
            follow, n = f'p{n}', n + 1
        self.assertEqual(collected, set(stalls) | {'desk-new'})

    def test_changed_question_starts_a_new_chain(self):
        self.catalog(['desk-a', 'desk-c'])
        self.ask('root', limit=1)
        different = self.ask('other-root', follows='root', query='找 摊位 水产', limit=1)
        self.assertEqual(different['paging']['page'], 1)
        self.assertTrue(different['query']['follows_context'] is False)

    def test_cross_owner_followup_is_rejected(self):
        from fishstalls.desk import principal
        self.catalog(['desk-a', 'desk-c'])
        self.ask('root', limit=1)
        outsider = principal('reader', 'someone-else')
        with self.assertRaisesRegex(Problem, 'UNKNOWN_PREVIOUS_REQUEST'):
            self.desk.lookup({'at': self.at, 'request': 'snoop', 'query': '还有呢',
                              'facts': self.case['normal']['facts'], 'limit': 2,
                              'follows': 'root'}, outsider)
