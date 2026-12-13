"""Unit tests for bin/mipc-cam that need no camera: the recording index decoder and buffer-ahead's planning,
ordering and sharing between pages.  Run:  python3 -m unittest discover -s tests"""
import base64
import importlib.machinery
import importlib.util
import os
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix='mipc-test-')
os.environ.update(MIPC_CAM_ENV=os.path.join(TMP, 'none.env'), CAM_SERIAL='SN1', BUF_DIR=os.path.join(TMP, 'buf'),
                  PREFS_FILE=os.path.join(TMP, 'prefs.json'))
_loader = importlib.machinery.SourceFileLoader('mipc_cam', os.path.join(ROOT, 'bin', 'mipc-cam'))
_spec = importlib.util.spec_from_loader('mipc_cam', _loader)
m = importlib.util.module_from_spec(_spec)
_loader.exec_module(m)


# ---- an encoder for the camera's index format (the inverse of _mb64/_num/_column) ----
def enc_num(v):
    rest, out = v >> 4, bytearray()
    while rest:
        out.append(rest & 255)
        rest >>= 8
    return bytes([(v & 15) << 4 | len(out)]) + bytes(out)


def enc_column(values, repeat=False):
    out = enc_num(values[0])
    deltas = [(b - a) & m.U64 for a, b in zip(values, values[1:])]
    if deltas and repeat:
        assert len(set(deltas)) == 1
        out += (len(deltas) | 1 << 31).to_bytes(4, 'big') + enc_num(deltas[0])
    elif deltas:
        out += len(deltas).to_bytes(4, 'big') + b''.join(enc_num(d) for d in deltas)
    s = base64.b64encode(out).decode()
    return s.translate(str.maketrans('+/=', '_.-'))


class IndexTest(unittest.TestCase):
    def test_numbers_round_trip(self):
        for v in (0, 1, 15, 16, 255, 4096, 1797066600000, m.U64 - 5):
            self.assertEqual(m._num(enc_num(v), 0)[0], v)

    def test_b64_padding(self):
        for raw in (b'a', b'ab', b'abc', b'abcd', bytes(range(40))):
            s = base64.b64encode(raw).decode().translate(str.maketrans('+/=', '_.-'))
            self.assertEqual(m._mb64(s), raw)

    def test_column_plain_and_repeated(self):
        self.assertEqual(m._column(enc_column([10, 13, 20, 21]), 4), [10, 13, 20, 21])
        self.assertEqual(m._column(enc_column([100, 108, 116, 124], repeat=True), 4), [100, 108, 116, 124])

    def test_segment_ids_wrap_like_uint64(self):
        # a new recording file restarts its segment ids at 0: the camera encodes that step back as 2^64 - x
        sids = [5, 6, 7, 0, 1]
        self.assertEqual(m._column(enc_column(sids), 5), sids)

    def test_segments(self):
        n = 3
        sdc = {'record_num': n, 'cid': enc_column([7, 7, 8]), 'sid': enc_column([4, 5, 0]),
               'stm': enc_column([1000, 9000, 17000]), 'etm': enc_column([9000, 17000, 25000])}
        self.assertEqual(m.segments(sdc), [(1000, 9000, 'SN1_7_4'), (9000, 17000, 'SN1_7_5'), (17000, 25000, 'SN1_8_0')])


DAY = 1767225600                                        # 2026-01-01, a day long past (is_today() is False)
H0 = DAY * 1000 + 10 * 3600_000                         # 10:00 that day


def fake_day(segs):
    def rec_day(day):
        return [s for s in segs if day * 1000 <= s[0] < (day + 86400) * 1000]
    return rec_day


def hour_of_segments(h, cid=1, n=450, step=8000, start_offset=0):
    """n back-to-back 8 s segments of one recording file from h + start_offset."""
    return [(h + start_offset + k * step, h + start_offset + (k + 1) * step, f'SN1_{cid}_{k}') for k in range(n)]


class BufferTest(unittest.TestCase):
    def setUp(self):
        self.segs = hour_of_segments(H0) + hour_of_segments(H0 + 3600_000, cid=2)
        m.rec_day = fake_day(self.segs)
        self.pb = m.PlayBuffer(threads=False)

    def test_chunks_are_whole_segments_up_to_30s(self):
        v = self.pb.start(H0, 'a')
        chunks = v['chunks']
        self.assertEqual(len(chunks), 150)
        self.assertTrue(all(c[2] == 24000 for c in chunks))
        self.assertEqual(chunks[0][1], H0)

    def test_new_file_or_gap_starts_a_new_chunk(self):
        segs = hour_of_segments(H0, n=4) + [(H0 + 32000, H0 + 40000, 'SN1_9_0'),     # another file
                                            (H0 + 45000, H0 + 53000, 'SN1_9_1')]     # after a 5 s gap
        m.rec_day = fake_day(segs)
        starts = [c[1] - H0 for c in self.pb.start(H0, 'a')['chunks']]
        self.assertEqual(starts, [0, 24000, 32000, 45000])

    def test_seek_splits_a_queued_chunk_at_its_segment(self):
        v = self.pb.start(H0 + 69_000, 'a')                # in the 48-72 s chunk's third segment (64-72 s)
        starts = [c[1] - H0 for c in v['chunks']]
        self.assertEqual(starts[1:4], [24000, 48000, 64000])
        b = self.pb.bufs[v['id']]
        self.assertEqual(b.chunks[b.order()[0]]['start'] - H0, 64000)   # 5 s before t, not 21 s

    def test_order_skip_back_first_unless_the_end_is_near(self):
        v = self.pb.start(H0 + 240_000, 'a')               # start of chunk 240-264 s: far from its end
        b = self.pb.bufs[v['id']]
        o = [b.chunks[i]['start'] - H0 for i in b.order()[:3]]
        self.assertEqual(o, [240000, 216000, 264000])
        # 255 s: the queued 240-264 s chunk splits at its 248 s segment; 9 s from that chunk's end, the next one
        # comes before the one behind
        self.pb.start(H0 + 255_000, 'a')
        o = [b.chunks[i]['start'] - H0 for i in b.order()[:3]]
        self.assertEqual(o, [248000, 264000, 240000])

    def test_pages_have_their_own_buffers(self):
        a = self.pb.start(H0 + 60_000, 'phone')
        b = self.pb.start(H0 + 3600_000 + 60_000, 'laptop')
        self.assertNotEqual(a['id'], b['id'])
        self.assertEqual(len(self.pb.bufs), 2)
        self.pb.start(None, 'phone')                       # the phone leaves Recordings
        self.assertEqual(list(self.pb.bufs), [b['id']])    # the laptop's buffer stays

    def test_same_page_new_hour_replaces_its_buffer(self):
        a = self.pb.start(H0 + 60_000, 'phone')
        a2 = self.pb.start(H0 + 3600_000, 'phone')
        self.assertNotEqual(a['id'], a2['id'])
        self.assertEqual(list(self.pb.bufs), [a2['id']])
        self.assertEqual(self.pb.start(H0 + 3600_000 + 30_000, 'phone')['id'], a2['id'])   # same hour: kept

    def test_a_finished_hour_fetches_the_next_hours_start_last(self):
        v = self.pb.start(H0, 'a')
        b = self.pb.bufs[v['id']]
        nxt = b.chunks[-1]
        self.assertTrue(nxt.get('next'))
        self.assertEqual(nxt['start'], H0 + 3600_000)
        self.assertEqual(len(v['chunks']), 150)            # the page isn't shown it
        self.assertEqual(b.order()[-1], len(b.chunks) - 1)
        self.assertEqual(self.pb.covering(H0 + 3600_000, 10), (None, None))

    def test_playing_into_the_next_hour_keeps_its_fetched_start(self):
        v = self.pb.start(H0 + 3500_000, 'a')
        b = self.pb.bufs[v['id']]
        nxt = b.chunks[-1]
        nxt['state'] = 'done'
        with open(self.pb._path(b, nxt['i']), 'wb') as f:
            f.write(b'video')
        v2 = self.pb.start(H0 + 3600_000, 'a')
        b2 = self.pb.bufs[v2['id']]
        self.assertEqual(b2.chunks[0]['state'], 'done')
        with open(self.pb._path(b2, b2.chunks[0]['i']), 'rb') as f:
            self.assertEqual(f.read(), b'video')
        self.assertEqual(list(self.pb.bufs), [v2['id']])

    def test_the_hour_still_recording_has_no_next_chunk(self):
        now = int(m.time.time() * 1000) // 3600_000 * 3600_000
        m.rec_day = fake_day(hour_of_segments(now - 3600_000) + hour_of_segments(now, n=10, cid=2))
        b = self.pb.bufs[self.pb.start(now + 1000, 'a')['id']]
        self.assertFalse(any(c.get('next') for c in b.chunks))
        b = self.pb.bufs[self.pb.start(now - 3600_000, 'b')['id']]
        self.assertTrue(b.chunks[-1].get('next'))

    def test_a_third_page_replaces_the_least_recently_used(self):
        a = self.pb.start(H0, 'a')
        b = self.pb.start(H0, 'b')
        self.pb.bufs[a['id']].used -= 100
        c = self.pb.start(H0, 'c')
        self.assertEqual(sorted(self.pb.bufs), sorted([b['id'], c['id']]))

    def test_workers_serve_each_page_its_most_needed_chunk(self):
        a = self.pb.start(H0 + 100_000, 'a')
        b = self.pb.start(H0 + 3600_000 + 500_000, 'b')
        got = []
        for _ in range(2):
            buf, c = self.pb._next()
            c['state'] = 'fetching'
            got.append((buf.gen, buf.rank(c)))
        self.assertEqual(sorted(got), sorted([(a['id'], 0), (b['id'], 0)]))

    def test_a_seek_stops_at_most_the_one_fetch_needed_least(self):
        a = self.pb.start(H0, 'a')
        ba = self.pb.bufs[a['id']]
        for n in ba.order()[3:5]:                          # both workers busy with chunks needed later
            ba.chunks[n]['state'] = 'fetching'
        self.pb.start(H0 + 3600_000, 'b')
        states = [c['state'] for c in ba.chunks]
        self.assertEqual(states.count('fetching'), 1)
        self.assertEqual(ba.chunks[ba.order()[3]]['state'], 'fetching')   # the one needed sooner keeps going

    def test_another_pages_current_fetch_is_never_stopped(self):
        a = self.pb.start(H0, 'a')
        b = self.pb.start(H0 + 3600_000, 'b')
        cur = {}
        for v in (a, b):
            x = self.pb.bufs[v['id']]
            cur[v['id']] = x.chunks[x.order()[0]]
            cur[v['id']]['state'] = 'fetching'
        self.pb.start(H0 + 1200_000, 'a')                  # a seeks far: its old spot isn't needed any more
        self.assertEqual(cur[b['id']]['state'], 'fetching')
        self.assertEqual(cur[a['id']]['state'], 'todo')
        self.pb.start(H0 + 1200_000 + 3000, 'a')           # both busy with chunks needed now: nothing is stopped
        self.pb.bufs[a['id']].chunks[self.pb.bufs[a['id']].order()[0]]['state'] = 'fetching'
        self.pb.start(H0 + 1200_000 + 3000, 'a')
        self.assertEqual(cur[b['id']]['state'], 'fetching')

    def test_bad_page_id(self):
        with self.assertRaises(ValueError):
            self.pb.start(H0, '../x')

    def test_save_clip_from_finished_chunks(self):
        v = self.pb.start(H0, 'a')
        b = self.pb.bufs[v['id']]
        for c in b.chunks[:3]:
            c['state'] = 'done'
        paths, start = self.pb.covering(H0 + 5000, 60)
        self.assertEqual(len(paths), 3)
        self.assertEqual(start, H0)
        self.assertEqual(self.pb.covering(H0 + 5000, 120), (None, None))


class PageLogTest(unittest.TestCase):
    def test_at_most_300_lines_a_minute_from_many_pages_at_once(self):
        import contextlib
        import io
        import threading
        m._log_budget.update(t=0.0, n=0)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            ts = [threading.Thread(target=m.page_log, args=('p', {'lines': ['x'] * 40})) for _ in range(20)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
        self.assertEqual(err.getvalue().count('\n'), 300)


class CameraLockTest(unittest.TestCase):
    def setUp(self):
        self.logins = 0
        self.saved = (m.connect, m.CAM_WAIT)
        m._client, m._down_until = None, 0.0

    def tearDown(self):
        m.connect, m.CAM_WAIT = self.saved
        m._client, m._down_until = None, 0.0

    def login(self, ok=True):
        def connect(timeout=6):
            self.logins += 1
            if not ok:
                raise TimeoutError('no answer')
            return object()
        m.connect = connect

    def test_while_the_camera_is_down_requests_fail_at_once(self):
        self.login(ok=False)
        with self.assertRaises(TimeoutError):
            m.with_cam(lambda c: 1)
        for _ in range(5):
            with self.assertRaises(m.CameraBusy):
                m.with_cam(lambda c: 1)
        self.assertEqual(self.logins, 1)                   # one login attempt, not one per request

    def test_a_request_waits_only_so_long_for_its_turn(self):
        import time
        m.CAM_WAIT = 0.2
        m._lock.acquire()
        try:
            t = time.time()
            with self.assertRaises(m.CameraBusy):
                m.with_cam(lambda c: 1)
            self.assertLess(time.time() - t, 1)
        finally:
            m._lock.release()

    def test_an_expired_session_logs_in_again_once(self):
        self.login()
        m._client = 'old session'
        calls = []

        def fn(c):
            calls.append(c)
            if c == 'old session':
                raise ConnectionError('session expired')
            return 'ok'
        self.assertEqual(m.with_cam(fn), 'ok')
        self.assertEqual(self.logins, 1)

    def test_no_second_try_after_a_fresh_login(self):
        self.login()
        tries = []

        def fn(c):
            tries.append(c)
            raise ValueError('refused')
        with self.assertRaises(ValueError):
            m.with_cam(fn)
        self.assertEqual(len(tries), 1)


if __name__ == '__main__':
    unittest.main()
