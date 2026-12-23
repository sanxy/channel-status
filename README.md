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
