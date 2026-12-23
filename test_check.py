"""python3 -m unittest, from this folder. Uses a local server only."""
import asyncio
import datetime
import http.server
import threading
import time
import unittest

import check

LIVE = '#EXTM3U\n#EXTINF:6,\nold.ts\n#EXTINF:6,\nnew.ts\n'
PAGES = {
    '/live/list.m3u8': LIVE,
    '/live/new.ts': 'G',
    '/master.m3u8': '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\ngone.m3u8\n'
                    '#EXT-X-STREAM-INF:BANDWIDTH=2\nlive/list.m3u8\n',
    '/long.m3u8': '#EXTM3U\n' + '#EXTINF:6,\nold.ts\n' * 200 + 'live/new.ts\n',
    '/hollow.m3u8': '#EXTM3U\n#EXT-X-TARGETDURATION:6\n',
    '/no-video.m3u8': '#EXTM3U\n#EXTINF:6,\nmissing.ts\n',
    '/sneaky.m3u8': '#EXTM3U\n#EXTINF:6,\nfile:///etc/hosts\n',
    '/parked.m3u8': '<html>Buy this domain</html>',
    '/empty.m3u8': '',
    '/dash.mpd': '<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash">',
    '/raw.ts': 'G' * 5000,
}


class Handler(http.server.BaseHTTPRequestHandler):
    flaky = 0

    def do_GET(self):
        path = self.path
        if path in ('/moved.m3u8', '/moved-for-good.m3u8'):
            self.send_response(302 if path == '/moved.m3u8' else 308)
            self.send_header('Location', '/live/list.m3u8')
            return self.end_headers()
        if path == '/flaky.m3u8':
            Handler.flaky += 1
            path = '/long.m3u8' if Handler.flaky > 1 else '/gone'
        if path == '/live/list.m3u8' and self.server.busy is not None:
            with self.server.lock:
                self.server.busy += 1
                self.server.peak = max(self.server.peak, self.server.busy)
            time.sleep(0.02)
            with self.server.lock:
                self.server.busy -= 1
        if path == '/private.m3u8' and not self.headers.get('Referer'):
            self.send_response(403)
            return self.end_headers()
        if path == '/private.m3u8':
            path = '/master.m3u8'
        body = PAGES.get(path)
        self.send_response(404 if body is None else 200)
        self.end_headers()
        self.wfile.write((body or '').encode())

    def log_message(self, *_):
        pass


class CheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        cls.server.busy, cls.server.peak = None, 0
        cls.server.lock = threading.Lock()
        cls.base = 'http://127.0.0.1:%d' % cls.server.server_port
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def channel(self, path, key=None, geo=False, **headers):
        return check.Channel(key or path, self.base + path, headers, geo)

    def test_verdicts(self):
        for path, expected in {
            '/live/list.m3u8': (check.OK, 'plays'),
            '/master.m3u8': (check.OK, 'plays'),
            '/long.m3u8': (check.OK, 'plays'),
            '/moved.m3u8': (check.OK, 'plays'),
            '/moved-for-good.m3u8': (check.OK, 'plays'),
            '/dash.mpd': (check.OK, 'plays'),
            '/raw.ts': (check.OK, 'plays'),
            '/gone.m3u8': (check.DOWN, 'HTTP 404'),
            '/hollow.m3u8': (check.DOWN, 'empty playlist'),
            '/no-video.m3u8': (check.DOWN, 'HTTP 404'),
            '/parked.m3u8': (check.DOWN, 'not a stream'),
            '/empty.m3u8': (check.DOWN, 'empty'),
            '/private.m3u8': (check.UNSURE, 'HTTP 403'),
            '/sneaky.m3u8': (check.UNSURE, 'odd address'),
        }.items():
            with self.subTest(path):
                self.assertEqual(check.judge(self.channel(path)), expected)

    def test_headers_are_sent(self):
        c = self.channel('/private.m3u8', Referer='https://x.io/')
        self.assertEqual(check.judge(c)[0], check.OK)

    def test_region_locked_channels_are_never_down(self):
        c = self.channel('/gone.m3u8', geo=True)
        self.assertEqual(check.judge(c)[0], check.UNSURE)

    def test_unreachable_hosts(self):
        refused = check.Channel('a', 'http://127.0.0.1:1/x.m3u8', {}, False)
        self.assertEqual(check.judge(refused), (check.DOWN, 'connection refused'))
        nowhere = check.Channel('b', 'http://nowhere.invalid/x.m3u8', {}, False)
        self.assertEqual(check.judge(nowhere), (check.DOWN, 'no such host'))

    def test_failures_get_a_second_chance(self):
        Handler.flaky = 0
        results = asyncio.run(check.check_all([self.channel('/flaky.m3u8')]))
        self.assertEqual(results['/flaky.m3u8'][0], check.OK)

    def test_one_host_is_not_flooded(self):
        self.server.busy = self.server.peak = 0
        try:
            results = asyncio.run(check.check_all(
                [self.channel('/live/list.m3u8', str(i)) for i in range(40)]))
        finally:
            self.server.busy = None
        self.assertEqual({s for s, _ in results.values()}, {check.OK})
        self.assertLessEqual(self.server.peak, check.PER_HOST)

    def test_parse(self):
        channels = check.parse('''#EXTM3U
#EXTINF:-1 tvg-id="A.us@SD" http-user-agent="X (KHTML, like Y)",A, B (720p) [Geo-blocked]
#EXTVLCOPT:http-referrer=https://a.us/
https://x.io/a.m3u8
#EXTINF:-1 tvg-id="A.us@SD",Duplicate
https://x.io/dup.m3u8
#EXTINF:-1 tvg-id="",No id
https://x.io/b.m3u8
#EXTINF:-1 tvg-id="C.us@SD",Bad scheme
rtmp://x.io/c
''')
        self.assertEqual([c.id for c in channels],
                         ['A.us@SD', 'https://x.io/b.m3u8'])
        self.assertEqual(channels[0].headers, {
            'User-Agent': 'X (KHTML, like Y)', 'Referer': 'https://a.us/'})
        self.assertTrue(channels[0].geo_blocked)
        self.assertFalse(channels[1].geo_blocked)

    def test_report_counts_misses_in_a_row(self):
        now = datetime.datetime(2026, 1, 2, 3, 4, 5)
        results = {'a': (check.OK, ''), 'b': (check.DOWN, ''),
                   'c': (check.DOWN, ''), 'd': (check.UNSURE, '')}
        made = check.report(results, {'down': {'a': 4, 'b': 2, 'd': 1}}, now)
        self.assertEqual(made['ok'], ['a'])
        self.assertEqual(made['down'], {'b': 3, 'c': 1})
        self.assertEqual(made['checked'], '2026-01-02T03:04:05Z')

    def test_a_broken_network_is_not_believed(self):
        def run(ok, down):
            return {str(i): (check.OK if i < ok else check.DOWN, '')
                    for i in range(ok + down)}
        self.assertIsNone(check.problem(run(60, 40), {}))
        self.assertIsNotNone(check.problem(run(10, 90), {}))
        self.assertIsNotNone(check.problem(run(60, 40), {'ok': ['x'] * 95}))


if __name__ == '__main__':
    unittest.main()
