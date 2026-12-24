# channel-status

Checks which channels of the public [iptv-org](https://github.com/iptv-org/iptv)
playlist are on air, four times a day. No streams are hosted or listed here,
only channel ids.

The results are in `status.json` on the `results` branch:

- `ok`: channels that delivered video
- `down`: channels that failed, with how many checks in a row

Channels in neither list couldn't be judged, for example because they refuse
visitors from the country the check runs in.

    python3 check.py --sample 300    # try a few
    python3 -m unittest              # tests

## Programme guide

`guide.py` collects what is on now and next for about 1,200 of the channels,
every two hours, as GitHub skips some scheduled runs. The result is `guide.json` on the `guide` branch: per channel,
a flat list of start (minutes after `from`, itself minutes since 1970), length
in minutes, and title. Listings come from [i.mjh.nz](https://i.mjh.nz) and
[epgshare01.online](https://epgshare01.online); the
[iptv-org database](https://github.com/iptv-org/database) ties them to channels.

    python3 guide.py --out guide.json
