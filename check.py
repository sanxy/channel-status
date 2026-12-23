#!/usr/bin/env python3
"""Checks which channels of an M3U playlist are on air. Needs only Python 3.9.

    python3 check.py --sample 300          # try a random few, write nothing
    python3 check.py --out status.json     # check everything

Every channel gets one of three verdicts:

  ok      the playlist led to a piece of video that could be downloaded
  down    the address is gone, empty, or answers with something else
  unsure  refused, too slow, or a certificate problem. It may well play for a
          viewer in another country, so it must not be treated as dead.

The output lists the ok channels, and for each one that is down, how many
checks in a row it has been. One miss means little; two or more mean dead.
"""
import argparse
import asyncio
import collections
import concurrent.futures
import datetime
import http.client
import json
import os
import random
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

PLAYLIST = 'https://iptv-org.github.io/iptv/index.m3u'
AGENT = 'stream-check/1.0'
TIMEOUT = 8  # seconds for one connection or read
PATIENCE = 20  # seconds for one channel
AT_ONCE = 96
PER_HOST = 6
MAX_PLAYLIST = 512 * 1024

OK, DOWN, UNSURE = 'ok', 'down', 'unsure'

Channel = collections.namedtuple('Channel', 'id url headers geo_blocked')


class Verdict(Exception):
    def __init__(self, state, reason):
        super().__init__(reason)
        self.state, self.reason = state, reason


def parse(source):
    """Reads channels the way the app does, so that ids match."""
    channels, seen = [], set()
    info, agent, referrer = None, None, None
    for line in map(str.strip, source.split('\n')):
        if line.startswith('#EXTINF'):
            info, agent, referrer = line, None, None
        elif line.startswith('#EXTVLCOPT:http-user-agent='):
            agent = line.split('=', 1)[1]
        elif line.startswith('#EXTVLCOPT:http-referrer='):
            referrer = line.split('=', 1)[1]
        elif line and not line.startswith('#') and info:
            attributes = {
                k.lower(): v
                for k, v in re.findall(r'([a-zA-Z-]+)="([^"]*)"', info)
            }
            quoted = info.rfind('",')
            title = info[quoted + 2:] if quoted >= 0 else info.split(',', 1)[-1]
            info = None
            key = attributes.get('tvg-id') or line
            if not re.match(r'https?://', line, re.I) or key in seen:
                continue
            seen.add(key)
            headers = {
                'User-Agent': agent or attributes.get('http-user-agent') or AGENT
            }
            referrer = referrer or attributes.get('http-referrer')
            if referrer:
                headers['Referer'] = referrer
            channels.append(Channel(key, line, headers, '[Geo-blocked]' in title))
    return channels


class Redirects(urllib.request.HTTPRedirectHandler):
    """Python before 3.11 doesn't follow 308 by itself."""

    def http_error_308(self, request, response, code, message, headers):
        return self.http_error_302(request, response, 307, message, headers)


OPENER = urllib.request.build_opener(Redirects)


def fetch(url, headers, limit, deadline):
    """Returns the final address and the first [limit] bytes."""
    if not re.match(r'https?://', url, re.I):
        raise Verdict(UNSURE, 'odd address')
    left = deadline - time.monotonic()
    if left <= 0:
        raise Verdict(UNSURE, 'too slow')
    url = urllib.parse.quote(url, safe="%/:=&?~#+!$,;'@()*[]")
    request = urllib.request.Request(url, headers=headers)
    try:
        with OPENER.open(request, timeout=min(TIMEOUT, left)) as r:
            body = b''
            while len(body) < limit:
                chunk = r.read1(min(65536, limit - len(body)))
                if not chunk:
                    break
                body += chunk
                if time.monotonic() > deadline:
                    raise Verdict(UNSURE, 'too slow')
            return r.geturl(), body
    except urllib.error.HTTPError as e:
        e.close()
        gone = e.code in (404, 410) or (e.code >= 500 and e.code != 503)
        raise Verdict(DOWN if gone else UNSURE, 'HTTP %d' % e.code)
    except (OSError, http.client.HTTPException, ValueError) as e:
        cause = getattr(e, 'reason', e)
        if isinstance(cause, socket.gaierror):
            raise Verdict(DOWN, 'no such host')
        if isinstance(cause, ConnectionRefusedError):
            raise Verdict(DOWN, 'connection refused')
        if isinstance(cause, ssl.SSLError):
            raise Verdict(UNSURE, 'certificate')
        if isinstance(cause, (socket.timeout, TimeoutError)):
            raise Verdict(UNSURE, 'no answer')
        raise Verdict(UNSURE, type(cause).__name__)


def entries(playlist):
    return [
        line for line in map(str.strip, playlist.splitlines())
        if line and not line.startswith('#')
    ]


def examine(channel):
    """Follows a channel to actual video. Raises a Verdict when it can't."""
    deadline = time.monotonic() + PATIENCE

    def get(url, limit=MAX_PLAYLIST):
        return fetch(url, channel.headers, limit, deadline)

    # The first bytes tell a playlist from an endless video stream.
    url, body = get(channel.url, 1024)
    head = body.lstrip(b'\xef\xbb\xbf \r\n\t')
    if not head:
        raise Verdict(DOWN, 'empty')
    if not head.startswith(b'#EXTM3U'):
        if b'<MPD' in head or b'urn:mpeg:dash' in head:
            return
        if head[:1] in b'<{' or '.m3u8' in urllib.parse.urlsplit(url).path:
            raise Verdict(DOWN, 'not a stream')
        return

    if len(body) == 1024:
        url, body = get(url)
    playlist = body.decode('utf-8', 'replace')
    if '#EXT-X-STREAM-INF' in playlist:
        failure = Verdict(DOWN, 'empty playlist')
        for variant in entries(playlist)[:2]:
            try:
                base, body = get(urllib.parse.urljoin(url, variant))
                break
            except Verdict as v:
                failure = v
        else:
            raise failure
        url, playlist = base, body.decode('utf-8', 'replace')
    segments = entries(playlist)
    if '#EXTM3U' not in playlist or not segments:
        raise Verdict(DOWN, 'empty playlist')
    # The newest piece: older ones may expire while we look.
    _, video = get(urllib.parse.urljoin(url, segments[-1]), 1)
    if not video:
        raise Verdict(DOWN, 'empty video')


def judge(channel):
    try:
        examine(channel)
        return OK, 'plays'
    except Verdict as v:
        if v.state == DOWN and channel.geo_blocked:
            return UNSURE, v.reason
        return v.state, v.reason


async def check_all(channels, at_once=AT_ONCE, progress=False):
    loop = asyncio.get_running_loop()
    slots = asyncio.Semaphore(at_once)
    hosts = collections.defaultdict(lambda: asyncio.Semaphore(PER_HOST))
    results = {}

    with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        async def check(channel):
            async with hosts[urllib.parse.urlsplit(channel.url).netloc]:
                async with slots:
                    results[channel.id] = await loop.run_in_executor(
                        pool, judge, channel)
            if progress and len(results) % 1000 == 0:
                print('%d checked' % len(results), file=sys.stderr, flush=True)

        order = random.sample(channels, len(channels))
        await asyncio.gather(*map(check, order))
        # Servers hiccup, so failures get a second chance.
        again = [c for c in order if results[c.id][0] != OK]
        progress = False
        await asyncio.gather(*map(check, again))
    return results


def problem(results, previous):
    """Why these results look like our own network failing, if they do."""
    ok = sum(state == OK for state, _ in results.values())
    if ok < 0.3 * len(results):
        return 'only %d of %d channels answered' % (ok, len(results))
    before = len(previous.get('ok', []))
    if ok < 0.7 * before:
        return '%d channels answered, down from %d' % (ok, before)
    return None


def report(results, previous, now):
    streaks = previous.get('down', {})
    return {
        'version': 1,
        'checked': now.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'ok': sorted(k for k, (state, _) in results.items() if state == OK),
        'down': {
            k: streaks.get(k, 0) + 1
            for k, (state, _) in sorted(results.items()) if state == DOWN
        },
    }


def main():
    options = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    options.add_argument('--playlist', default=PLAYLIST, help='URL or file')
    options.add_argument('--sample', type=int, help='check this many, at random')
    options.add_argument('--seed', type=int, help='makes a sample repeatable')
    options.add_argument('--out', help='where to write the results')
    options.add_argument('--log', help='write each verdict here, tab separated')
    args = options.parse_args()
    if args.sample and args.out:
        options.error('a sample is not a full result, so it cannot be written')

    if os.path.exists(args.playlist):
        with open(args.playlist, encoding='utf-8', errors='replace') as f:
            source = f.read()
    else:
        with urllib.request.urlopen(args.playlist, timeout=60) as r:
            source = r.read().decode('utf-8', 'replace')
    channels = parse(source)
    if not channels:
        sys.exit('The playlist has no channels.')
    total = len(channels)
    if args.sample:
        channels = random.Random(args.seed).sample(
            channels, min(args.sample, total))

    began = time.monotonic()
    results = asyncio.run(check_all(channels, progress=True))
    states = collections.Counter(state for state, _ in results.values())
    print('%d of %d channels in %ds: %s' % (
        len(results), total, time.monotonic() - began,
        ', '.join('%d %s (%d%%)' % (
            states[s], s, round(100 * states[s] / len(results)))
            for s in (OK, DOWN, UNSURE))))
    for (state, reason), n in collections.Counter(results.values()).most_common(14):
        print('%6d  %-7s %s' % (n, state, reason))
    if args.log:
        with open(args.log, 'w', encoding='utf-8') as f:
            for key, verdict in sorted(results.items()):
                f.write('\t'.join((*verdict, key)) + '\n')

    previous = {}
    if args.out and os.path.exists(args.out):
        with open(args.out, encoding='utf-8') as f:
            previous = json.load(f)
    wrong = problem(results, previous)
    if wrong:
        sys.exit('Not trusting this run: %s.' % wrong)
    if args.out:
        now = datetime.datetime.now(datetime.timezone.utc)
        with open(args.out + '.part', 'w', encoding='utf-8') as f:
            json.dump(report(results, previous, now), f,
                      ensure_ascii=False, separators=(',', ':'))
        os.replace(args.out + '.part', args.out)


if __name__ == '__main__':
    main()
