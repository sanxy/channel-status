import unittest

import guide
from check import Channel
from guide import Show

XML = '''<?xml version="1.0"?><tv>
<channel id="a"><display-name>Alpha  TV HD</display-name></channel>
<programme channel="a" start="20261224100000 +0100" stop="20261224110000 +0100">
<title>Second</title><sub-title>Part 2</sub-title></programme>
<programme channel="a" start="20261224080000 +0000" stop="20261224090000 +0000">
<title>First</title></programme>
<programme channel="a" start="20261224110000 +0000" stop="20261224120000 +0000">
<title>No information available</title></programme>
<programme channel="a" start="soon" stop="later"><title>Broken</title></programme>
</tv>'''.encode()


def shows(*titles, length=60, start=0):
    return [Show(start + i * length, start + (i + 1) * length, t, '')
            for i, t in enumerate(titles)]


def channel(id, url='https://example.com/a.m3u8'):
    return Channel(id, url, {}, False)


class Reading(unittest.TestCase):
    def test_times_carry_their_zone_and_junk_is_left_out(self):
        names, listed = guide.read(XML, 0, 10 ** 9)
        self.assertEqual(names, {'a': 'Alpha TV HD'})
        self.assertEqual([s.title for s in listed['a']], ['First', 'Second'])
        self.assertEqual(listed['a'][0].end, listed['a'][1].start)

    def test_only_the_asked_period(self):
        nine = guide.minutes('20261224090000 +0000')
        _, listed = guide.read(XML, nine, nine + 60)
        self.assertEqual([s.title for s in listed['a']], ['Second'])


class Choosing(unittest.TestCase):
    feeds = [{'channel': 'One.uk', 'id': 'SD', 'is_main': True}]

    def choose(self, channels, database=(), **files):
        return guide.choose(channels, database, self.feeds, files)

    def test_pluto_link_carries_the_number(self):
        files = {guide.PLUTO: ({}, {'abc1': shows('X')})}
        chosen = guide.choose(
            [channel('P.us@US', 'https://jmp2.uk/plu-abc1.m3u8'),
             channel('Q.us@US', 'https://jmp2.uk/plu-other.m3u8')], [], [], files)
        self.assertEqual(chosen, {'P.us@US': shows('X')})

    def entry(self, site_id, name, feed=None, site='sky.com'):
        return dict(channel='One.uk', feed=feed, site=site, site_id=site_id,
                    site_name=name)

    def test_broadcaster_by_name_and_feed(self):
        files = dict(UK1=({'k': 'One'}, {'k': shows('X')}))
        database = [self.entry('GB#1', 'ONE HD')]
        self.assertEqual(
            self.choose([channel('One.uk@SD')], database, **files),
            {'One.uk@SD': shows('X')})
        # Another feed may show something else.
        self.assertEqual(
            self.choose([channel('One.uk@North')], database, **files), {})

    def test_two_listings_of_one_name_are_a_guess(self):
        files = dict(UK1=({'k': 'One', 'l': 'One HD'},
                          {'k': shows('X'), 'l': shows('Y')}))
        self.assertEqual(self.choose(
            [channel('One.uk@SD')], [self.entry('GB#1', 'One')], **files), {})

    def test_free_channels_need_a_second_opinion(self):
        day = shows('Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo', 'Foxtrot')
        other = shows('Golf', 'Hotel', 'India', 'Juliett', 'Kilo', 'Lima')
        database = [self.entry('Plex/us#p', '', site='i.mjh.nz'),
                    self.entry('Roku/all#r', '', site='i.mjh.nz')]
        for second, expected in ((day, {'One.uk@SD': day}), (other, {})):
            files = {'Plex/us': ({}, {'p': day}), 'Roku/all': ({}, {'r': second})}
            self.assertEqual(guide.choose(
                [channel('One.uk@SD')], database, self.feeds, files), expected)
        self.assertEqual(guide.choose(
            [channel('One.uk@SD')], database, self.feeds,
            {'Plex/us': ({}, {'p': day})}), {})


class Packing(unittest.TestCase):
    def test_trailers_go_gaps_close_and_repeats_join(self):
        listed = [Show(0, 30, 'A', ''), Show(30, 32, 'Trailer', ''),
                  Show(32, 60, 'B', ''), Show(60, 90, 'B', ''),
                  Show(200, 230, 'C', '')]
        self.assertEqual(guide.neat(listed),
                         [[0, 32, 'A'], [32, 90, 'B'], [200, 230, 'C']])

    def test_overlaps_never_run_backwards(self):
        listed = [Show(0, 60, 'A', ''), Show(30, 50, 'B', ''), Show(40, 90, 'C', '')]
        self.assertEqual(guide.neat(listed), [[0, 60, 'A'], [60, 90, 'C']])

    def test_a_channel_of_one_show_names_the_episodes(self):
        listed = [Show(0, 30, 'Trek', 'Pilot'), Show(30, 60, 'Trek', 'Return')]
        self.assertEqual([l[2] for l in guide.neat(listed)], ['Pilot', 'Return'])

    def test_starts_with_what_is_on(self):
        self.assertEqual(guide.pack(shows('A', 'B', 'C'), 70, 100), [-10, 60, 'B'])


class Carrying(unittest.TestCase):
    previous = {'version': 1, 'from': 1000,
                'channels': {'a': [0, 60, 'Over', 60, 60, 'On'], 'gone': [0, 900, 'X'],
                             'b': [0, 900, 'Old']}}

    def test_keeps_the_rest_of_an_earlier_guide(self):
        channels = {'b': [0, 5, 'New']}
        self.assertEqual(guide.carry(self.previous, channels, 1090, {'a', 'b'}), 1)
        self.assertEqual(channels, {'a': [-30, 60, 'On'], 'b': [0, 5, 'New']})


if __name__ == '__main__':
    unittest.main()
