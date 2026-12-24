#!/usr/bin/env python3
"""Collects what is on now and next. Needs only Python 3.9.

    python3 guide.py --out guide.json

Listings come from two public collections, i.mjh.nz and epgshare01.online. A
wrong guide is worse than none, so a channel gets one only when

  - its stream link carries the listing's own number (Pluto TV),
  - the iptv-org database ties it to a broadcaster's listing, or
  - two providers of the same free channel list the same programmes.

guide.json holds, per channel, a flat list: minutes since `from`, length in
minutes, title, and so on for each programme.
"""
import argparse
import collections
import concurrent.futures
import datetime
import gzip
import io
import json
import os
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ElementTree

from check import AGENT, PLAYLIST, parse

DATABASE = 'https://iptv-org.github.io/api/'
FREE = 'https://i.mjh.nz/%s.xml.gz'
BROADCAST = 'https://epgshare01.online/epgshare01/epg_ripper_%s.xml.gz'

PLUTO = 'PlutoTV/all'
FREE_FILES = ('Plex/us', 'Roku/all', 'SamsungTVPlus/us')

# A site in the database, and the file with the same broadcaster's listings.
# Earlier ones are preferred.
SITES = {
    ('sky.com', 'GB'): 'UK1',
    ('singtel.com', ''): 'SG1',
    ('sky.com', 'DE'): 'DE1',
    ('sky.com', 'IT'): 'IT1',
    ('dstv.com', 'nga'): 'NG1',
    ('dstv.com', 'zaf'): 'ZA1',
    ('content.astro.com.my', ''): 'MY1',
}
# Ties the database lacks, checked by hand.
BY_HAND = {
    'AlJazeera.qa@English': ('ALJAZEERA1', 'AlJazeera.English.net'),
    'AlJazeera.qa@Arabic': ('ALJAZEERA1', 'AlJazeera.Arabic.net'),
    'TraceMziki.fr@SD': ('NG1', 'TRACE.Mziki.ng'),
}

HORIZON = 36 * 60  # minutes ahead
FILLER = 4  # minutes; anything shorter is a trailer or a gap
AGREEMENT = 0.8
EMPTY = re.compile(
    r'^(no (information|data|programme?|listings?).*|to be announced|tba|'
    r'off air|sign off|unknown|-*)$', re.I)

Show = collections.namedtuple('Show', 'start end title episode')


def fetch(url):
    request = urllib.request.Request(url, headers={'User-Agent': AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def minutes(stamp):
    """`20261224003800 +0100` as whole minutes since 1970, or None."""
    try:
        time = datetime.datetime.strptime(stamp, '%Y%m%d%H%M%S %z')
    except (TypeError, ValueError):
        return None
    return int(time.timestamp()) // 60


def tidy(text):
    return ' '.join((text or '').split())


def read(source, start, end):
    """Returns the names and shows of an XMLTV file between two minutes."""
    names, shows = {}, collections.defaultdict(list)
    events = ElementTree.iterparse(io.BytesIO(source), ('start', 'end'))
    _, root = next(events)
    for event, node in events:
        if event == 'start':
            continue
        if node.tag == 'channel':
            names[node.get('id')] = tidy(node.findtext('display-name'))
        elif node.tag == 'programme':
            a, b = minutes(node.get('start')), minutes(node.get('stop'))
            title = tidy(node.findtext('title'))
            if a is not None and b is not None and a < b and b > start and a < end:
                if not EMPTY.match(title):
                    shows[node.get('channel')].append(
                        Show(a, b, title, tidy(node.findtext('sub-title'))))
        else:
            continue
        root.clear()
    for listed in shows.values():
        listed.sort()
    return names, dict(shows)


def plain(name):
    """A channel name without what broadcasters add to it."""
    name = unicodedata.normalize('NFKD', re.sub(r'\(.*?\)', '', name.lower()))
    name = ''.join(c for c in name if c.isalnum() or c in ' +&')
    return ''.join(w for w in name.split() if w not in ('hd', 'sd', 'tv', 'channel'))


def words(show):
    return set(re.findall(r'\w{3,}', (show.title + ' ' + show.episode).lower()))


def agreement(a, b):
    """How much of the time two schedules show the same, or None if they
    hardly overlap."""
    same = both = 0
    i = j = 0
    if not a or not b:
        return None
    for minute in range(max(a[0].start, b[0].start), min(a[-1].end, b[-1].end), 10):
        while a[i].end <= minute:
            i += 1
        while b[j].end <= minute:
            j += 1
        if a[i].start <= minute and b[j].start <= minute:
            both += 1
            same += bool(words(a[i]) & words(b[j]))
    return same / both if both >= 30 else None


def agreed(schedules):
    """The first schedule that another one confirms, if any."""
    for i, one in enumerate(schedules):
        for other in schedules[i + 1:]:
            if (agreement(one, other) or 0) >= AGREEMENT:
                return one
    return None


def ties(database, feeds, wanted):
    """Yields channel id, site and the site's name for it, from the database."""
    main = {f['channel']: f['id'] for f in feeds if f.get('is_main')}
    for entry in database:
        channel = entry.get('channel')
        if not channel:
            continue
        id = '%s@%s' % (channel, entry.get('feed') or main.get(channel, ''))
        if id in wanted:
            yield id, entry['site'], entry['site_id'], entry.get('site_name') or ''


def choose(channels, database, feeds, files):
    """Picks a schedule for each channel that has one to be trusted."""
    chosen = {}
    nothing = {}, {}

    pluto = files.get(PLUTO, nothing)[1]
    for channel in channels:
        link = re.search(r'://jmp2\.uk/plu-(\w+)', channel.url)
        if link and link[1] in pluto:
            chosen[channel.id] = pluto[link[1]]

    for id, (file, key) in BY_HAND.items():
        shows = files.get(file, nothing)[1].get(key)
        if shows:
            chosen.setdefault(id, shows)

    by_name = {}
    for file in SITES.values():
        found = by_name[file] = collections.defaultdict(set)
        for key, name in files.get(file, nothing)[0].items():
            found[plain(name)].add(key)

    # Pluto TV's links are certain, so a database tie adds nothing there.
    wanted = {c.id for c in channels if '://jmp2.uk/plu-' not in c.url} - set(chosen)
    broadcast, free = collections.defaultdict(dict), collections.defaultdict(dict)
    for id, site, site_id, name in ties(database, feeds, wanted):
        area, _, key = site_id.rpartition('#')
        if site == 'i.mjh.nz':
            file = PLUTO if area.startswith('PlutoTV/') else area
            shows = files.get(file, nothing)[1].get(key)
            if shows:
                free[id][file] = shows
            continue
        file = SITES.get((site, area))
        keys = by_name[file].get(plain(name), ()) if file else ()
        if len(keys) == 1:
            shows = files[file][1].get(next(iter(keys)))
            if shows:
                broadcast[id][file] = shows

    for id, found in broadcast.items():
        chosen[id] = next(found[f] for f in SITES.values() if f in found)
    for id, found in free.items():
        if id not in chosen:
            shows = agreed([found[f] for f in sorted(found)])
            if shows:
                chosen[id] = shows
    return chosen


def neat(shows):
    """Drops trailers, closes small gaps and joins what repeats. Yields start,
    end and one line of text."""
    shows = [s for s in shows if s.end - s.start >= FILLER]
    # Where a channel is devoted to a show or two, the episodes tell more.
    devoted = len({s.title for s in shows}) <= 2
    lines = []
    for show in shows:
        text = show.episode if devoted and show.episode else show.title
        text = text if len(text) <= 90 else text[:89].rstrip() + '…'
        start, end = show.start, show.end
        if lines:
            last = lines[-1]
            start = max(start, last[1])
            if end <= start:
                continue
            if start - last[1] <= 10:
                last[1] = start
                if text == last[2]:
                    last[1] = end
                    continue
        lines.append([start, end, text])
    return lines


def pack(shows, start, end):
    flat = []
    for a, b, text in neat(shows):
        if b > start and a < end:
            flat += [a - start, b - a, text]
    return flat


def carry(previous, channels, start, wanted):
    """Keeps the rest of an earlier guide for channels that have none now."""
    if not previous or previous.get('version') != 1:
        return 0
    shift = previous['from'] - start
    kept = 0
    for id, old in previous['channels'].items():
        if id in channels or id not in wanted:
            continue
        flat = []
        for at in range(0, len(old), 3):
            if old[at] + shift + old[at + 1] > 0:
                flat += [old[at] + shift, old[at + 1], old[at + 2]]
        if flat:
            channels[id] = flat
            kept += 1
    return kept


def main():
    options = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    options.add_argument('--out', required=True)
    options.add_argument('--from-folder', help='read downloads from here instead')
    options = options.parse_args()

    now = datetime.datetime.now(datetime.timezone.utc)
    start = int(now.timestamp()) // 60
    end = start + HORIZON

    def get(url):
        if options.from_folder:
            name = re.sub(r'^https?://', '', url).replace('/', '_')
            with open(os.path.join(options.from_folder, name), 'rb') as file:
                return file.read()
        return fetch(url)

    playlist = parse(get(PLAYLIST).decode('utf-8', 'replace'))
    database = json.loads(get(DATABASE + 'guides.json'))
    feeds = json.loads(get(DATABASE + 'feeds.json'))

    urls = {f: FREE % f for f in (PLUTO,) + FREE_FILES}
    urls.update({f: BROADCAST % f for f in
                 {*SITES.values(), *(file for file, _ in BY_HAND.values())}})

    def load(file):
        for attempt in (1, 2):
            try:
                return read(gzip.decompress(get(urls[file])), start, end)
            except Exception as error:  # one bad file mustn't cost the others
                print('%s, attempt %d: %s' % (file, attempt, error), file=sys.stderr)

    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        files = {f: r for f, r in zip(urls, pool.map(load, urls)) if r}
    if not files:
        sys.exit('No listings could be fetched.')
    for file, (names, shows) in files.items():
        print('%-18s %5d channels listed' % (file, len(shows)))

    chosen = choose(playlist, database, feeds, files)
    channels = {id: flat for id, shows in chosen.items()
                if (flat := pack(shows, start, end))}
    previous = None
    if os.path.exists(options.out):
        with open(options.out, encoding='utf-8') as file:
            previous = json.load(file)
    kept = carry(previous, channels, start, {c.id for c in playlist})

    result = {'version': 1, 'from': start, 'channels': dict(sorted(channels.items()))}
    text = json.dumps(result, ensure_ascii=False, separators=(',', ':'))
    with open(options.out, 'w', encoding='utf-8') as file:
        file.write(text)
    print('%d channels have a guide, %d of them from an earlier run. %d KB, %d KB '
          'compressed.' % (len(channels), kept, len(text.encode()) // 1024,
                           len(gzip.compress(text.encode())) // 1024))


if __name__ == '__main__':
    main()
